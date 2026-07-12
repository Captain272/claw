"""
Saved agents — named, re-runnable, schedulable background workers.

core/jobs.py gives you a ONE-SHOT agent: "claw agent, research X" runs once,
notifies, writes a vault note, and is then gone. This module is the other half —
an agent you can NAME, SAVE, RUN AGAIN, and put on a schedule.

    ---
    name: Market Brief
    description: One line shown on the card.
    schedule: "0 9 * * *"        # cron-ish, or null for manual-only
    enabled: true
    created: 2026-07-12T09:00:00
    ---
    <markdown body — the PROMPT the agent is run with>

Design notes
------------
* **Markdown + front-matter, not YAML docs.** Same convention as core/skills.py
  (~/.claw/skills/*.md): the body IS the instruction, so an agent is readable,
  hand-editable, and diffable — and one parser/one mental model covers both
  libraries. The registry lives in ~/.claw/agents/ (config `agents_dir`).

* **Definition in the file, RUN STATE outside it.** The .md holds what the user
  authored (name/description/schedule/enabled/prompt). Everything a run produces
  — last_run, last_result, next_run, the run history — lives in
  ~/.claw/agents.state.json. A run therefore never rewrites the file the user
  wrote (the same split skills.py makes for its active-set), so a hand-authored
  agent survives being executed.

* **One job system.** run() dispatches through core/jobs.submit() — the existing
  background-job machinery, with its notification + spoken summary + vault note.
  There is no second executor. The job carries the agent name back, and its
  completion callback appends the history entry.

* **Fail soft.** A malformed agent file is skipped with a log line. Nothing here
  may raise into a voice turn or take down the scheduler thread.

SCHEDULER GUARANTEES — read this before trusting it
---------------------------------------------------
This is a laptop app, not cron. The scheduler is ONE daemon thread inside the
core process, ticking every `agent_tick_seconds` (default 30s). Therefore:

  * It only fires while Claw Core is RUNNING. Quit the app and nothing fires.
  * A closed lid / sleeping Mac does not fire anything. macOS does not wake us.
  * next_run is PERSISTED (agents.state.json), so a restart neither loses a
    schedule nor double-fires one that already ran.
  * A run whose time passed while we were asleep/quit is a MISSED run, and it is
    made VISIBLE, never silently swallowed:
      - `agent_catchup: true` (default) -> it runs late, and the history entry
        records `late_by` seconds + `trigger: "catchup"`. The card says "ran late".
      - `agent_catchup: false`          -> a `status: "missed"` entry is written
                                           and the run is skipped.
    Either way you can see it happened. What we will NOT do is pretend a 9am
    brief that ran at 4pm was on time.
  * Firing accuracy is +/- one tick, and a run that is still going when its next
    slot comes up is SKIPPED (not queued) — a 4-minute agent on an every-minute
    schedule must not fork-bomb the machine.
"""
import datetime as _dt
import json
import os
import pathlib
import re
import threading
import time

try:
    import yaml
except ImportError:  # pragma: no cover — pyyaml is a hard dep of core.config too
    yaml = None

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import config, jobs

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)
_LOCK = threading.RLock()          # guards the state file (r-m-w) — not the .md files
_RUNNING = set()                   # agent ids with a job in flight (no double-fire)


# ---- paths -----------------------------------------------------------------

def agents_dir():
    """~/.claw/agents (override with config `agents_dir`). Created on demand."""
    p = pathlib.Path(
        os.path.expanduser(str(config.get("agents_dir") or "~/.claw/agents"))
    )
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"[claw] agents: cannot create {p}: {e}", flush=True)
    return p


def _state_path():
    return agents_dir().parent / "agents.state.json"


def _load_state():
    """{agent_id: {next_run, last_run, last_ok, last_summary, history[]}} — never raises."""
    try:
        data = json.loads(_state_path().read_text())
        agents = data.get("agents")
        return agents if isinstance(agents, dict) else {}
    except FileNotFoundError:
        return {}
    except Exception as e:
        print(f"[claw] agents: unreadable state file ({e}) — starting empty", flush=True)
        return {}


def _save_state(state):
    """Atomic write — a half-written state file would lose every schedule."""
    path = _state_path()
    try:
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps({"agents": state}, indent=2))
        tmp.replace(path)
        return True
    except OSError as e:
        print(f"[claw] agents: cannot persist state: {e}", flush=True)
        return False


def _mutate_state(agent_id, fn):
    """Read-modify-write one agent's state slot under the lock. Returns the slot."""
    with _LOCK:
        state = _load_state()
        slot = state.get(agent_id) or {}
        fn(slot)
        state[agent_id] = slot
        _save_state(state)
        return dict(slot)


# ---- cron-ish schedules ----------------------------------------------------
#
# A tiny 5-field cron (min hour day-of-month month day-of-week) with *, lists,
# ranges and */step. Deliberately small: enough for "every day at 9am" and
# "every 15 minutes", and honest about being nothing more.

_CRON_ALIASES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
}

_DOW_NAMES = {"sun": 0, "mon": 1, "tue": 2, "tues": 2, "wed": 3, "thu": 4, "thur": 4,
              "thurs": 4, "fri": 5, "sat": 6}
_MON_NAMES = {"jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6, "jul": 7,
              "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12}


def _field_int(tok, names):
    tok = tok.strip().lower()
    if names and tok[:4] in names:
        return names[tok[:4]]
    if names and tok[:3] in names:
        return names[tok[:3]]
    return int(tok)


def _parse_field(spec, lo, hi, names=None):
    """One cron field -> the set of matching values. Raises ValueError when bad."""
    out = set()
    for part in str(spec).split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty field")
        step = 1
        if "/" in part:
            part, raw_step = part.split("/", 1)
            step = int(raw_step)
            if step < 1:
                raise ValueError("step must be >= 1")
            part = part or "*"
        if part == "*":
            start, end = lo, hi
        elif "-" in part.strip("-"):
            a, b = part.split("-", 1)
            start, end = _field_int(a, names), _field_int(b, names)
        else:
            start = end = _field_int(part, names)
            end = start if step == 1 else hi     # "5/2" means 5,7,9,… like cron
        if start < lo or end > hi or start > end:
            raise ValueError(f"{part} out of range {lo}-{hi}")
        out.update(range(start, end + 1, step))
    if not out:
        raise ValueError("field matches nothing")
    return out


def parse_cron(spec):
    """
    "0 9 * * *" -> (minutes, hours, doms, months, dows) sets. Raises ValueError.
    dow: 0=Sunday .. 6=Saturday (7 also accepted as Sunday). Names work: mon-fri.
    """
    s = str(spec or "").strip()
    s = _CRON_ALIASES.get(s.lower(), s)
    fields = s.split()
    if len(fields) != 5:
        raise ValueError("a cron schedule needs 5 fields: minute hour day month weekday")
    minutes = _parse_field(fields[0], 0, 59)
    hours = _parse_field(fields[1], 0, 23)
    doms = _parse_field(fields[2], 1, 31)
    months = _parse_field(fields[3], 1, 12, _MON_NAMES)
    dows = {d % 7 for d in _parse_field(fields[4], 0, 7, _DOW_NAMES)}
    return minutes, hours, doms, months, dows


def _cron_dow(dt):
    """python Monday=0..Sunday=6 -> cron Sunday=0..Saturday=6."""
    return (dt.weekday() + 1) % 7


def next_after(spec, after=None):
    """
    The next datetime STRICTLY after `after` (default: now) that `spec` matches.
    Day-stepping, so the worst case is ~366 iterations of the outer loop, not
    half a million minutes. Returns None when nothing matches within a year.
    """
    minutes, hours, doms, months, dows = parse_cron(spec)
    cur = (after or _dt.datetime.now()).replace(second=0, microsecond=0) + _dt.timedelta(minutes=1)
    # cron's dom/dow OR-rule: when BOTH are restricted, either may match
    dom_any = doms == set(range(1, 32))
    dow_any = dows == set(range(0, 7))
    limit = cur + _dt.timedelta(days=366)
    while cur < limit:
        if cur.month not in months:
            cur = (cur.replace(day=1) + _dt.timedelta(days=32)).replace(
                day=1, hour=0, minute=0)
            continue
        day_ok = (
            (cur.day in doms and _cron_dow(cur) in dows) if (not dom_any and not dow_any)
            else ((cur.day in doms) if dow_any else (_cron_dow(cur) in dows))
            if not (dom_any and dow_any) else True
        )
        if not day_ok:
            cur = (cur + _dt.timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cur.hour not in hours:
            cur = (cur + _dt.timedelta(hours=1)).replace(minute=0)
            continue
        if cur.minute not in minutes:
            cur += _dt.timedelta(minutes=1)
            continue
        return cur
    return None


_EVERY_N = re.compile(r"every\s+(\d+)\s*(minute|min|hour|hr)s?\b", re.IGNORECASE)
_AT_TIME = re.compile(
    r"\bat\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)?|\b(\d{1,2}):(\d{2})\s*(am|pm)?\b",
    re.IGNORECASE)
_DOW_WORDS = {"monday": 1, "tuesday": 2, "wednesday": 3, "thursday": 4,
              "friday": 5, "saturday": 6, "sunday": 0}


def parse_schedule(text):
    """
    Plain language -> a cron string, or None when there's no schedule in `text`.

      "every day at 9am"        -> "0 9 * * *"
      "every morning at 9"      -> "0 9 * * *"
      "weekdays at 8:30"        -> "30 8 * * 1-5"
      "every monday at 10am"    -> "0 10 * * 1"
      "every 15 minutes"        -> "*/15 * * * *"
      "every 2 hours"           -> "0 */2 * * *"
      "0 9 * * *"               -> passthrough (already cron)

    Deliberately a small grammar. Anything it can't read comes back None, and the
    caller says so out loud rather than inventing a time.
    """
    s = " ".join(str(text or "").split()).strip()
    if not s:
        return None
    if s.lower() in _CRON_ALIASES:
        return _CRON_ALIASES[s.lower()]
    if len(s.split()) == 5:                        # already a cron expression?
        try:
            parse_cron(s)
            return s
        except ValueError:
            pass
    low = s.lower()

    m = _EVERY_N.search(low)
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit.startswith("min"):
            return f"*/{max(1, min(n, 59))} * * * *" if n < 60 else "0 * * * *"
        return f"0 */{max(1, min(n, 23))} * * *"
    if re.search(r"\bevery\s+minute\b", low):
        return "* * * * *"
    if re.search(r"\bevery\s+hour\b|\bhourly\b", low):
        return "0 * * * *"

    # a time of day: "at 9", "at 9am", "at 09:30", "9:30pm"
    hour, minute = None, 0
    tm = _AT_TIME.search(low)
    if tm:
        if tm.group(1):
            hour = int(tm.group(1))
            minute = int(tm.group(2) or 0)
            ampm = tm.group(3)
        else:
            hour = int(tm.group(4))
            minute = int(tm.group(5))
            ampm = tm.group(6)
        if ampm == "pm" and hour < 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
        elif ampm is None:
            # bare hour + a daypart word ("every evening at 9" -> 21:00)
            if re.search(r"\b(evening|night|afternoon)\b", low) and hour < 12:
                hour += 12
        if not (0 <= hour <= 23 and 0 <= minute <= 59):
            return None
    else:
        for word, h in (("morning", 9), ("noon", 12), ("evening", 18), ("night", 21)):
            if re.search(rf"\bevery\s+\w*\s*{word}\b|\b{word}\b", low) and \
               re.search(r"\bevery\b|\bdaily\b|\beach\b", low):
                hour = h
                break
        if hour is None:
            return None

    for word, dow in _DOW_WORDS.items():
        if word in low:
            return f"{minute} {hour} * * {dow}"
    if re.search(r"\bweekday|\bwork ?day|\bmon(day)?\s*(to|-|through)\s*fri", low):
        return f"{minute} {hour} * * 1-5"
    if re.search(r"\bweekend", low):
        return f"{minute} {hour} * * 0,6"
    if re.search(r"\bevery day\b|\bdaily\b|\beach day\b|\bevery morning\b|"
                 r"\bevery evening\b|\bevery night\b|\bevery afternoon\b", low):
        return f"{minute} {hour} * * *"
    # "at 9am" with no cadence word — a bare time is a DAILY time. Saying it out
    # loud is the caller's job; guessing "once, tomorrow" would be worse.
    return f"{minute} {hour} * * *"


_DESC_DOW = {0: "Sunday", 1: "Monday", 2: "Tuesday", 3: "Wednesday", 4: "Thursday",
             5: "Friday", 6: "Saturday"}


def describe(spec):
    """A cron string as a human/spoken phrase ("every day at 9:00 AM"). "" for None."""
    if not spec:
        return ""
    try:
        minutes, hours, doms, months, dows = parse_cron(spec)
    except ValueError:
        return str(spec)
    fields = str(spec).split()
    if len(fields) == 5 and fields[0].startswith("*/"):
        return f"every {fields[0][2:]} minutes"
    if len(fields) == 5 and fields[0] == "*":
        return "every minute"
    if len(fields) == 5 and fields[1].startswith("*/"):
        return f"every {fields[1][2:]} hours"
    if len(hours) == 24:
        return f"hourly at :{min(minutes):02d}"
    if len(minutes) != 1 or len(hours) != 1:
        return str(spec)
    h, mi = min(hours), min(minutes)
    t = _dt.time(h, mi).strftime("%-I:%M %p")
    if dows == {1, 2, 3, 4, 5}:
        when = "every weekday"
    elif dows == {0, 6}:
        when = "every weekend day"
    elif len(dows) == 1 and dows != set(range(7)):
        when = f"every {_DESC_DOW[min(dows)]}"
    elif len(dows) == 7 and len(doms) == 31:
        when = "every day"
    else:
        return str(spec)
    return f"{when} at {t}"


# ---- loading ---------------------------------------------------------------

def slug(name):
    """'Market Brief' -> 'market-brief'. The stable id used everywhere."""
    s = re.sub(r"[^a-z0-9]+", "-", str(name).strip().lower()).strip("-")
    return s or "agent"


def _parse(path):
    """One agent file -> dict (definition only), or None when malformed."""
    try:
        raw = path.read_text(errors="ignore")
    except OSError as e:
        print(f"[claw] agents: cannot read {path.name}: {e}", flush=True)
        return None

    m = _FRONT_MATTER.match(raw)
    if not m:
        print(f"[claw] agents: skipping {path.name} — no YAML front-matter", flush=True)
        return None
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception as e:
        print(f"[claw] agents: skipping {path.name} — bad front-matter: {e}", flush=True)
        return None
    if not isinstance(meta, dict):
        print(f"[claw] agents: skipping {path.name} — front-matter is not a mapping",
              flush=True)
        return None

    prompt = (m.group(2) or "").strip()
    if not prompt:
        print(f"[claw] agents: skipping {path.name} — empty body (no prompt to run)",
              flush=True)
        return None
    name = str(meta.get("name") or path.stem).strip()

    schedule = meta.get("schedule")
    schedule = str(schedule).strip() if schedule else None
    if schedule:
        try:
            parse_cron(schedule)
        except ValueError as e:                    # keep the agent, drop the bad schedule
            print(f"[claw] agents: {path.name} has an unusable schedule "
                  f"({schedule!r}: {e}) — treating it as manual-only", flush=True)
            schedule = None

    return {
        "id": slug(name),
        "name": name,
        "description": str(meta.get("description") or "").strip(),
        "prompt": prompt,
        "schedule": schedule,
        "schedule_human": describe(schedule),
        "enabled": bool(meta.get("enabled", True)),
        "created": str(meta.get("created") or ""),
        "path": str(path),
    }


def _hydrate(a):
    """Definition + run state -> the full agent dict the API/UI sees."""
    slot = _load_state().get(a["id"]) or {}
    hist = slot.get("history") or []
    a["last_run"] = slot.get("last_run")
    a["last_ok"] = slot.get("last_ok")
    a["last_result"] = slot.get("last_summary")
    a["last_status"] = slot.get("last_status")
    a["last_note_path"] = slot.get("last_note_path")
    a["next_run"] = slot.get("next_run") if (a["schedule"] and a["enabled"]) else None
    a["runs"] = len(hist)
    a["history"] = hist
    a["running"] = a["id"] in _RUNNING
    return a


def list_agents():
    """Every saved agent, newest-scheduled first then alphabetical. Never raises."""
    out = []
    for p in sorted(agents_dir().glob("*.md")):
        a = _parse(p)
        if a:
            out.append(_hydrate(a))
    out.sort(key=lambda a: (not bool(a["schedule"]), a["name"].lower()))
    return out


def get(name):
    """One agent by name or id (with run state). None when unknown."""
    want = slug(name)
    path = agents_dir() / f"{want}.md"
    if path.exists():
        a = _parse(path)
        if a:
            return _hydrate(a)
    return next((a for a in list_agents() if a["id"] == want), None)


# ---- authoring -------------------------------------------------------------

def _write(path, meta, prompt):
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    path.write_text(f"---\n{front}\n---\n\n{prompt.strip()}\n")


def _now_iso():
    return _dt.datetime.now().replace(microsecond=0).isoformat()


def create(name, prompt, description="", schedule=None, enabled=True):
    """
    Save a new agent (~/.claw/agents/<slug>.md). Returns the agent dict.
    ValueError on bad input or a name collision — callers turn that into a 4xx.
    """
    name = str(name or "").strip()
    prompt = str(prompt or "").strip()
    if not name:
        raise ValueError("name is required")
    if not prompt:
        raise ValueError("prompt is required — the prompt IS the agent")
    cron = _normalize_schedule(schedule)

    path = agents_dir() / f"{slug(name)}.md"
    if path.exists():
        raise ValueError(f"an agent named {name!r} already exists")

    _write(path, {
        "name": name,
        "description": str(description or "").strip(),
        "schedule": cron,
        "enabled": bool(enabled),
        "created": _now_iso(),
    }, prompt)

    a = _parse(path)
    if not a:                                      # we just wrote it; be paranoid
        raise ValueError("agent was written but could not be parsed back")
    _reschedule(a)
    return _hydrate(a)


def _normalize_schedule(schedule):
    """None/"" -> None. A cron string or a phrase -> cron. Raises on nonsense."""
    if schedule is None:
        return None
    s = str(schedule).strip()
    if not s:
        return None
    cron = parse_schedule(s)
    if not cron:
        raise ValueError(f"I couldn't read {s!r} as a schedule — try "
                         f"'every day at 9am' or a cron line like '0 9 * * *'")
    parse_cron(cron)                               # validate; raises ValueError
    return cron


def update(name, **fields):
    """
    Edit a saved agent in place. Accepts name, description, prompt, schedule,
    enabled. The FILE NAME (and so the id, and so the state/history key) never
    changes — renaming an agent must not orphan its run history.
    Returns the agent dict; None when unknown; ValueError on bad input.
    """
    a = get(name)
    if a is None:
        return None
    path = pathlib.Path(a["path"])

    prompt = str(fields.get("prompt", a["prompt"]) or "").strip()
    if not prompt:
        raise ValueError("prompt is required — the prompt IS the agent")
    new_name = str(fields.get("name", a["name"]) or "").strip()
    if not new_name:
        raise ValueError("name is required")
    schedule = (_normalize_schedule(fields["schedule"]) if "schedule" in fields
                else a["schedule"])
    enabled = bool(fields.get("enabled", a["enabled"]))

    _write(path, {
        "name": new_name,
        "description": str(fields.get("description", a["description"]) or "").strip(),
        "schedule": schedule,
        "enabled": enabled,
        "created": a["created"] or _now_iso(),
    }, prompt)

    out = _parse(path)
    if not out:
        raise ValueError("agent was written but could not be parsed back")
    _reschedule(out)
    return _hydrate(out)


def delete(name):
    """Delete an agent's .md and its run state. Returns the deleted card, or None."""
    a = get(name)
    if a is None:
        return None
    try:
        pathlib.Path(a["path"]).unlink()
    except OSError as e:
        raise ValueError(f"could not delete {a['name']}: {e}")
    with _LOCK:
        state = _load_state()
        if a["id"] in state:
            del state[a["id"]]
            _save_state(state)
    return a


def enable(name):
    """Switch an agent on (a schedule starts firing again)."""
    return update(name, enabled=True)


def disable(name):
    """Switch an agent off. The definition stays; nothing fires."""
    return update(name, enabled=False)


# ---- running ---------------------------------------------------------------

def _reschedule(a, from_time=None):
    """Persist the next fire time for `a` (None when it can't/shouldn't fire)."""
    nxt = None
    if a.get("schedule") and a.get("enabled"):
        try:
            n = next_after(a["schedule"], from_time)
            nxt = n.timestamp() if n else None
        except ValueError:
            nxt = None
    _mutate_state(a["id"], lambda s: s.update({"next_run": nxt}))
    return nxt


def _record(agent_id, job, trigger, scheduled_for=None, late_by=None):
    """Append one run to the agent's history and update its last_* summary."""
    cap = int(config.get("agent_history_max", 20))
    ok = job.get("status") == "done"
    summary = jobs.one_line(job.get("result") or "") if ok else \
        str(job.get("result") or "unknown error")[:200]
    entry = {
        "job_id": job.get("id"),
        "trigger": trigger,                        # manual | schedule | catchup
        "started": job.get("started"),
        "finished": job.get("finished"),
        "ok": ok,
        "status": job.get("status"),
        "summary": summary,
        "note_path": job.get("note_path"),
    }
    if scheduled_for:
        entry["scheduled_for"] = scheduled_for
    if late_by:
        entry["late_by"] = round(late_by)

    def _apply(s):
        hist = [e for e in (s.get("history") or []) if e.get("job_id") != entry["job_id"]]
        hist.insert(0, entry)
        s["history"] = hist[:cap]
        s["last_run"] = entry["finished"] or entry["started"]
        s["last_ok"] = ok
        s["last_status"] = entry["status"]
        s["last_summary"] = summary
        s["last_note_path"] = entry["note_path"]

    _mutate_state(agent_id, _apply)


def _record_missed(a, scheduled_for):
    """Catch-up is OFF and the slot passed while we were down — say so in history."""
    cap = int(config.get("agent_history_max", 20))
    entry = {
        "job_id": None, "trigger": "schedule", "started": scheduled_for,
        "finished": time.time(), "ok": False, "status": "missed",
        "summary": "Missed — Claw wasn't running (asleep or quit) when this was due.",
        "note_path": None, "scheduled_for": scheduled_for,
    }

    def _apply(s):
        hist = [entry] + (s.get("history") or [])
        s["history"] = hist[:cap]
        s["last_run"] = entry["finished"]
        s["last_ok"] = False
        s["last_status"] = "missed"
        s["last_summary"] = entry["summary"]

    _mutate_state(a["id"], _apply)


def run(name, trigger="manual", scheduled_for=None, late_by=None):
    """
    Run a saved agent NOW, through the existing core/jobs.py machinery.
    Returns the job_id. Raises ValueError when the agent is unknown, LookupError
    when it's already running (we skip rather than stack runs).
    """
    a = get(name)
    if a is None:
        raise ValueError(f"unknown agent: {name}")
    with _LOCK:
        if a["id"] in _RUNNING:
            raise LookupError(f"{a['name']} is already running")
        _RUNNING.add(a["id"])

    def _done(job):
        try:
            _record(a["id"], job, trigger, scheduled_for, late_by)
        finally:
            with _LOCK:
                _RUNNING.discard(a["id"])

    try:
        return jobs.submit(a["prompt"], agent=a["name"], label=a["name"], on_done=_done)
    except Exception:
        with _LOCK:
            _RUNNING.discard(a["id"])
        raise


def status_summary():
    """
    Saved agents, as one spoken-friendly line — the SAVED half of "what are my
    agents doing?". core/jobs.status_summary() calls this and appends it to the
    one-shot job summary, so the existing `status` lane in core/router.py picks
    saved agents up with no router change at all.
    Returns "" when there are no saved agents.
    """
    try:
        items = list_agents()
    except Exception:
        return ""
    if not items:
        return ""
    running = [a for a in items if a["running"]]
    scheduled = [a for a in items if a["schedule"] and a["enabled"]]
    parts = [f"{len(items)} saved agent{'s' if len(items) != 1 else ''}"]
    if running:
        parts.append("running now: " + ", ".join(a["name"] for a in running[:3]))
    if scheduled:
        nxt = min(scheduled, key=lambda a: a["next_run"] or float("inf"))
        if nxt.get("next_run"):
            when = _dt.datetime.fromtimestamp(nxt["next_run"]).strftime("%-I:%M %p")
            parts.append(f"next up {nxt['name']} at {when}")
        else:
            parts.append(f"{len(scheduled)} on a schedule")
    missed = [a for a in items if a.get("last_status") == "missed"]
    if missed:
        parts.append(f"{len(missed)} missed a scheduled run while Claw was off")
    return "Saved agents: " + "; ".join(parts) + "."


# ---- the scheduler ---------------------------------------------------------
#
# ONE daemon thread. See the guarantees block at the top of this file — this is
# not cron, and the code below is careful to make that visible rather than fake it.

_TICKER = None


def start_scheduler():
    """Start the schedule ticker (idempotent). Off entirely with `agents_enabled: false`."""
    global _TICKER
    if not config.get("agents_enabled", True):
        print("[claw] agents: scheduler disabled (agents_enabled: false)", flush=True)
        return None
    with _LOCK:
        if _TICKER and _TICKER.is_alive():
            return _TICKER
        _TICKER = threading.Thread(target=_tick_loop, name="claw-agent-scheduler",
                                   daemon=True)
        _TICKER.start()
    n = len([a for a in list_agents() if a["schedule"] and a["enabled"]])
    print(f"[claw] agents: scheduler up — {n} scheduled of {len(list_agents())} saved "
          f"(tick {config.get('agent_tick_seconds', 30)}s)", flush=True)
    return _TICKER


def _tick_loop():
    interval = max(5, int(config.get("agent_tick_seconds", 30)))
    while True:
        try:
            tick()
        except Exception as e:                     # a bad agent must not kill the thread
            print(f"[claw] agents: scheduler tick failed ({e}) — continuing", flush=True)
        time.sleep(interval)


def tick(now=None):
    """
    One scheduler pass. Exposed (and pure enough to call by hand) so a scheduled
    run can be TESTED without waiting on wall-clock luck. Returns the agent ids
    it fired.
    """
    now = now or time.time()
    grace = float(config.get("agent_missed_grace_seconds", 900))
    catchup = bool(config.get("agent_catchup", True))
    fired = []

    for a in list_agents():
        if not (a["schedule"] and a["enabled"]):
            continue
        nxt = a.get("next_run")
        if not nxt:                                # first sight of this agent
            _reschedule(a)
            continue
        if nxt > now:
            continue
        if a["id"] in _RUNNING:
            # still working on the last slot — skip this one rather than stack it
            print(f"[claw] agents: {a['name']} is still running; skipping its "
                  f"{_dt.datetime.fromtimestamp(nxt):%H:%M} slot", flush=True)
            _reschedule(a)
            continue

        late = now - nxt
        if late > grace and not catchup:
            print(f"[claw] agents: {a['name']} MISSED its "
                  f"{_dt.datetime.fromtimestamp(nxt):%Y-%m-%d %H:%M} slot "
                  f"({int(late)}s late, catch-up off)", flush=True)
            _record_missed(a, nxt)
            _reschedule(a)
            continue

        trigger = "catchup" if late > grace else "schedule"
        if trigger == "catchup":
            print(f"[claw] agents: {a['name']} is {int(late)}s late (Claw was off or "
                  f"asleep) — running it now and marking the run late", flush=True)
        try:
            run(a["name"], trigger=trigger, scheduled_for=nxt,
                late_by=late if trigger == "catchup" else None)
            fired.append(a["id"])
        except LookupError:
            pass                                   # raced with a manual run — fine
        except Exception as e:
            print(f"[claw] agents: could not start {a['name']}: {e}", flush=True)
        # reschedule from NOW, not from the missed slot: an agent that was down
        # for a week must not then fire seven times in a row
        _reschedule(a, _dt.datetime.fromtimestamp(now))
    return fired


# ---- authoring BY VOICE ("Claw, save an agent that …") ----------------------

_AUTHOR_SYSTEM = """You write Claw agents. A Claw agent is a SAVED, RE-RUNNABLE
background task: a prompt handed to a tool-capable agent (web search, file reads,
shell) that runs unattended and reports back in one short spoken summary.

Return ONLY a JSON object, no prose, no code fences:
{"name": "<3-4 words, title case>",
 "description": "<one sentence: what this agent does for the user>",
 "schedule": "<plain language, e.g. 'every day at 9am' — or null if they didn't ask
              for a recurring time>",
 "prompt": "<the instructions the agent runs, 2nd person, 400-900 characters. Be
            concrete about what to look up and what to report. It MUST end with a
            line starting 'SUMMARY:' holding a one-sentence spoken takeaway.>"}"""

_SAVE_AGENT_RE = re.compile(
    r"^\s*(?:claw[,\s]+)?(?:can you\s+|please\s+)?"
    r"(?:save|make|create|build|add|set up|setup|schedule)\s+(?:me\s+)?"
    r"(?:a|an|the)?\s*(?:new\s+)?(?:saved\s+)?agent\s*"
    r"(?:that|which|to|for|called|named|:)?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def parse_save_request(text):
    """
    "Claw, save an agent that briefs me on the market every morning at 9" ->
    the request text, or None when this isn't a save-an-agent utterance.

    Exposed so core/router.py can own the lane decision with a two-line hook
    (that file is not ours to edit — see the handover note).
    """
    m = _SAVE_AGENT_RE.match(str(text or "").strip())
    if not m:
        return None
    req = m.group(1).strip(" .?!")
    return req or None


def _title_from(request):
    words = [w for w in re.split(r"\W+", str(request)) if w][:4]
    return " ".join(w.capitalize() for w in words) or "New Agent"


def create_from_request(request, run_now=False):
    """
    Author + save an agent from a plain-language request. The local `claude` CLI
    (keyless — core/fast.py) drafts the name/description/schedule/prompt; we
    validate and write the file. Raises ValueError when the request is empty or
    the model's JSON is unusable — never writes a half-formed agent.
    """
    import json as _json
    from . import fast                              # local import: fast pulls in requests

    request = str(request or "").strip()
    if not request:
        raise ValueError("nothing to build an agent from")

    raw = fast.claude_cli(_AUTHOR_SYSTEM, f"Write a Claw agent for: {request}",
                          timeout=90)
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (raw or "").strip())
    start = text.find("{")
    if start < 0:
        raise ValueError("the model didn't return an agent")
    try:
        data, _ = _json.JSONDecoder().raw_decode(text[start:])
    except Exception as e:
        raise ValueError(f"the model's agent wasn't valid JSON: {e}")
    if not isinstance(data, dict) or not data.get("prompt"):
        raise ValueError("the model returned an agent with no prompt")

    name = str(data.get("name") or "").strip() or _title_from(request)
    existing = {a["id"] for a in list_agents()}     # voice can't resolve a collision
    base, n = name, 2
    while slug(name) in existing:
        name, n = f"{base} {n}", n + 1

    # the schedule the USER said wins over the one the model echoed back
    schedule = parse_schedule(request) or data.get("schedule")
    try:
        a = create(name=name, prompt=data["prompt"],
                   description=data.get("description", ""), schedule=schedule)
    except ValueError:
        a = create(name=name, prompt=data["prompt"],
                   description=data.get("description", ""), schedule=None)
    if run_now:
        try:
            run(a["name"], trigger="manual")
            a = get(a["id"]) or a
        except Exception:
            pass
    return a


def voice_lane(query):
    """
    The whole "save an agent by voice" lane, in router-result shape
    ({route, answer, speak, note_path}) — or None when `query` isn't a
    save-an-agent utterance, so the router falls through to its other lanes.

    Lives here (not in core/router.py) so the router needs a two-line hook.
    Never raises: a failure comes back as a spoken sentence.
    """
    request = parse_save_request(query)
    if not request:
        return None
    try:
        a = create_from_request(request)
    except Exception as e:
        msg = f"I couldn't save that agent: {e}"
        return {"route": "agent-save", "answer": msg, "speak": msg, "note_path": None}
    when = a["schedule_human"]
    msg = (f"Saved an agent called {a['name']}"
           + (f", running {when}." if when else ". It has no schedule — say "
              f"\"run {a['name']}\" or hit Run now on the Agents page.")
           + (f" {a['description']}" if a["description"] else ""))
    return {"route": "agent-save", "answer": msg, "speak": msg, "note_path": None,
            "agent": {k: v for k, v in a.items() if k not in ("prompt", "history")}}


# ---- HTTP API (mounted by core/server.py: app.include_router(agents.api)) ----

api = APIRouter(tags=["agents"], on_startup=[start_scheduler])


class AgentBody(BaseModel):
    """POST /agents — `prompt` is what the background agent is actually run with."""
    name: str
    prompt: str
    description: str = ""
    schedule: str | None = None        # cron ("0 9 * * *") or plain ("every day at 9am")
    enabled: bool = True


class AgentPatch(BaseModel):
    """PUT /agents/{name} — every field optional; omitted ones keep their value."""
    name: str | None = None
    prompt: str | None = None
    description: str | None = None
    schedule: str | None = None
    enabled: bool | None = None


class AgentRequest(BaseModel):
    """POST /agents/author — "an agent that briefs me on the market every morning"."""
    request: str
    run_now: bool = False


def _card(a):
    """An agent minus its prompt/history — what the list needs."""
    return {k: v for k, v in a.items() if k not in ("prompt", "history")}


@api.get("/agents")
def list_saved_agents():
    """Every saved agent (cards + schedule + last run). Prompts/history omitted."""
    items = list_agents()
    return {
        "agents": [_card(a) for a in items],
        "scheduler": {
            "running": bool(_TICKER and _TICKER.is_alive()),
            "enabled": bool(config.get("agents_enabled", True)),
            "tick_seconds": int(config.get("agent_tick_seconds", 30)),
            "catchup": bool(config.get("agent_catchup", True)),
        },
    }


@api.get("/agents/{name}")
def get_saved_agent(name: str):
    """One agent — prompt and full run history included."""
    a = get(name)
    if a is None:
        return JSONResponse({"error": f"unknown agent: {name}"}, status_code=404)
    return a


@api.post("/agents")
def create_saved_agent(body: AgentBody):
    """Save an agent — writes ~/.claw/agents/<slug>.md and arms its schedule."""
    try:
        a = create(name=body.name, prompt=body.prompt, description=body.description,
                   schedule=body.schedule, enabled=body.enabled)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    return _card(a)


@api.post("/agents/author")
def author_saved_agent(body: AgentRequest):
    """
    Write + save an agent from a plain-language request — the "save an agent
    that…" flow, used by the Create form's "let Claw write it" button and by the
    voice lane. Slow (a `claude` CLI turn), so the UI must show a spinner.
    """
    try:
        a = create_from_request(body.request, run_now=body.run_now)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    return a


@api.put("/agents/{name}")
def update_saved_agent(name: str, body: AgentPatch):
    """Edit an agent. The id never changes, so its history follows the rename."""
    fields = {k: v for k, v in body.model_dump(exclude_unset=True).items()}
    try:
        a = update(name, **fields)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    if a is None:
        return JSONResponse({"error": f"unknown agent: {name}"}, status_code=404)
    return a


@api.delete("/agents/{name}")
def delete_saved_agent(name: str):
    """Delete an agent's .md and its run history."""
    try:
        a = delete(name)
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=400)
    if a is None:
        return JSONResponse({"error": f"unknown agent: {name}"}, status_code=404)
    return {"ok": True, "deleted": _card(a)}


@api.post("/agents/{name}/run")
def run_saved_agent(name: str):
    """
    Run an agent now, in the background (core/jobs.py). Returns immediately with
    the job_id — poll GET /jobs/{id}, or read the history on GET /agents/{name}.
    409 when it's already running: we skip rather than stack runs.
    """
    try:
        job_id = run(name, trigger="manual")
    except ValueError as e:
        return JSONResponse({"error": str(e)}, status_code=404)
    except LookupError as e:
        return JSONResponse({"error": str(e)}, status_code=409)
    except Exception as e:
        return JSONResponse({"error": f"{type(e).__name__}: {e}"}, status_code=500)
    return {"ok": True, "job_id": job_id, "agent": name}


@api.post("/agents/{name}/enable")
def enable_saved_agent(name: str):
    """Switch an agent on — its schedule (if any) starts firing again."""
    a = enable(name)
    if a is None:
        return JSONResponse({"error": f"unknown agent: {name}"}, status_code=404)
    return _card(a)


@api.post("/agents/{name}/disable")
def disable_saved_agent(name: str):
    """Switch an agent off. The definition stays; nothing fires."""
    a = disable(name)
    if a is None:
        return JSONResponse({"error": f"unknown agent: {name}"}, status_code=404)
    return _card(a)


@api.get("/agents/{name}/history")
def agent_history(name: str):
    """What this agent has actually been doing: every recorded run, newest first."""
    a = get(name)
    if a is None:
        return JSONResponse({"error": f"unknown agent: {name}"}, status_code=404)
    return {"agent": a["name"], "history": a["history"]}
