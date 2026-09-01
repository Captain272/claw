"""
Driving the thing under test.

The system under test is a REAL Claw Core over HTTP — `POST /ask` in, answer +
`GET /brain/trace` out. Not an in-process import of the brain: the bench must
exercise the same path a voice turn takes, or it grades a lab specimen.

Two decisions worth defending:

* IT RUNS AGAINST THE REAL VAULT. Same call scripts/golden.py made, same reason:
  the supermemory backend returned zero results for weeks and a mocked vault would
  have sailed through the whole outage. Fixtures are namespaced `bench-*`, tracked,
  and removed on teardown; tasks the run creates are removed too. `--keep` leaves
  them for inspection and says so.

* IT BOOTS ITS OWN CORE on a spare port with $CLAW_CONFIG pointing at a derived
  config (the real one + the brain/model under test). The user's Claw.app on :8848
  is never touched and their config file is never rewritten — which is what makes
  an A/B of router vs agentic safe to run on a working machine.
"""
import contextlib
import os
import pathlib
import socket
import subprocess
import sys
import time

import requests
import yaml

ROOT = pathlib.Path(__file__).resolve().parent.parent
PORT = 8891                      # not 8848 (the app), not 8890 (golden.py)


# --------------------------------------------------------------------------
# capabilities — an unmet requirement is a SKIP, never a failure
# --------------------------------------------------------------------------

def capabilities():
    caps = set()
    try:
        from core import driver
        if driver.available():
            caps.add("screen")
    except Exception:
        pass
    try:
        from core import browser
        probe = getattr(browser, "is_connected", None) or getattr(browser, "available", None)
        if probe and probe():
            caps.add("browser")
    except Exception:
        pass
    return caps


def missing(scenario, caps):
    return [r for r in scenario["requires"] if r not in caps]


# --------------------------------------------------------------------------
# the core under test
# --------------------------------------------------------------------------

def write_config(run_dir, brain, model=None):
    """The active config + the brain under test, written into the run directory so a
    result is auditable months later: you can see exactly what was benchmarked."""
    from core import config
    raw = yaml.safe_load(pathlib.Path(config.config_path()).read_text()) or {}
    raw["brain_mode"] = brain
    if model:
        raw["agentic_model"] = model
    raw["port"] = PORT
    out = pathlib.Path(run_dir) / "config.used.yaml"
    out.write_text(yaml.safe_dump(raw, sort_keys=False, allow_unicode=True))
    return out


def port_busy(port):
    with contextlib.closing(socket.socket()) as s:
        s.settimeout(0.5)
        return s.connect_ex(("127.0.0.1", port)) == 0


def boot(config_path, port=PORT, log_path=None):
    """Start a core with $CLAW_CONFIG and wait for /health. Returns the Popen."""
    if port_busy(port):
        raise SystemExit(f"port {port} is already in use — stop it or pass --url")
    log_path = pathlib.Path(log_path or (ROOT / "bench" / "results" / "core.log"))
    log_path.parent.mkdir(parents=True, exist_ok=True)   # results/ is gitignored: a
                                                         # fresh clone has no such dir
    env = {**os.environ, "CLAW_CONFIG": str(config_path), "CLAW_PORT": str(port)}
    py = ROOT / ".venv/bin/python"
    log = open(log_path, "w")
    p = subprocess.Popen([str(py) if py.exists() else sys.executable, "-m", "core.server",
                          "--port", str(port)], cwd=ROOT, env=env,
                         stdout=log, stderr=subprocess.STDOUT)
    for _ in range(180):
        if p.poll() is not None:
            raise SystemExit(f"core exited during boot (rc={p.returncode}) — see {log_path}")
        try:
            if requests.get(f"http://127.0.0.1:{port}/health", timeout=2).ok:
                return p
        except Exception:
            pass
        time.sleep(1)
    p.terminate()
    raise SystemExit(f"core did not come up on :{port} — see {log_path}")


def reset(url):
    """Independence between scenarios. Best-effort: an older core without the endpoint
    keeps working, and the run says so rather than pretending the turns were isolated."""
    try:
        return bool(requests.post(f"{url}/brain/reset", timeout=30).ok)
    except Exception:
        return False


def ask(url, text, timeout, save=False):
    t0 = time.time()
    try:
        r = requests.post(f"{url}/ask", json={"text": text, "speak": False, "save": save},
                          timeout=timeout)
        r.raise_for_status()
        d = r.json()
    except Exception as e:
        return {"answer": "", "route": None, "note_path": None,
                "error": f"{type(e).__name__}: {e}", "elapsed": round(time.time() - t0, 2)}
    return {"answer": d.get("answer") or "", "route": d.get("route"),
            "note_path": d.get("note_path"), "error": d.get("error"),
            "elapsed": round(time.time() - t0, 2)}


def trace(url):
    """The tool calls of the turn we just ran. A core without /brain/trace (an older
    build) reports no calls rather than exploding — trace checks then read n/a."""
    try:
        r = requests.get(f"{url}/brain/trace", timeout=10)
        if not r.ok:
            return {"calls": [], "unavailable": True}
        return r.json()
    except Exception:
        return {"calls": [], "unavailable": True}


# --------------------------------------------------------------------------
# fixtures — planted before a scenario, removed after the run
# --------------------------------------------------------------------------

def seed(scenario):
    """Plant this scenario's facts/tasks. Returns handles for teardown."""
    from core import memory, tasks
    planted = {"facts": [], "tasks": []}
    for f in scenario.get("seed_facts") or []:
        key = f.get("fact_key") or f"bench-{scenario['id']}"
        p = memory.capture_fact(f["fact"], tags=["bench"], source="said", fact_key=key)
        said_on = f.get("said_on")
        if said_on:                       # rewrite the date: capture_fact stamps today
            text = p.read_text()
            for line in text.splitlines():
                if line.startswith("said_on:"):
                    text = text.replace(line, f"said_on: {said_on}", 1)
                    break
            p.write_text(text)
        planted["facts"].append(p)
    for t in scenario.get("seed_tasks") or []:
        planted["tasks"].append(tasks.add(t)["id"])
    return planted


def task_ids():
    from core import tasks
    return {t["id"] for t in tasks.all_tasks()}


def new_tasks(before):
    from core import tasks
    return [t for t in tasks.all_tasks() if t["id"] not in before]


def unseed(planted_facts, task_ids_to_drop):
    """Remove everything the run created. Uses tasks._rewrite because tasks.py has
    complete() but no delete() — a bench that only *ticks off* its litter still
    leaves litter in the user's real agenda."""
    from core import tasks
    for p in planted_facts:
        try:
            pathlib.Path(p).unlink()
        except OSError:
            pass
    drop = set(task_ids_to_drop)
    if drop:
        keep = [t for t in tasks.all_tasks() if t["id"] not in drop]
        tasks._rewrite(keep)
