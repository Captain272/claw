"""
Background agent jobs — the non-blocking agent lane.

"claw agent research X" used to block the voice loop for 60-300s while the
OpenClaw agent ran. Now the router submits here and answers immediately; the
agent runs in a daemon thread and announces completion three ways:
  1. macOS notification (osascript)
  2. spoken one-line summary (tts)
  3. vault note tagged #agent (memory.save_note)

In-process registry only (no persistence across restarts yet), capped at
_MAX_JOBS — oldest finished jobs are evicted first, running ones never are.
"""
import collections
import json
import re
import subprocess
import threading
import time
import uuid

from . import config, memory, openclaw, tts

_MAX_JOBS = 50
_LOCK = threading.Lock()
_JOBS = collections.OrderedDict()  # job_id -> job dict (insertion order = age)


def submit(query):
    """Start an OpenClaw agent turn in the background. Returns the job_id."""
    job = {
        "id": uuid.uuid4().hex[:8],
        "query": query,
        "status": "running",          # running | done | failed
        "result": None,
        "started": time.time(),
        "finished": None,
    }
    with _LOCK:
        _JOBS[job["id"]] = job
        while len(_JOBS) > _MAX_JOBS:
            stale = next((k for k, j in _JOBS.items() if j["status"] != "running"), None)
            if stale is None:
                break  # everything is running — don't evict live jobs
            del _JOBS[stale]
    threading.Thread(target=_run, args=(job,), daemon=True).start()
    return job["id"]


def get(job_id):
    """One job's dict (a copy), or None."""
    with _LOCK:
        j = _JOBS.get(job_id)
        return dict(j) if j else None


def list_jobs():
    """All tracked jobs (copies), newest first."""
    with _LOCK:
        return [dict(j) for j in reversed(_JOBS.values())]


def status_summary():
    """A short spoken-friendly summary of the registry ("what are my agents doing?")."""
    js = list_jobs()
    if not js:
        return "No agents have run yet."
    running = [j for j in js if j["status"] == "running"]
    done = [j for j in js if j["status"] == "done"]
    failed = [j for j in js if j["status"] == "failed"]
    parts = []
    if running:
        names = "; ".join(_short(j["query"]) for j in running[:3])
        parts.append(f"{len(running)} running: {names}")
    if done:
        parts.append(f"{len(done)} finished — latest: {_short(done[0]['query'])}")
    if failed:
        parts.append(f"{len(failed)} failed")
    return "Agents: " + ". ".join(parts) + "."


# ---- internals ----

def _short(text, cap=60):
    text = " ".join((text or "").split())
    return text if len(text) <= cap else text[:cap - 1] + "…"


def _one_line(text, cap=160):
    """First 'SUMMARY:' line if present, else the first sentence."""
    m = re.search(r"SUMMARY:\s*(.+)$", text or "", re.IGNORECASE | re.MULTILINE)
    s = m.group(1) if m else re.split(r"(?<=[.!?])\s+", (text or "").strip(), 1)[0]
    return _short(s, cap)


def _run(job):
    try:
        result = openclaw.agent_turn(
            job["query"], timeout=config.get("agent_timeout", 180)
        )
        job["status"], job["result"] = "done", result
    except Exception as e:
        job["status"], job["result"] = "failed", f"{type(e).__name__}: {e}"
    job["finished"] = time.time()
    _announce(job)


def _notify(title, message):
    """macOS banner notification. Best-effort."""
    try:
        script = f"display notification {json.dumps(_short(message, 120))} with title {json.dumps(title)}"
        subprocess.run(["osascript", "-e", script], capture_output=True, timeout=10)
    except Exception:
        pass


def _announce(job):
    """Completion fan-out: notification + spoken summary + vault note. Never raises."""
    ok = job["status"] == "done"
    label = _short(job["query"])
    summary = _one_line(job["result"]) if ok else _short(job["result"] or "unknown error", 120)

    _notify("Claw agent " + ("done" if ok else "failed"), f"{label} — {summary}")
    try:
        if ok:
            tts.speak(f"Your agent finished {label}. {summary}")
        else:
            tts.speak(f"Your agent hit a problem with {label}.")
    except Exception:
        pass
    try:
        memory.save_note(
            title=f"Agent — {label}",
            body=(
                f"**Query:** {job['query']}\n\n"
                f"**Status:** {job['status']}\n\n"
                f"{job['result'] or ''}"
            ),
            tags=["agent"],
            source="claw-agent",
        )
    except Exception:
        pass
