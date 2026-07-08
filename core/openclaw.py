"""
Bridge to the OpenClaw brain.

agent_turn(...) -> a full OpenClaw agent turn via the gateway. Tool-capable
(web search, automations, schedules) and personalized (auto-injects USER.md /
IDENTITY.md / SOUL.md). Powerful but slow (~tens of seconds) -> heavy path only.
"""
import json
import os
import subprocess

DEFAULT_SESSION = "claw-core"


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
