"""
The agentic brain (experimental — behind config `brain_mode: agentic`).

The router (core/router.py) hand-codes ~15 lanes with regex: it's brittle ("sometimes
works"), slow (classify + a two-pass fast->think escalation), and every capability is
hand-wired. This module is the replacement architecture: ONE tool-using agent. Claude
gets the request + live context and CHOOSES what to do through Claw's own capabilities,
exposed as in-process SDK tools. It routes itself, runs in one pass, on a fast model —
and, because it drives Claude Code, it can grow its own tools over time.

Keyless: the Claude Agent SDK runs the local `claude` CLI on the user's subscription.

STATUS: Stage A — the tool loop + core tools, callable in isolation. Not yet wired
into the live voice turn (that's Stage B: warm ClaudeSDKClient session + streaming +
speak-while-generating, swapped in behind the flag once it beats the router).
"""
import asyncio
import queue
import threading
import time

from . import config
from .log import get_logger

log = get_logger(__name__)


def _sdk():
    import claude_agent_sdk as sdk
    return sdk


def _obj(**props):
    """A JSON-schema object; every named prop is a required string unless suffixed _opt."""
    required = [k for k in props if not k.endswith("_opt")]
    properties = {k.removesuffix("_opt"): {"type": "string"} for k in props}
    return {"type": "object", "properties": properties, "required":
            [k.removesuffix("_opt") for k in required]}


def _server(sdk):
    """Claw's capabilities as in-process tools. Each wraps a primitive we already ship,
    so the agentic brain reuses every working piece — it only changes who decides."""
    tool = sdk.tool
    from . import driver, memory, pointer
    from . import tasks as tasks_mod

    @tool("see",
          "Read what is on the user's screen right NOW: frontmost app, window title, "
          "URL, and the visible text elements. Call this before acting on screen so you "
          "target what's actually there.", _obj())
    async def see(args):
        try:
            from . import screen
            ctx = screen.context_line() or ""
        except Exception:
            ctx = ""
        shot = pointer.screenshot()
        els = pointer.ocr_all(shot)[:30] if shot else []
        body = (ctx + "\n" + "\n".join(f"- {e['label']}" for e in els if e.get("label"))).strip()
        return {"content": [{"type": "text", "text": body[:2000] or "screen unreadable"}]}

    @tool("click",
          "Click something on screen by its visible text or a short description. Runs in "
          "the BACKGROUND — the user's cursor does not move.", _obj(target=1))
    async def click(args):
        r = pointer.point_to(str(args.get("target", "")), click=True)
        ok = r.get("found") and not r.get("actuation_failed")
        msg = ("clicked " + r.get("label", "")) if ok else ("could not find " + str(args.get("target")))
        return {"content": [{"type": "text", "text": msg}]}

    @tool("type_text", "Type text into whatever field is focused (background).", _obj(text=1))
    async def type_text(args):
        ok = pointer.type_value(str(args.get("text", "")))
        return {"content": [{"type": "text", "text": "typed" if ok else "type failed — is a field focused?"}]}

    @tool("scroll", "Scroll the focused window. direction: up, down, left, or right.", _obj(direction=1))
    async def scroll(args):
        ok = driver.scroll(str(args.get("direction", "down")))
        return {"content": [{"type": "text", "text": "scrolled" if ok else "scroll failed"}]}

    @tool("remember", "Save a durable fact about the user for later.", _obj(fact=1))
    async def remember(args):
        memory.capture_fact(str(args.get("fact", "")))
        return {"content": [{"type": "text", "text": "remembered"}]}

    @tool("recall", "Look up what the user has told you before.", _obj(query=1))
    async def recall(args):
        try:
            block, _ = memory.context_block(str(args.get("query", "")))
        except Exception:
            block = ""
        return {"content": [{"type": "text", "text": block or "nothing saved on that"}]}

    @tool("add_task", "Add a to-do / task for the user.", _obj(text=1))
    async def add_task(args):
        t = tasks_mod.add(str(args.get("text", "")))
        return {"content": [{"type": "text", "text": "added: " + (t["text"] if t else "")}]}

    @tool("list_tasks", "The user's open tasks / agenda.", _obj())
    async def list_tasks(args):
        body, _ = tasks_mod.agenda()
        return {"content": [{"type": "text", "text": body}]}

    return sdk.create_sdk_mcp_server(
        "claw", "1.0",
        tools=[see, click, type_text, scroll, remember, recall, add_task, list_tasks])


_MCP_TOOLS = ["see", "click", "type_text", "scroll", "remember", "recall", "add_task", "list_tasks"]
# WebSearch is a built-in Claude Code tool — the brain uses it to answer live questions
# and, per Stage C, to check whether a capability ALREADY EXISTS before building its own.
ALLOWED = [f"mcp__claw__{t}" for t in _MCP_TOOLS] + ["WebSearch"]

SYSTEM = (
    "You are Claw — a fast, warm macOS voice copilot. You can SEE the user's screen and "
    "ACT on it (click, type, scroll), remember and recall things, track their tasks, and "
    "search the web, all through your tools.\n"
    "HOW TO ACT:\n"
    "- When the user wants something DONE, just do it: call the ONE tool that fits, then "
    "stop. Don't explore, don't call extra tools, don't re-check.\n"
    "- Only call `see` when the request is actually about the screen (click / read / "
    "'what's on my screen'). Skip it for chit-chat, math, and task/memory — it's slow.\n"
    "HOW TO REPLY (spoken aloud):\n"
    "- One short, natural sentence. Never mention tools, tool names, 'mcp', functions, or "
    "any internal mechanics — the user only hears the result. Say 'Added that to your "
    "list' or 'Done', not how you did it.\n"
    "- Answer plain questions directly in a few words; no tool needed for those."
)


# ── warm session: a persistent ClaudeSDKClient in a background event loop ──────
# query() cold-starts the CLI every call (~10s). A persistent client stays connected
# and keeps context cached, so turns after the first are fast. The client is async and
# stateful, so it lives in a dedicated loop thread; sync callers dispatch to it.

_loop = None
_loop_thread = None
_client = None
_turn_lock = threading.Lock()      # one warm session -> serialize turns


def _bg_loop():
    global _loop
    _loop = asyncio.new_event_loop()
    asyncio.set_event_loop(_loop)
    _loop.run_forever()


def _ensure_loop():
    global _loop_thread
    if _loop_thread is None or not _loop_thread.is_alive():
        _loop_thread = threading.Thread(target=_bg_loop, daemon=True)
        _loop_thread.start()
        while _loop is None:
            time.sleep(0.01)
    return _loop


async def _get_client():
    global _client
    if _client is None:
        sdk = _sdk()
        opts = sdk.ClaudeAgentOptions(
            model=str(config.get("agentic_model", "haiku")),
            mcp_servers={"claw": _server(sdk)},
            allowed_tools=ALLOWED,
            system_prompt=SYSTEM,
            permission_mode=str(config.get("agent_permission_mode", "bypassPermissions")),
            max_turns=int(config.get("agentic_max_turns", 8)),
            setting_sources=None,
        )
        c = sdk.ClaudeSDKClient(options=opts)
        await c.connect()
        _client = c
        log.info("agentic: warm session connected (model=%s)", opts.model)
    return _client


def _reset_client():
    global _client
    c, _client = _client, None
    if c and _loop:
        try:
            asyncio.run_coroutine_threadsafe(c.disconnect(), _loop)
        except Exception:
            pass


def run_stream(prompt):
    """Yield text deltas from the WARM agentic session (sync generator). Serialized:
    one turn at a time over the single session."""
    loop = _ensure_loop()
    with _turn_lock:
        q = queue.Queue()

        async def _pump():
            try:
                client = await _get_client()
                await client.query(prompt)
                async for msg in client.receive_response():
                    for blk in getattr(msg, "content", []) or []:
                        txt = getattr(blk, "text", None)
                        if txt:
                            q.put(("delta", txt))
            except Exception as e:
                q.put(("error", repr(e)))
            finally:
                q.put(("done", None))

        asyncio.run_coroutine_threadsafe(_pump(), loop)
        while True:
            kind, val = q.get()
            if kind == "delta":
                yield val
            elif kind == "error":
                log.warning("agentic stream error: %s", val)
                _reset_client()          # a bad session must not poison the next turn
                return
            else:
                return


def run(prompt):
    """Sync entry: full reply text after a warm agentic turn (collects the stream)."""
    return "".join(run_stream(prompt)).strip()


def warmup():
    """Connect the warm session ahead of the first real turn, in the background, so the
    ~9s cold-start is paid at boot and the user's first turn is already fast."""
    def _w():
        try:
            for _ in run_stream("Reply with just: ready"):
                pass
            log.info("agentic: warm session ready")
        except Exception as e:
            log.warning("agentic warmup failed (will connect on first turn): %s", e)
    threading.Thread(target=_w, daemon=True).start()
