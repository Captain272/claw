"""
The agent brain — a thin wrapper over the official Claude Agent SDK.

This replaces core/openclaw.py. OpenClaw did exactly two things (a background
agent turn, and MCP tool registration) and charged us a gateway on :18789 plus a
second config file for the privilege — and when that gateway wedged ("scope
upgrade pending approval") the whole agent lane died with it. The SDK does both
jobs IN-PROCESS, with no daemon and no second config.

AUTH — the load-bearing fact
----------------------------
claude_agent_sdk drives the local `claude` CLI, so it authenticates through the
Claude Code credentials already on this machine: the user's SUBSCRIPTION, OAuth,
no ANTHROPIC_API_KEY. Nothing here may ever introduce one. If you are about to
add a key to make this work, you have taken a wrong turn — the SDK is Claude Code
packaged as a library, and Claude Code does not need a key.

WHAT YOU GET
------------
The SDK ships the real agent loop: built-in tools (Read/Write/Edit/Bash/Glob/
Grep/WebSearch/WebFetch), MCP servers, subagents, hooks, permissions, sessions.
run() exposes the slice Claw needs and returns COST + TOKENS + WALL TIME with
every turn, because the agent lane is the expensive lane and it should have to
say so out loud.

TOOL GATING — a real gotcha
---------------------------
`allowed_tools` is an AUTO-APPROVE list, NOT a restrictor. Under
permission_mode="bypassPermissions" an agent given allowed_tools=[Read,Write]
will still happily run Bash. The parameter that actually bounds the toolset is
`tools`. Both are wired below; `agent_tools` in config is the real fence.

FAIL SOFT
---------
Import errors, a missing CLI, a dry subscription and a timeout all raise a typed
error with a sentence a human can act on. Nothing here may take down a voice turn.
"""
import asyncio
import concurrent.futures
import json
import os
import pathlib
import tempfile
import time

from . import config

DEFAULT_SESSION = "claw-core"

# Built-in tools a background agent gets by default. Bash is IN: "claw agent,
# research X and save it" routinely needs to actually run something. The fence is
# `agent_tools` in config — narrow it there, not here.
DEFAULT_TOOLS = ["Read", "Write", "Edit", "Bash", "Glob", "Grep", "WebSearch", "WebFetch"]


class BrainUnavailable(RuntimeError):
    """The SDK or the `claude` CLI isn't usable — with a sentence saying why."""


class BrainError(RuntimeError):
    """The agent ran and failed (tool error, max turns, empty output)."""


def _sdk():
    """Import the SDK, or explain exactly what's missing. Never a bare ImportError."""
    try:
        import claude_agent_sdk as sdk
    except ImportError as e:
        raise BrainUnavailable(
            "the Claude Agent SDK isn't installed — run "
            "`.venv/bin/pip install claude-agent-sdk` (it needs no API key; it uses "
            f"the `claude` CLI's own login). [{e}]"
        ) from e
    return sdk


# ---- config -----------------------------------------------------------------

def model_for(lane):
    """
    The model tier for a lane — the cost dial.

    Tiering is per-lane on purpose: a background agent turn is MULTI-TURN (each
    tool call is another round trip through the model), so the strong tier costs
    several times there what it costs on a single synchronous reply. Cheap for
    classification, mid for the fast lane, strong only where the depth is really
    being used.
    """
    return str(config.get({
        "fast": "cli_model",
        "think": "think_model",
        "agent": "agent_model",
    }.get(lane, "cli_model"), "sonnet") or "sonnet")


def _mcp_path():
    """~/.claw/mcp.json — Claw's own MCP registry (core/integrations.py writes it)."""
    return pathlib.Path(
        os.path.expanduser(str(config.get("mcp_config_path") or "~/.claw/mcp.json"))
    )


def mcp_servers():
    """
    Registered MCP servers: ~/.claw/mcp.json merged under config `agent_mcp_servers`.

    This is what `openclaw mcp set` used to write into ~/.openclaw/openclaw.json.
    It is now a plain JSON file Claw owns, handed straight to the SDK in-process —
    no gateway, no second brain to keep in sync. Shape:
        {"mcpServers": {"<name>": {"command": "npx", "args": [...], "env": {...}}}}
    Unreadable/malformed -> {} (an agent with no tools beats no agent at all).
    """
    servers = {}
    path = _mcp_path()
    try:
        data = json.loads(path.read_text())
        found = data.get("mcpServers") or data.get("servers") or {}
        if isinstance(found, dict):
            servers.update(found)
    except FileNotFoundError:
        pass
    except Exception as e:
        print(f"[claw] brain: ignoring unreadable {path} ({e})", flush=True)

    extra = config.get("agent_mcp_servers") or {}
    if isinstance(extra, dict):
        servers.update(extra)
    return servers


def _subagents(sdk):
    """
    Named subagents from config `agent_subagents` -> {name: AgentDefinition}.

        agent_subagents:
          researcher:
            description: Digs up current facts on the web.
            prompt: You are a research specialist. Cite sources.
            tools: [WebSearch, WebFetch, Read]
            model: sonnet

    Empty by default. A subagent gets its OWN context window, so delegating the
    grunt work keeps the main loop's context (and therefore its per-turn cost) small.
    """
    raw = config.get("agent_subagents") or {}
    if not isinstance(raw, dict) or not raw:
        return None
    out = {}
    for name, d in raw.items():
        if not isinstance(d, dict) or not d.get("prompt"):
            print(f"[claw] brain: skipping subagent {name!r} — it needs a `prompt`",
                  flush=True)
            continue
        try:
            out[str(name)] = sdk.AgentDefinition(
                description=str(d.get("description") or name),
                prompt=str(d["prompt"]),
                tools=list(d["tools"]) if d.get("tools") else None,
                model=str(d["model"]) if d.get("model") else None,
            )
        except Exception as e:
            print(f"[claw] brain: skipping subagent {name!r} ({e})", flush=True)
    return out or None


def _workspace():
    """
    The agent's cwd. A neutral scratch dir by default — NOT this repo, so a turn
    never silently inherits the checkout's CLAUDE.md or git state (the same reason
    core/fast.py runs the CLI in a tempdir).
    """
    raw = config.get("agent_cwd")
    path = pathlib.Path(os.path.expanduser(str(raw))) if raw \
        else pathlib.Path(tempfile.gettempdir()) / "claw-agent"
    try:
        path.mkdir(parents=True, exist_ok=True)
    except OSError:
        return pathlib.Path(tempfile.gettempdir())
    return path


def _add_dirs():
    """Extra dirs the agent may read/write — the vault, so "save it" can mean the vault."""
    dirs = []
    vault = config.load().get("vault_path")
    if vault:
        dirs.append(os.path.expanduser(str(vault)))
    for d in (config.get("agent_add_dirs") or []):
        dirs.append(os.path.expanduser(str(d)))
    return [d for d in dirs if os.path.isdir(d)]


# ---- the turn ---------------------------------------------------------------

async def _run_async(prompt, opts, sdk, timeout):
    """
    Drive one SDK turn to completion, collecting text + tools + the cost receipt.

    COLLECT AS WE GO, AND NEVER THROW AWAY COMPLETED WORK. The messages are
    accumulated OUTSIDE the try, so if the stream raises at the very end we still
    have everything the agent actually produced. That is not paranoia — it is a bug
    we hit: the CLI can emit a terminal frame with is_error=True, subtype="success"
    and an empty errors list, then exit non-zero. The SDK turns that into a bare
    Exception("...returned an error result: success"), and the naive shape (let it
    propagate) discards a finished, correct, already-paid-for answer and reports a
    failure. The work succeeded; only the last frame was malformed.

    So: when the iterator raises, we trust the CONTENT we received over the FLAG.
    Real text -> return it. Nothing -> only then is it a failure.
    """
    text, tools_used, result, err = [], [], None, None

    async def _drive():
        nonlocal result
        async for msg in sdk.query(prompt=prompt, options=opts):
            if isinstance(msg, sdk.AssistantMessage):
                for b in msg.content:
                    if isinstance(b, sdk.TextBlock):
                        text.append(b.text)
                    elif isinstance(b, sdk.ToolUseBlock):
                        tools_used.append(b.name)
            elif isinstance(msg, sdk.ResultMessage):
                result = msg

    try:
        await asyncio.wait_for(_drive(), timeout=timeout)
    except asyncio.TimeoutError:
        # A timeout is different: the agent is mid-thought, so a partial answer is
        # not a finished one. Still, if it produced real text before we cut it off,
        # that beats nothing — fall through and let the caller decide.
        err = BrainError(
            f"the agent was still working after {timeout}s and was stopped "
            f"(raise `agent_timeout` if this job legitimately takes longer)"
        )
    except Exception as e:                    # includes the malformed-terminal-frame case
        err = e

    body = "\n".join(t for t in text if t).strip()
    if result is not None and not body:
        body = (result.result or "").strip()

    # QUOTA FIRST — before we hand `body` back as if it were an answer.
    # A dry subscription arrives as ordinary assistant TEXT ("You've hit your session
    # limit · resets 11:50pm") with api_error_status=429, NOT as an SDK ProcessError.
    # Without this the notice would be returned as the agent's answer, saved to the
    # vault, and SPOKEN aloud as though it were research. It is not an answer.
    from .fast import ClaudeQuotaError, quota_check
    quota_check(body)
    if getattr(result, "api_error_status", None) == 429:
        raise ClaudeQuotaError(body[:200] or "the Claude subscription is out of quota")

    if not body and err is not None:
        raise err if isinstance(err, BrainError) else BrainError(
            f"{type(err).__name__}: {str(err)[:300]}")

    usage = (result.usage if result else None) or {}
    return {
        "text": body,
        "tools": tools_used,
        "turns": getattr(result, "num_turns", None) if result else None,
        "cost_usd": getattr(result, "total_cost_usd", None) if result else None,
        "input_tokens": usage.get("input_tokens"),
        "output_tokens": usage.get("output_tokens"),
        "cache_read_tokens": usage.get("cache_read_input_tokens"),
        "cache_write_tokens": usage.get("cache_creation_input_tokens"),
        "session_id": getattr(result, "session_id", None) if result else None,
        "is_error": bool(getattr(result, "is_error", False)) if result else False,
        # the turn finished but the stream died on the way out — the answer is real,
        # the bookkeeping isn't. Surfaced so jobs.py can log it without failing the job.
        "degraded": str(err)[:200] if (err is not None and body) else None,
    }


def _sync(coro_factory):
    """
    Run an async coroutine from sync code, whether or not a loop is already running
    in this thread.

    jobs.py calls us from a plain daemon thread (no loop) — asyncio.run is fine.
    But core/server.py is uvicorn: if anything ever calls brain from inside a
    request handler, asyncio.run() would blow up with "cannot be called from a
    running event loop". So: detect that and hand the work to a worker thread that
    owns its own loop.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(lambda: asyncio.run(coro_factory())).result()


def run(prompt, *, lane="agent", model=None, tools=None, allowed_tools=None,
        mcp=None, agents=None, system_prompt=None, cwd=None, add_dirs=None,
        max_turns=None, timeout=None, permission_mode=None, effort=None,
        session_id=None, resume=None):
    """
    One agent turn. Returns the full receipt:

        {text, tools, turns, cost_usd, input_tokens, output_tokens,
         cache_read_tokens, cache_write_tokens, session_id, is_error, seconds}

    Raises BrainUnavailable (no SDK / no CLI login) or BrainError (the run failed).
    Sync — safe to call from a worker thread; see _sync().
    """
    sdk = _sdk()

    timeout = int(timeout or config.get("agent_timeout", 300))
    tools = tools if tools is not None else (config.get("agent_tools") or DEFAULT_TOOLS)
    tools = [str(t) for t in tools]

    kwargs = dict(
        # `tools` BOUNDS the toolset; `allowed_tools` only auto-approves. Both, or
        # bypassPermissions hands the agent Bash whether you listed it or not.
        tools=tools,
        allowed_tools=[str(t) for t in (allowed_tools if allowed_tools is not None else tools)],
        model=str(model or model_for(lane)),
        permission_mode=str(permission_mode
                            or config.get("agent_permission_mode", "bypassPermissions")),
        cwd=str(cwd or _workspace()),
        add_dirs=[str(d) for d in (add_dirs if add_dirs is not None else _add_dirs())],
        max_turns=int(max_turns or config.get("agent_max_turns", 30)),
        # Do NOT inherit ~/.claude or the checkout's settings/CLAUDE.md. An agent
        # job must behave the same no matter which directory the core was launched
        # from — same reason core/fast.py runs the CLI in a tempdir.
        setting_sources=None,
    )
    if system_prompt:
        kwargs["system_prompt"] = str(system_prompt)

    servers = mcp if mcp is not None else mcp_servers()
    if servers:
        kwargs["mcp_servers"] = servers

    subs = agents if agents is not None else _subagents(sdk)
    if subs:
        kwargs["agents"] = subs

    # `effort` is a direct cost dial (low|medium|high|xhigh|max): it caps how much
    # the model is willing to think per step. medium is the sane background default.
    eff = effort or config.get("agent_effort")
    if eff:
        kwargs["effort"] = str(eff)

    if session_id:
        kwargs["session_id"] = str(session_id)
    if resume:
        kwargs["resume"] = str(resume)

    budget = config.get("agent_max_budget_usd")
    if budget:
        kwargs["max_budget_usd"] = float(budget)

    try:
        opts = sdk.ClaudeAgentOptions(**kwargs)
    except TypeError as e:
        raise BrainUnavailable(
            f"the installed claude-agent-sdk doesn't accept these options ({e}) — "
            f"pip install -U claude-agent-sdk"
        ) from e

    from .fast import ClaudeQuotaError, quota_check

    t0 = time.time()
    try:
        out = _sync(lambda: _run_async(prompt, opts, sdk, timeout))
    except (BrainError, ClaudeQuotaError):
        # ClaudeQuotaError must reach the router untouched — it is the one error with
        # a spoken sentence of its own ("out of quota until 11:50pm"). Wrapping it in
        # a BrainError would strip the reset time and get it read out as a stack trace.
        raise
    except sdk.CLINotFoundError as e:
        raise BrainUnavailable(
            "the `claude` CLI isn't installed or isn't on PATH — the Agent SDK "
            "drives it, and it's what holds the subscription login. Install Claude "
            f"Code and run `claude` once to sign in. [{e}]"
        ) from e
    except sdk.ProcessError as e:
        quota_check(str(e))
        raise BrainError(f"the agent process failed: {str(e)[:300]}") from e
    except Exception as e:
        raise BrainError(f"{type(e).__name__}: {str(e)[:300]}") from e

    out["seconds"] = round(time.time() - t0, 1)

    if not out["text"]:
        raise BrainError("the agent produced no text (it may have hit max_turns)")

    if out.get("degraded"):
        # the answer is real and already paid for; only the terminal frame was bad
        print(f"[claw] brain: turn completed but the stream ended badly "
              f"({out['degraded']}) — keeping the answer", flush=True)

    print(
        f"[claw] brain: lane={lane} model={kwargs['model']} "
        f"{out['seconds']}s turns={out['turns']} "
        f"tools={','.join(out['tools']) or '-'} "
        f"in={out['input_tokens']} out={out['output_tokens']} "
        f"cache_r={out['cache_read_tokens']} cache_w={out['cache_write_tokens']} "
        f"cost=${out['cost_usd'] if out['cost_usd'] is not None else '?'}",
        flush=True,
    )
    return out


def agent_turn(message, session_id=DEFAULT_SESSION, timeout=None, lane="agent", **kw):
    """
    Drop-in for the old openclaw.agent_turn: run a turn, return the visible text.
    Raises on failure. Callers wanting the cost receipt should use run() instead.
    """
    return run(message, lane=lane, timeout=timeout, **kw)["text"]


def available():
    """(ok, reason) — is the agent lane usable right now? Never raises."""
    try:
        _sdk()
    except BrainUnavailable as e:
        return False, str(e)
    import shutil
    if not shutil.which("claude"):
        return False, ("the `claude` CLI isn't on PATH — the Agent SDK drives it, and "
                       "it holds the subscription login (no API key needed).")
    return True, "ready"
