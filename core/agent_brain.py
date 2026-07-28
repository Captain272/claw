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


_TOOLS = ["see", "click", "type_text", "scroll", "remember", "recall", "add_task", "list_tasks"]
ALLOWED = [f"mcp__claw__{t}" for t in _TOOLS]

SYSTEM = (
    "You are Claw — a fast, warm macOS voice copilot. You can SEE the user's screen and "
    "ACT on it (click, type, scroll), remember and recall things, and track their tasks, "
    "all through your tools. When the user wants something DONE, DO it with the tools — "
    "never just narrate the steps. Call `see` before acting on screen so you target "
    "what's really there. Your replies are spoken aloud, so keep them short, natural, "
    "and concrete; after an action, confirm it in one line."
)


async def _arun(prompt):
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
    parts, tools_used = [], []
    async for msg in sdk.query(prompt=prompt, options=opts):
        for blk in getattr(msg, "content", []) or []:
            if getattr(blk, "text", None):
                parts.append(blk.text)
            if getattr(blk, "name", None):          # ToolUseBlock
                tools_used.append(blk.name)
    return "".join(parts).strip(), tools_used


def run(prompt):
    """Sync entry: run one agentic turn, return (reply_text, tools_used)."""
    return asyncio.run(_arun(prompt))
