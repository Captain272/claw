"""
core/brain.py — the Agent SDK path (read-only tests; another agent owns the module).

brain.py replaced OpenClaw: the agent lane now runs IN-PROCESS through the official
Claude Agent SDK, driving the `claude` CLI's own subscription login. No API key, no
gateway, no second brain.

Nothing here starts an agent turn — that would call the CLI and burn quota (the user
is at their WEEKLY cap). These test the parts that decide what a turn WOULD do:

  * the COST DIAL (model_for) — an agent turn is multi-turn, so a wrong tier here
    is a real bill, silently;
  * the SANDBOX (_workspace / _add_dirs) — an agent must not inherit this repo's
    CLAUDE.md or git state;
  * FAIL-SOFT — no SDK, no CLI, a malformed mcp.json: every one must degrade with an
    explanation, never a bare ImportError or a crash into the voice turn.
"""
import json
import pathlib

import pytest

from core import brain, config


# --------------------------------------------------------------------------
# The cost dial. Per-lane tiering is the whole reason this function exists.
# --------------------------------------------------------------------------
def test_each_lane_maps_to_its_own_model_tier():
    assert brain.model_for("fast") == str(config.get("cli_model"))
    assert brain.model_for("think") == str(config.get("think_model"))
    assert brain.model_for("agent") == str(config.get("agent_model"))


def test_an_unknown_lane_falls_back_to_the_cheap_tier():
    """A typo'd lane name must not silently select opus for every turn."""
    assert brain.model_for("nonsense") == str(config.get("cli_model"))
    assert brain.model_for(None) == str(config.get("cli_model"))


def test_a_missing_model_config_still_returns_a_usable_model(monkeypatch):
    monkeypatch.setattr(config, "get", lambda k, d=None: None)
    assert brain.model_for("agent") == "sonnet"     # never "", never None


def test_the_agent_lane_is_not_silently_opus():
    """A guard on the bill: the agent lane is MULTI-TURN, so the strong tier costs
    several times there what it costs on a one-shot reply. If someone flips
    agent_model to opus, they should have to mean it."""
    assert brain.model_for("agent") == "sonnet", (
        "agent_model is no longer sonnet — every background job now runs the strong "
        "tier across up to agent_max_turns round trips. Confirm that was deliberate.")


# --------------------------------------------------------------------------
# The sandbox.
# --------------------------------------------------------------------------
def test_the_agent_does_not_run_in_this_repo(monkeypatch):
    """
    If the agent's cwd were the checkout, every turn would silently inherit this
    repo's CLAUDE.md, its git state and its settings — and behave differently
    depending on where the core happened to be launched from.
    """
    monkeypatch.setattr(config, "get", lambda k, d=None: None)   # no agent_cwd set
    ws = brain._workspace()
    repo = pathlib.Path(__file__).resolve().parent.parent
    assert ws.resolve() != repo
    assert repo not in ws.resolve().parents
    assert ws.is_dir()


def test_an_unwritable_workspace_degrades_to_tmp(monkeypatch):
    monkeypatch.setattr(config, "get",
                        lambda k, d=None: "/proc/nope/cannot/mkdir" if k == "agent_cwd" else d)
    ws = brain._workspace()
    assert ws.is_dir(), "an unwritable agent_cwd must degrade, not raise"


def test_the_vault_is_reachable_so_save_it_to_my_vault_works(monkeypatch):
    dirs = brain._add_dirs()
    vault = str(config.load().get("vault_path"))
    assert any(d == vault for d in dirs), (
        f"the vault {vault!r} is not in the agent's add_dirs — 'save that to my vault' "
        f"would fail with a permission error")


def test_add_dirs_never_returns_a_path_that_does_not_exist(monkeypatch):
    monkeypatch.setattr(config, "get",
                        lambda k, d=None: ["/definitely/not/here"] if k == "agent_add_dirs" else d)
    assert "/definitely/not/here" not in brain._add_dirs()


# --------------------------------------------------------------------------
# MCP registry — fail soft. "An agent with no tools beats no agent at all."
# --------------------------------------------------------------------------
def test_a_missing_mcp_json_is_not_an_error(monkeypatch, tmp_path):
    monkeypatch.setattr(brain, "_mcp_path", lambda: tmp_path / "nope.json")
    monkeypatch.setattr(config, "get", lambda k, d=None: None)
    assert brain.mcp_servers() == {}


def test_a_malformed_mcp_json_degrades_to_no_servers(monkeypatch, tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text("{ this is not json")
    monkeypatch.setattr(brain, "_mcp_path", lambda: p)
    monkeypatch.setattr(config, "get", lambda k, d=None: None)
    assert brain.mcp_servers() == {}, "a hand-edited mcp.json must not kill the agent lane"


def test_registered_mcp_servers_are_read(monkeypatch, tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps({"mcpServers": {"gmail": {"command": "npx", "args": ["x"]}}}))
    monkeypatch.setattr(brain, "_mcp_path", lambda: p)
    monkeypatch.setattr(config, "get", lambda k, d=None: None)
    assert "gmail" in brain.mcp_servers()


def test_config_servers_override_the_file(monkeypatch, tmp_path):
    p = tmp_path / "mcp.json"
    p.write_text(json.dumps({"mcpServers": {"gmail": {"command": "old"}}}))
    monkeypatch.setattr(brain, "_mcp_path", lambda: p)
    monkeypatch.setattr(
        config, "get",
        lambda k, d=None: {"gmail": {"command": "new"}} if k == "agent_mcp_servers" else d)
    assert brain.mcp_servers()["gmail"]["command"] == "new"


# --------------------------------------------------------------------------
# Fail-soft: no SDK, no CLI. This is what a fresh install looks like.
# --------------------------------------------------------------------------
def test_a_missing_sdk_raises_BrainUnavailable_not_a_bare_ImportError(monkeypatch):
    """router._research() catches Exception, but the message is what the user HEARS.
    A raw ImportError traceback is not an explanation."""
    import builtins
    real_import = builtins.__import__

    def no_sdk(name, *a, **k):
        if name == "claude_agent_sdk":
            raise ImportError("No module named 'claude_agent_sdk'")
        return real_import(name, *a, **k)

    monkeypatch.setattr(builtins, "__import__", no_sdk)
    with pytest.raises(brain.BrainUnavailable) as e:
        brain._sdk()
    assert "pip install claude-agent-sdk" in str(e.value), (
        "the error must tell the user how to FIX it")
    assert "no API key" in str(e.value).lower() or "api key" in str(e.value).lower()


def test_available_reports_a_reason_and_never_raises(monkeypatch):
    monkeypatch.setattr(brain, "_sdk", lambda: (_ for _ in ()).throw(
        brain.BrainUnavailable("the SDK isn't installed")))
    ok, reason = brain.available()
    assert ok is False
    assert "SDK" in reason


def test_available_reports_a_missing_claude_cli(monkeypatch):
    """The SDK is installed but the CLI (which holds the subscription login) isn't."""
    monkeypatch.setattr(brain, "_sdk", lambda: object())
    import shutil
    monkeypatch.setattr(shutil, "which", lambda n: None)
    ok, reason = brain.available()
    assert ok is False
    assert "claude" in reason and "PATH" in reason


def test_run_without_the_sdk_raises_BrainUnavailable(monkeypatch):
    """The agent lane's failure must be catchable by router._research()'s fallback."""
    monkeypatch.setattr(brain, "_sdk", lambda: (_ for _ in ()).throw(
        brain.BrainUnavailable("no sdk")))
    with pytest.raises(brain.BrainUnavailable):
        brain.run("do a thing")
    with pytest.raises(brain.BrainUnavailable):
        brain.agent_turn("do a thing")


def test_BrainUnavailable_and_BrainError_are_catchable_as_Exception():
    """router catches `except Exception` — these must not be BaseException."""
    assert issubclass(brain.BrainUnavailable, Exception)
    assert issubclass(brain.BrainError, Exception)


# --------------------------------------------------------------------------
# The permission bound. `tools` bounds the toolset; `allowed_tools` only
# auto-approves — the module's own docstring says both are needed or
# bypassPermissions hands the agent Bash whether you listed it or not.
# --------------------------------------------------------------------------
def test_the_default_toolset_is_bounded():
    assert brain.DEFAULT_TOOLS, "an empty default toolset means an agent that can do nothing"
    assert "Bash" in brain.DEFAULT_TOOLS
    for t in brain.DEFAULT_TOOLS:
        assert isinstance(t, str)


def test_max_turns_is_bounded_so_a_runaway_agent_is_not_a_runaway_bill():
    turns = int(config.get("agent_max_turns", 30))
    assert 0 < turns <= 100, f"agent_max_turns={turns} — that is a blank cheque"


# --------------------------------------------------------------------------
# THE STREAM. Two bugs that actually shipped, both the same family: the turn
# SUCCEEDED and we reported failure. Driven with a fake SDK stream — no network,
# no `claude` CLI, no quota spent.
# --------------------------------------------------------------------------
import asyncio                                          # noqa: E402

# A HARD `import claude_agent_sdk` here fails COLLECTION of this whole module — and
# with it the 19 tests above, which need no SDK at all — anywhere the SDK isn't
# installed. That is every CI runner that doesn't explicitly install it, and every
# dev who hasn't. CI now does install it (.github/workflows/ci.yml), so these run
# there; this guard keeps the rest of the file alive when it's absent.
#
# Importing the SDK spawns nothing and costs nothing: it is a library import, not a
# `claude` CLI call. The stream tests below drive a FAKE sdk.query.
try:
    import claude_agent_sdk as _sdk                     # noqa: E402
except ImportError:                                     # pragma: no cover
    _sdk = None

requires_sdk = pytest.mark.skipif(
    _sdk is None,
    reason="claude-agent-sdk isn't installed — `pip install claude-agent-sdk` "
           "(it needs no API key; it drives the `claude` CLI's own login)")

from core.fast import ClaudeQuotaError                  # noqa: E402


def _stream(*messages, raises=None):
    """A fake sdk.query: yield `messages`, then optionally blow up on the way out."""
    def _query(prompt, options):
        async def gen():
            for m in messages:
                yield m
            if raises is not None:
                raise raises
        return gen()
    return _query


def _say(s):
    return _sdk.AssistantMessage(content=[_sdk.TextBlock(text=s)], model="sonnet")


def _drive(monkeypatch, query_fn, timeout=30):
    monkeypatch.setattr(_sdk, "query", query_fn)
    return asyncio.run(brain._run_async("q", object(), _sdk, timeout))


# The CLI can emit a terminal frame with is_error=True, subtype="success" and an EMPTY
# errors list, then exit non-zero. The SDK turns that into a bare
# Exception("Claude Code returned an error result: success"). Letting it propagate out
# of the async-for discards a finished, correct, already-PAID-FOR answer.
_MALFORMED_TAIL = Exception("Claude Code returned an error result: success")


@requires_sdk
def test_a_malformed_terminal_frame_does_not_discard_the_answer(monkeypatch):
    """The agent did the work; only the last frame was broken. Trust the CONTENT."""
    out = _drive(monkeypatch, _stream(
        _say("The default uvicorn port is 8000.\nSUMMARY: It's 8000."),
        raises=_MALFORMED_TAIL,
    ))
    assert "8000" in out["text"], "completed work was thrown away"
    assert out["degraded"], "the answer limped home — say so, don't hide it"


@requires_sdk
def test_a_quota_notice_is_not_an_answer(monkeypatch):
    """
    A dry subscription arrives as ordinary assistant TEXT ("You've hit your session
    limit · resets 11:50pm") with api_error_status=429 — NOT as an SDK ProcessError.
    Returned as-is it would be saved to the vault and SPOKEN as though it were the
    research. It must raise, and carry the reset time so the router can say when to
    come back.
    """
    with pytest.raises(ClaudeQuotaError) as e:
        _drive(monkeypatch, _stream(
            _say("You've hit your session limit · resets 11:50pm (Asia/Calcutta)"),
            raises=_MALFORMED_TAIL,
        ))
    assert e.value.reset == "11:50pm"


@requires_sdk
def test_a_truly_empty_run_is_still_a_failure(monkeypatch):
    """The other side of the coin: no text AND a raise is a real failure."""
    with pytest.raises(brain.BrainError):
        _drive(monkeypatch, _stream(raises=Exception("everything is on fire")))


@requires_sdk
def test_a_clean_run_is_not_marked_degraded(monkeypatch):
    """Don't cry wolf: a turn that ended properly carries no degraded note."""
    out = _drive(monkeypatch, _stream(_say("All good.\nSUMMARY: fine.")))
    assert out["text"].startswith("All good.")
    assert out["degraded"] is None
