"""
Bridge to the OpenClaw brain.

Two surfaces:
  * agent_turn(...)  -> a full OpenClaw agent turn via the gateway. Tool-capable
    (web search, automations, schedules) and personalized (auto-injects USER.md /
    IDENTITY.md / SOUL.md). Powerful but slow (~tens of seconds) -> heavy path only.
  * openrouter_key() -> the user's OpenRouter key from OpenClaw's auth store, so the
    fast path can hit the model API directly without the agent overhead.
"""
import json
import os
import pathlib
import subprocess

AUTH_PROFILES = pathlib.Path(
    "~/.openclaw/agents/main/agent/auth-profiles.json"
).expanduser()

DEFAULT_SESSION = "claw-core"


_ENV_FILE = pathlib.Path(__file__).resolve().parent.parent / ".env"


def openrouter_key():
    """
    OpenRouter key, resolved in order:
      1. OPENROUTER_API_KEY env var
      2. OPENROUTER_API_KEY in the project .env
      3. OpenClaw's auth store (shared with the gateway)
    Lets Claw use a fresh key without mutating OpenClaw's config.
    """
    env = os.environ.get("OPENROUTER_API_KEY")
    if env:
        return env.strip()
    if _ENV_FILE.exists():
        for line in _ENV_FILE.read_text().splitlines():
            line = line.strip()
            if line.startswith("OPENROUTER_API_KEY=") and not line.startswith("#"):
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    data = json.loads(AUTH_PROFILES.read_text())
    prof = data.get("profiles", {}).get("openrouter:default", {})
    key = prof.get("key")
    if not key:
        raise RuntimeError("No OpenRouter key in env, .env, or OpenClaw auth profiles")
    return key


def agent_turn(message, session_id=DEFAULT_SESSION, timeout=300, thinking=None):
    """
    Run one OpenClaw agent turn (gateway). Returns the assistant's visible text.
    Raises on failure.
    """
    cmd = ["openclaw", "agent", "--session-id", session_id, "--json", "-m", message]
    if thinking:
        cmd += ["--thinking", thinking]
    proc = subprocess.run(
        cmd, capture_output=True, text=True, timeout=timeout, env=os.environ.copy()
    )
    out = proc.stdout.strip()
    if not out:
        raise RuntimeError(f"openclaw agent returned no output: {proc.stderr[-400:]}")
    data = json.loads(out)
    meta = data.get("meta", {})
    text = meta.get("finalAssistantVisibleText")
    if text:
        return text.strip()
    payloads = data.get("payloads") or []
    if payloads and payloads[0].get("text"):
        return payloads[0]["text"].strip()
    raise RuntimeError("openclaw agent produced no assistant text")
