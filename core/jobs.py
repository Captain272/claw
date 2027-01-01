"""
Background agent jobs — the non-blocking agent lane.

"claw agent research X" used to block the voice loop for 60-300s while the agent
ran. Now the router submits here and answers immediately; the agent runs in a
daemon thread and announces completion three ways:
  1. macOS notification (osascript)
  2. spoken one-line summary (tts)
  3. vault note tagged #agent (memory.save_note)

In-process registry only (no persistence across restarts yet), capped at
_MAX_JOBS — oldest finished jobs are evicted first, running ones never are.

The turn itself runs through core/brain.py (the official Claude Agent SDK, driven
by the `claude` CLI's subscription login — no API key). It used to run through
core/openclaw.py, which needed a gateway daemon on :18789 and died with it.

This is THE job system. SAVED agents (core/agents.py — named, re-runnable,
schedulable) do NOT have their own executor: agents.run() calls submit() here
with `agent=<name>` plus an `on_done` callback, and gets the same notification +
speech + vault-note fan-out for free. If you are about to write a second
background runner, don't — extend this one.
"""
import collections
import json
import re
import subprocess
import threading
import time
import uuid

from . import brain, config, context, fast, memory, tts

_MAX_JOBS = 50
_LOCK = threading.Lock()
_JOBS = collections.OrderedDict()  # job_id -> job dict (insertion order = age)


def submit(query, agent=None, label=None, on_done=None):
    """
    Start an agent turn in the background (core/brain.py). Returns the job_id.

    `agent`   -> the SAVED agent's name when this run came from core/agents.py
                 (None for a one-shot "claw agent, …" turn). It's what lets /jobs
                 and the status lane say WHICH agent, not just "an agent".
    `label`   -> what to call this job out loud. Defaults to the query text, which
                 is right for a one-shot but wrong for a saved agent — nobody wants
                 their 800-character prompt read back at them.
    `on_done` -> called with the finished job dict after the announce fan-out.
                 Wrapped: a callback bug must not kill the worker thread.
    """
    job = {
        "id": uuid.uuid4().hex[:8],
        "query": query,
        "agent": agent,                   # saved-agent name, or None for a one-shot
        "label": label or _short(query),
        "status": "running",              # running | done | failed
        "result": None,
        "note_path": None,
        "usage": None,                    # cost receipt from core/brain.py once done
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
    threading.Thread(target=_run, args=(job, on_done), daemon=True).start()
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
    """
    A short spoken-friendly summary of the registry ("what are my agents doing?").

    Answers BOTH halves: the one-shot jobs in this registry, and the SAVED agents
    in core/agents.py (what's running, what's scheduled next, what a sleeping Mac
    made them miss). The saved half is appended HERE rather than in core/router.py
    on purpose — the `status` lane calls this one function, so saved agents show up
    in "what are my agents doing?" with no router change at all.
    """
    js = list_jobs()
    saved = ""
    try:                                   # lazy import: core.agents imports us
        from . import agents
        saved = agents.status_summary()
    except Exception as e:                 # a registry bug must not eat the answer
        print(f"[claw] jobs: saved-agent summary failed ({e})", flush=True)

    if not js:
        return saved or "No agents have run yet."
    running = [j for j in js if j["status"] == "running"]
    done = [j for j in js if j["status"] == "done"]
    failed = [j for j in js if j["status"] == "failed"]
    parts = []
    if running:
        names = "; ".join(j["label"] for j in running[:3])
        parts.append(f"{len(running)} running: {names}")
    if done:
        parts.append(f"{len(done)} finished — latest: {done[0]['label']}")
    if failed:
        parts.append(f"{len(failed)} failed")
    line = "Agents: " + ". ".join(parts) + "."
    return f"{line} {saved}".strip() if saved else line


# ---- internals ----

def _short(text, cap=60):
    text = " ".join((text or "").split())
    return text if len(text) <= cap else text[:cap - 1] + "…"


def one_line(text, cap=160):
    """
    First 'SUMMARY:' line if present, else the first sentence.

    Public because core/agents.py records the same one-liner in a saved agent's
    run history — what you HEAR when a run finishes and what the history SHOWS
    must be the same sentence.
    """
    m = re.search(r"SUMMARY:\s*(.+)$", text or "", re.IGNORECASE | re.MULTILINE)
    s = m.group(1) if m else re.split(r"(?<=[.!?])\s+", (text or "").strip(), 1)[0]
    return _short(s, cap)


_one_line = one_line          # back-compat for the old private name


def _run(job, on_done=None):
    try:
        # active skills ride into the agent turn too (context.agent_message) —
        # a skill the user switched on must apply to the slow lane as well
        out = brain.run(
            context.agent_message(job["query"]),
            lane="agent",
            timeout=config.get("agent_timeout", 300),
        )
        job["status"], job["result"] = "done", out["text"]
        # the cost receipt rides back on the job: the agent lane is the expensive
        # lane, and /jobs should be able to say what a run actually cost
        job["usage"] = {
            k: out.get(k) for k in
            ("cost_usd", "seconds", "turns", "tools", "input_tokens",
             "output_tokens", "cache_read_tokens", "cache_write_tokens")
        }
    except fast.ClaudeQuotaError as e:
        # A dry subscription is not a crash, and must not be reported as one. Say the
        # one honest sentence (with the reset time when the CLI gave us one) — the same
        # thing every other lane says — instead of "BrainError: ... error result:
        # success", which is what the user actually saw before this branch existed.
        reset = getattr(e, "reset", None)
        job["status"] = "failed"
        if isinstance(e, fast.ClaudeAuthError):
            # a dead sign-in: same "not a crash" handling, different sentence. Before
            # this branch the CLI's "Failed to authenticate." came back as the agent's
            # RESULT and a scheduled agent recorded the run as ok.
            job["result"] = ("Claude sign-in has expired — run `claude auth login` in a "
                             "terminal, then run this agent again.")
            job["auth"] = True
        else:
            job["result"] = (f"Out of Claude quota — this agent will run again after the "
                             f"reset at {reset}." if reset else
                             "Out of Claude quota — try this agent again after the reset.")
            job["quota"] = True
    except brain.BrainUnavailable as e:
        # the lane is not wired up (no SDK / no CLI login) — that's a setup problem,
        # and the user needs the actionable sentence, not a traceback
        job["status"], job["result"] = "failed", str(e)
    except Exception as e:
        job["status"], job["result"] = "failed", f"{type(e).__name__}: {e}"
    job["finished"] = time.time()
    _announce(job)
    if on_done:
        try:
            on_done(dict(job))
        except Exception as e:   # a saved agent's bookkeeping must not kill the run
            print(f"[claw] jobs: on_done callback failed ({e})", flush=True)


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
    label = job.get("label") or _short(job["query"])
    summary = one_line(job["result"]) if ok else _short(job["result"] or "unknown error", 120)

    _notify("Claw agent " + ("done" if ok else "failed"), f"{label} — {summary}")
    try:
        if ok:
            tts.speak(f"Your agent finished {label}. {summary}")
        else:
            tts.speak(f"Your agent hit a problem with {label}.")
    except Exception:
        pass
    try:
        # the note path rides back on the job dict so a SAVED agent's run history
        # can link to what the run actually produced (core/agents.py records it)
        path = memory.save_note(
            title=f"Agent — {label}",
            body=(
                f"**Query:** {job['query']}\n\n"
                f"**Status:** {job['status']}\n\n"
                f"{job['result'] or ''}"
            ),
            tags=["agent"],
            source="claw-agent",
        )
        job["note_path"] = str(path)
    except Exception:
        pass
