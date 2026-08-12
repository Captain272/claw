"""
Session memory — so Claw isn't a stranger every launch.

The warm ClaudeSDKClient keeps context WITHIN one run, but on restart it's a blank slate:
the profile, recipes, tasks and saved facts persist, yet the actual back-and-forth of
"what we did last time" is gone. This keeps a short, rolling log of recent turns
(request -> one-line outcome) in the vault, and the brain injects the last few at startup
so it can pick up where you left off ("yesterday we set up the YC job search…").

Deliberately small: the last N turns, trimmed — enough for continuity, not a transcript
dump that bloats every prompt. Auditable Markdown in the vault, same as Tasks/Recipes.
"""
import pathlib
import re
import time

from . import config
from .log import get_logger

log = get_logger(__name__)

_HEADER = ("# Sessions\n\nA short trail of recent turns so Claw remembers what you were "
           "doing across launches. Newest at the bottom.\n")
_MAX_TURNS = 40          # keep on disk (auditable); inject fewer
_INJECT_TURNS = 10       # how many recent turns to hand the brain at startup
_MAX_LEN = 220           # trim any single request/outcome to keep the log tight


def _file():
    c = config.load()
    p = pathlib.Path(c["vault_path"]).expanduser() / c.get("notes_subdir", "claw") / "Sessions.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(_HEADER + "\n")
    return p


def _trim(s):
    s = re.sub(r"\s+", " ", (s or "").strip())
    return s[:_MAX_LEN - 1] + "…" if len(s) > _MAX_LEN else s


def log_turn(user, outcome, stamp=None):
    """Append one turn: what the user asked + a one-line result. `stamp` is an optional
    epoch seconds (the caller passes time.time()); kept as a param so this stays testable
    and deterministic. Best-effort — never raises into the voice loop."""
    user = _trim(user)
    if not user:
        return
    outcome = _trim(outcome)
    try:
        day = time.strftime("%Y-%m-%d %H:%M", time.localtime(stamp if stamp else time.time()))
        line = f"- [{day}] you: {user}" + (f" → {outcome}" if outcome else "")
        f = _file()
        lines = [ln for ln in f.read_text().splitlines() if ln.startswith("- [")]
        lines.append(line)
        lines = lines[-_MAX_TURNS:]
        f.write_text(_HEADER + "\n" + "\n".join(lines) + "\n")
    except Exception as e:
        log.warning("session_log: could not log turn: %s", e)


def recent(n=_INJECT_TURNS):
    """The last `n` turns as a text block for the brain to read at startup, or ''."""
    try:
        lines = [ln for ln in _file().read_text().splitlines() if ln.startswith("- [")]
    except Exception:
        return ""
    return "\n".join(lines[-n:])
