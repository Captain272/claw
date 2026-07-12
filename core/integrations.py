"""
Integrations — pitched in context, never dumped in a settings screen (Gap 4).

The product idea (HeyClicky parity): you say "did I get an email from Sam?" and
Claw answers, then offers ONE card — "Connect Gmail to Claw", Yes / Not now / No,
with three value chips showing what it would unlock. Not a timer, not a nag: the
card appears the FIRST time a mail-ish request is heard, and never again once you
say No (permanent) or Not now (snoozed N days + silent for the session).

HONESTY (the whole point of this module)
----------------------------------------
We do not fake connections. The only real way Claw's brain gains a new toolset is
OpenClaw's MCP config — `openclaw mcp set <name> '<json>'`, which writes
`mcp.servers.<name>` into ~/.openclaw/openclaw.json and is picked up by the agent
lane (core/jobs.py -> core/openclaw.py -> `openclaw agent`). So "Yes" does exactly
that, and only when it can honestly succeed:

  1. Already registered in OpenClaw?      -> status "connected" (read back from
                                             OpenClaw's own config, not our word)
  2. All prerequisites present?           -> register via `openclaw mcp set`, read
     (launcher on PATH, OAuth files/tokens)  it back, then "connected"
  3. Anything missing?                    -> status "needs_setup" + the exact list
                                             of what's missing and the command to
                                             run. NEVER "connected".

status "connected" is re-verified against ~/.openclaw/openclaw.json on every read,
so a server the user later removes downgrades itself instead of lying with a tick.

State lives in ~/.claw/integrations.json. Registry defaults live here and can be
overridden per-key from config (`integrations:`), because the right MCP server for
Gmail is a matter of taste and will change faster than this file does.

The FastAPI router is exported as `router`; core/server.py includes it.
"""
import json
import os
import pathlib
import re
import shutil
import subprocess
import threading
import time

from fastapi import APIRouter
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from . import config

STATE_PATH = pathlib.Path(os.path.expanduser("~/.claw/integrations.json"))


def openclaw_config_path():
    """
    OpenClaw's config file. OPENCLAW_CONFIG_PATH is what `openclaw --profile/--dev`
    sets, so honoring it keeps us reading the SAME file `openclaw mcp set` writes —
    otherwise a profile user would get a permanent, and false, "not connected".
    """
    env = os.environ.get("OPENCLAW_CONFIG_PATH")
    return pathlib.Path(os.path.expanduser(env)) if env \
        else pathlib.Path(os.path.expanduser("~/.openclaw/openclaw.json"))

DAY = 86400.0

# Statuses. "new" = never surfaced; "prompted" = card shown, no answer yet.
NEW, PROMPTED, SNOOZED, DECLINED, NEEDS_SETUP, CONNECTED = (
    "new", "prompted", "snoozed", "declined", "needs_setup", "connected",
)
# States that must never be pitched again (connected: pointless; declined: rude).
_NEVER_ASK = {CONNECTED, DECLINED}

_LOCK = threading.Lock()
# Session gate: once a card is shown in a session it doesn't come back in that
# session, whatever the user does (including ignoring it). In-process only —
# a restart is a new session, which is the intent.
_SESSION_SHOWN = {}   # session_id -> set(keys)


# ── Registry ────────────────────────────────────────────────────────────────
# Each integration: what it's called, the one-line pitch, three value chips, the
# utterance patterns that make it RELEVANT, and the MCP server that would make it
# real (with the prerequisites we can honestly check before claiming success).

_DEFAULTS = [
    {
        "key": "gmail",
        "name": "Gmail",
        "pitch": "Connect Gmail to Claw",
        "blurb": "I could read and draft your mail out loud. Nothing sends without your OK.",
        "chips": ["Draft a reply for approval", "Summarize a long thread", "Find urgent"],
        "triggers": [
            r"\b(e-?mails?|e-?mailed|inbox|gmail)\b",
            r"\b(unread|unanswered)\b.{0,20}\b(mail|messages?)\b",
            r"\b(reply|respond|draft)\b.{0,24}\b(to|for)\b.{0,24}\b(mail|message|thread)\b",
            r"\bcheck my (mail|inbox|messages)\b",
        ],
        "mcp": {
            "server": "gmail",
            "spec": {"command": "npx", "args": ["-y", "@gongrzhe/server-gmail-autoauth-mcp"]},
            "requires": [
                {"kind": "command", "value": "npx",
                 "hint": "Install Node.js — npx ships with it."},
                {"kind": "file", "value": "~/.gmail-mcp/credentials.json",
                 "hint": "Google OAuth for Gmail isn't done yet. Put your OAuth client "
                         "JSON at ~/.gmail-mcp/gcp-oauth.keys.json, then run the auth "
                         "command below — it opens a browser once and writes the token."},
            ],
            "setup_cmd": "npx @gongrzhe/server-gmail-autoauth-mcp auth",
        },
    },
    {
        "key": "google_calendar",
        "name": "Google Calendar",
        "pitch": "Connect Google Calendar to Claw",
        "blurb": "I could see your day and move things around when you ask.",
        "chips": ["What's next today?", "Find a free hour", "Move my 3pm"],
        "triggers": [
            r"\b(calendar|schedule|agenda)\b",
            r"\b(meetings?|appointments?)\b",
            r"\bwhat('s| is) (on )?(my )?(day|today|tomorrow) look like\b",
            r"\b(free|busy|available)\b.{0,16}\b(slot|time|hour|tomorrow|today|week)\b",
            r"\b(book|schedule|reschedule|move)\b.{0,20}\b(meeting|call|invite)\b",
        ],
        "mcp": {
            "server": "google-calendar",
            "spec": {"command": "npx", "args": ["-y", "@cocal/google-calendar-mcp"]},
            "requires": [
                {"kind": "command", "value": "npx",
                 "hint": "Install Node.js — npx ships with it."},
                {"kind": "env", "value": "GOOGLE_OAUTH_CREDENTIALS",
                 "hint": "Point GOOGLE_OAUTH_CREDENTIALS at your Google OAuth client "
                         "JSON (Calendar API enabled), then reopen Claw."},
            ],
            "setup_cmd": "npx @cocal/google-calendar-mcp auth",
        },
    },
    {
        "key": "notion",
        "name": "Notion",
        "pitch": "Connect Notion to Claw",
        "blurb": "I could pull up your docs and write notes straight into them.",
        "chips": ["Find that doc", "Add to my notes", "Summarize this page"],
        "triggers": [
            r"\bnotion\b",
            r"\b(my )?(docs?|documents?|wiki|workspace)\b",
            r"\b(page|database)\b.{0,16}\bnotion\b",
        ],
        "mcp": {
            "server": "notion",
            "spec": {
                "command": "npx",
                "args": ["-y", "@notionhq/notion-mcp-server"],
                "env": {"NOTION_TOKEN": "${NOTION_TOKEN}"},
            },
            "requires": [
                {"kind": "command", "value": "npx",
                 "hint": "Install Node.js — npx ships with it."},
                {"kind": "env", "value": "NOTION_TOKEN",
                 "hint": "Create an internal integration at notion.so/my-integrations, "
                         "share the pages you want with it, and export its secret as "
                         "NOTION_TOKEN."},
            ],
            "setup_cmd": None,
        },
    },
    {
        "key": "linear",
        "name": "Linear",
        "pitch": "Connect Linear to Claw",
        "blurb": "I could file issues and tell you what's assigned to you.",
        "chips": ["File a bug from this", "What's assigned to me?", "Move to In Progress"],
        "triggers": [
            r"\blinear\b",
            r"\b(issues?|tickets?|bugs?)\b.{0,20}\b(assigned|backlog|sprint|board)\b",
            r"\b(file|open|create)\b.{0,12}\b(an? )?(issue|ticket|bug)\b",
            r"\b(my )?(backlog|sprint|standup)\b",
        ],
        "mcp": {
            "server": "linear",
            "spec": {"command": "npx",
                     "args": ["-y", "mcp-remote", "https://mcp.linear.app/sse"]},
            "requires": [
                {"kind": "command", "value": "npx",
                 "hint": "Install Node.js — npx ships with it."},
            ],
            # Linear's remote MCP does OAuth in the browser on first use; there is
            # nothing on disk to check beforehand, so we say so rather than imply
            # the first tool call will silently work.
            "setup_cmd": "npx -y mcp-remote https://mcp.linear.app/sse",
            "note": "Linear signs in through the browser the first time the brain "
                    "calls it. Registering here is real; the sign-in still happens once.",
        },
    },
]


def _merge(base, override):
    """Shallow-merge one level deep (enough for {mcp: {...}} overrides)."""
    out = dict(base)
    for k, v in (override or {}).items():
        out[k] = {**out[k], **v} if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def registry():
    """The integration registry: code defaults + per-key `integrations:` config."""
    overrides = config.get("integrations") or {}
    out = []
    for entry in _DEFAULTS:
        e = _merge(entry, overrides.get(entry["key"]))
        if e.get("enabled", True):
            out.append(e)
    # config may add entirely new integrations we don't ship
    for key, extra in overrides.items():
        if any(e["key"] == key for e in out) or not isinstance(extra, dict):
            continue
        if extra.get("enabled", True) and extra.get("name"):
            out.append({"key": key, "chips": [], "triggers": [], **extra})
    return out


def _entry(key):
    return next((e for e in registry() if e["key"] == key), None)


# ── State (persisted to ~/.claw/integrations.json) ──────────────────────────

def _blank(key):
    return {"key": key, "status": NEW, "prompt_count": 0, "last_prompted": None,
            "snooze_until": None, "declined_at": None, "connected_at": None,
            "last_utterance": None, "mcp_server": None}


def _load():
    try:
        data = json.loads(STATE_PATH.read_text())
        return data if isinstance(data, dict) else {}
    except Exception:      # missing / corrupt -> start clean, never crash a turn
        return {}


def _save(state):
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, indent=2))
    tmp.replace(STATE_PATH)     # atomic — a half-written file must never nag


def _get_state(key):
    with _LOCK:
        return _load().get(key) or _blank(key)


def _update(key, **fields):
    with _LOCK:
        state = _load()
        rec = state.get(key) or _blank(key)
        rec.update(fields)
        state[key] = rec
        _save(state)
        return rec


# ── OpenClaw MCP — the one real connection mechanism ────────────────────────

def _openclaw_servers():
    """Names of MCP servers configured in OpenClaw (source of truth: its config)."""
    try:
        data = json.loads(openclaw_config_path().read_text())
        return set(((data.get("mcp") or {}).get("servers") or {}).keys())
    except Exception:
        return set()


def _mcp_set(name, spec):
    """`openclaw mcp set` — really registers the toolset with the brain."""
    if not shutil.which("openclaw"):
        raise RuntimeError("the `openclaw` CLI isn't installed, so there's no brain "
                           "to attach the toolset to")
    proc = subprocess.run(
        ["openclaw", "mcp", "set", name, json.dumps(spec)],
        capture_output=True, text=True, timeout=30, env=os.environ.copy(),
    )
    if proc.returncode != 0:
        raise RuntimeError((proc.stderr or proc.stdout or "openclaw mcp set failed").strip()[:300])


def check_requirements(entry):
    """
    Every prerequisite of an integration's MCP server, each with a truthful ok flag.
    This is what stops us claiming a connection we can't stand behind.
    """
    mcp = entry.get("mcp") or {}
    checks = []
    for req in mcp.get("requires") or []:
        kind, value = req.get("kind"), req.get("value", "")
        if kind == "command":
            ok = bool(shutil.which(value))
        elif kind == "file":
            ok = pathlib.Path(os.path.expanduser(value)).exists()
        elif kind == "env":
            ok = bool(os.environ.get(value))
        else:
            ok = False
        checks.append({"kind": kind, "value": value, "ok": ok, "hint": req.get("hint", "")})
    return checks


# ── Public API ──────────────────────────────────────────────────────────────

def _effective(entry, rec, now=None):
    """
    The status we can HONESTLY report right now.

    Re-derived from OpenClaw's config on every read: a "connected" tick whose MCP
    server has since been removed downgrades to needs_setup instead of lying, and
    an integration the user wired up by hand in OpenClaw shows as connected here
    without us having done anything.
    """
    now = now or time.time()
    status = rec.get("status", NEW)
    server = ((entry.get("mcp") or {}).get("server"))
    registered = bool(server) and server in _openclaw_servers()

    if registered:
        return CONNECTED
    if status == CONNECTED:          # was ticked, isn't registered any more
        return NEEDS_SETUP
    if status == DECLINED:
        return DECLINED
    if status == SNOOZED and (rec.get("snooze_until") or 0) > now:
        return SNOOZED
    if status == SNOOZED:            # snooze expired -> askable again
        return PROMPTED
    return status


def _public(entry, rec=None, now=None):
    rec = rec or _get_state(entry["key"])
    status = _effective(entry, rec, now)
    checks = check_requirements(entry)
    mcp = entry.get("mcp") or {}
    return {
        "key": entry["key"],
        "name": entry["name"],
        "pitch": entry.get("pitch") or f"Connect {entry['name']} to Claw",
        "blurb": entry.get("blurb", ""),
        "chips": list(entry.get("chips") or [])[:3],
        "status": status,
        "connected": status == CONNECTED,
        "snooze_until": rec.get("snooze_until"),
        "prompt_count": rec.get("prompt_count", 0),
        "mcp_server": mcp.get("server"),
        "requirements": checks,
        "missing": [c for c in checks if not c["ok"]],
        "setup_cmd": mcp.get("setup_cmd"),
        "note": mcp.get("note"),
    }


def list_all():
    """Every integration with its honest current status."""
    now = time.time()
    return [_public(e, now=now) for e in registry()]


def get(key):
    e = _entry(key)
    return _public(e) if e else None


def _score(entry, text):
    """How many of this integration's trigger patterns the utterance hits."""
    return sum(1 for p in entry.get("triggers") or []
               if re.search(p, text, re.IGNORECASE))


def relevant_for(text, session_id=None, mark=True):
    """
    The ONE integration worth pitching for this utterance — or None.

    None when: integrations are off, nothing matched, it's connected, the user said
    No, it's snoozed, it was already offered this session, or it was offered inside
    the cooldown window and never answered. That list is the whole feature: a pitch
    that reappears is a nag.
    """
    if not text or not config.get("integrations_enabled", True):
        return None
    now = time.time()
    cooldown = float(config.get("integration_ask_cooldown_days", 7)) * DAY
    shown = _SESSION_SHOWN.setdefault(session_id or "-", set())

    best, best_score = None, 0
    for entry in registry():
        if entry["key"] in shown:
            continue
        score = _score(entry, text)
        if not score:
            continue
        rec = _get_state(entry["key"])
        status = _effective(entry, rec, now)
        if status in _NEVER_ASK or status == SNOOZED:
            continue
        # already offered (ignored, or Yes'd into "here's what's still missing")
        # -> respect the cooldown before bringing it up again
        last = rec.get("last_prompted") or 0
        if status in (PROMPTED, NEEDS_SETUP) and last and (now - last) < cooldown:
            continue
        if score > best_score:
            best, best_score = entry, score

    if best is None:
        return None
    if mark:
        shown.add(best["key"])
        rec = _update(best["key"], status=PROMPTED, last_prompted=now,
                      last_utterance=text[:200],
                      prompt_count=_get_state(best["key"]).get("prompt_count", 0) + 1)
        return _public(best, rec, now)
    return _public(best, now=now)


def connect(key):
    """
    "Yes" — really attach the toolset to the OpenClaw brain, or say what's missing.

    Returns the integration dict plus {ok, message, next_steps}. `ok` is False and
    status stays needs_setup unless the MCP server is genuinely registered.
    """
    entry = _entry(key)
    if not entry:
        return {"ok": False, "error": f"unknown integration: {key}"}

    mcp = entry.get("mcp") or {}
    server, spec = mcp.get("server"), mcp.get("spec")
    if not server or not spec:
        rec = _update(key, status=NEEDS_SETUP)
        return {**_public(entry, rec), "ok": False,
                "message": f"{entry['name']} has no connection method configured yet, "
                           f"so I can't wire it up. I won't pretend otherwise.",
                "next_steps": []}

    # already registered (by us, earlier, or by the user in OpenClaw directly)
    if server in _openclaw_servers():
        rec = _update(key, status=CONNECTED, connected_at=time.time(), mcp_server=server)
        return {**_public(entry, rec), "ok": True,
                "message": f"{entry['name']} is already wired into the OpenClaw brain "
                           f"as MCP server “{server}”.",
                "next_steps": []}

    missing = [c for c in check_requirements(entry) if not c["ok"]]
    if missing:
        rec = _update(key, status=NEEDS_SETUP)
        steps = [c["hint"] for c in missing if c.get("hint")]
        if mcp.get("setup_cmd"):
            steps.append(f"Then run: {mcp['setup_cmd']}")
        return {**_public(entry, rec), "ok": False,
                "message": f"I can't connect {entry['name']} yet — that would be a lie. "
                           f"Here's exactly what's still missing.",
                "next_steps": steps}

    try:
        _mcp_set(server, spec)
    except Exception as e:
        rec = _update(key, status=NEEDS_SETUP)
        return {**_public(entry, rec), "ok": False,
                "message": f"Couldn't register {entry['name']} with the brain: {e}",
                "next_steps": []}

    # read back from OpenClaw's own config — our word for it isn't good enough
    if server not in _openclaw_servers():
        rec = _update(key, status=NEEDS_SETUP)
        return {**_public(entry, rec), "ok": False,
                "message": f"OpenClaw accepted the {entry['name']} toolset but didn't "
                           f"save it, so I'm not calling this connected.",
                "next_steps": []}

    rec = _update(key, status=CONNECTED, connected_at=time.time(), mcp_server=server)
    steps = [mcp["note"]] if mcp.get("note") else []
    return {**_public(entry, rec), "ok": True,
            "message": f"{entry['name']} is wired into the OpenClaw brain as MCP server "
                       f"“{server}” — agent jobs can use it now.",
            "next_steps": steps}


def snooze(key, days=None):
    """"Not now" — silent for the rest of the session and for N days."""
    entry = _entry(key)
    if not entry:
        return None
    days = float(days if days is not None else config.get("integration_snooze_days", 14))
    rec = _update(key, status=SNOOZED, snooze_until=time.time() + days * DAY)
    for shown in _SESSION_SHOWN.values():
        shown.add(key)
    return _public(entry, rec)


def decline(key):
    """"No" — never pitch this again. Reversible only from Settings/reset."""
    entry = _entry(key)
    if not entry:
        return None
    rec = _update(key, status=DECLINED, declined_at=time.time())
    for shown in _SESSION_SHOWN.values():
        shown.add(key)
    return _public(entry, rec)


def reset(key):
    """Forget everything we know about this integration (the undo for "No")."""
    entry = _entry(key)
    if not entry:
        return None
    with _LOCK:
        state = _load()
        state.pop(key, None)
        _save(state)
    for shown in _SESSION_SHOWN.values():
        shown.discard(key)
    return _public(entry, _blank(key))


# ── HTTP (mounted by core/server.py: app.include_router(integrations.router)) ──

router = APIRouter(prefix="/integrations", tags=["integrations"])


class RelevantBody(BaseModel):
    text: str
    session_id: str | None = None
    mark: bool = True          # False = dry probe (doesn't burn the one-shot)


class SnoozeBody(BaseModel):
    days: float | None = None


@router.get("")
def http_list():
    """Every integration + its honest status (Settings, and the UI's first paint)."""
    return {"integrations": list_all()}


@router.post("/relevant")
def http_relevant(body: RelevantBody):
    """The one integration worth pitching for this utterance, or null."""
    return {"integration": relevant_for(body.text, body.session_id, mark=body.mark)}


@router.post("/{key}/connect")
def http_connect(key: str):
    """Yes — really register the toolset with OpenClaw, or report what's missing."""
    result = connect(key)
    if result.get("error"):
        return JSONResponse(result, status_code=404)
    return result


@router.post("/{key}/snooze")
def http_snooze(key: str, body: SnoozeBody | None = None):
    """Not now."""
    result = snooze(key, body.days if body else None)
    if result is None:
        return JSONResponse({"error": f"unknown integration: {key}"}, status_code=404)
    return result


@router.post("/{key}/decline")
def http_decline(key: str):
    """No — permanent."""
    result = decline(key)
    if result is None:
        return JSONResponse({"error": f"unknown integration: {key}"}, status_code=404)
    return result


@router.post("/{key}/reset")
def http_reset(key: str):
    """Undo a No/Not now (Settings escape hatch)."""
    result = reset(key)
    if result is None:
        return JSONResponse({"error": f"unknown integration: {key}"}, status_code=404)
    return result
