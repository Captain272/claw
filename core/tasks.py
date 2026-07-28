"""
Tasks & progress — the tracking backbone of Claw-as-an-assistant.

Everything the assistant does for you (a task you gave it, a job it should follow up,
a reachout to send, a portal to watch) is a TASK, and every task lives here as plain
Markdown in your vault — so you can open, read, and edit it in Obsidian, and so the
briefing ("what's on my plate?", "what's new today?") has one place to read from.

Auditable by design, same principle as the memory vault: a checklist you own, not a
hidden database. Later layers (daily briefing, social posts, job reachouts, portal
monitors) all WRITE tasks here and READ them back — this is the substrate.

Format (one task per line, human-editable):
    - [ ] (high) Ship the brain rewrite | due 2026-07-30  ^a1b2c3
    - [x] Fix the scroll lane  ^d4e5f6
"""
import datetime
import pathlib
import re

from . import config
from .log import get_logger

log = get_logger(__name__)

_PRIORITIES = ("high", "med", "low")
_LINE_RE = re.compile(
    r"^- \[(?P<done>[ xX])\]\s*"
    r"(?:\((?P<pri>high|med|low)\)\s*)?"
    r"(?P<text>.*?)"
    r"(?:\s*\|\s*due\s*(?P<due>\d{4}-\d{2}-\d{2}))?"
    r"(?:\s*\^(?P<id>[a-z0-9]{6}))?\s*$"
)


def _today():
    # Date.today() is unavailable in workflow scripts but this is normal runtime.
    return datetime.date.today().isoformat()


def _tasks_file():
    c = config.load()
    vault = pathlib.Path(c["vault_path"]).expanduser()
    p = vault / c.get("notes_subdir", "claw") / "Tasks.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text("# Tasks\n\nClaw tracks everything here. Check a box to complete it.\n\n")
    return p


def _new_id(text):
    import hashlib
    return hashlib.sha1((text + _today()).encode()).hexdigest()[:6]


def _parse(line):
    m = _LINE_RE.match(line.rstrip())
    if not m:
        return None
    return {
        "done": m.group("done").lower() == "x",
        "priority": m.group("pri"),
        "text": (m.group("text") or "").strip(),
        "due": m.group("due"),
        "id": m.group("id"),
        "raw": line.rstrip("\n"),
    }


def _format(t):
    box = "x" if t["done"] else " "
    pri = f"({t['priority']}) " if t.get("priority") else ""
    due = f" | due {t['due']}" if t.get("due") else ""
    return f"- [{box}] {pri}{t['text']}{due}  ^{t['id']}"


def all_tasks():
    """Every task, parsed, in file order."""
    out = []
    for line in _tasks_file().read_text().splitlines():
        t = _parse(line)
        if t and t["text"]:
            out.append(t)
    return out


def add(text, due=None, priority=None):
    """Append a task. Returns the task dict."""
    text = (text or "").strip()
    if not text:
        return None
    if priority not in _PRIORITIES:
        priority = None
    t = {"done": False, "priority": priority, "text": text, "due": due,
         "id": _new_id(text)}
    p = _tasks_file()
    body = p.read_text().rstrip("\n")
    p.write_text(body + "\n" + _format(t) + "\n")
    log.info("tasks: added %r (id=%s due=%s pri=%s)", text[:60], t["id"], due, priority)
    return t


def _rewrite(tasks):
    p = _tasks_file()
    # keep the header (everything before the first task line), replace task lines
    lines = p.read_text().splitlines()
    header, seen_task = [], False
    for ln in lines:
        if _parse(ln) and _parse(ln)["text"]:
            seen_task = True
            break
        header.append(ln)
    head = "\n".join(header).rstrip("\n") if header else "# Tasks"
    p.write_text(head + "\n\n" + "\n".join(_format(t) for t in tasks) + "\n")


def complete(match):
    """Mark the best-matching OPEN task done. Returns the task or None."""
    tasks = all_tasks()
    low = (match or "").lower().strip()
    open_ = [t for t in tasks if not t["done"]]
    hit = next((t for t in open_ if t["id"] == low), None) \
        or next((t for t in open_ if low and low in t["text"].lower()), None)
    if not hit and low:
        # fuzzy: most word overlap
        import difflib
        hit = max(open_, key=lambda t: difflib.SequenceMatcher(
            None, low, t["text"].lower()).ratio(), default=None)
        if hit and difflib.SequenceMatcher(None, low, hit["text"].lower()).ratio() < 0.4:
            hit = None
    if not hit:
        return None
    hit["done"] = True
    hit["done_date"] = _today()
    _rewrite(tasks)
    log.info("tasks: completed %r", hit["text"][:60])
    return hit


def open_tasks():
    return [t for t in all_tasks() if not t["done"]]


def agenda():
    """A briefing of what's on the plate: overdue, due today, then the rest by
    priority. Returns (text, count)."""
    today = _today()
    open_ = open_tasks()
    if not open_:
        return "Nothing on your plate — you're all clear.", 0
    rank = {"high": 0, "med": 1, "low": 2, None: 3}
    overdue = [t for t in open_ if t["due"] and t["due"] < today]
    due_today = [t for t in open_ if t["due"] == today]
    rest = [t for t in open_ if t not in overdue and t not in due_today]
    rest.sort(key=lambda t: rank[t.get("priority")])
    lines = []
    if overdue:
        lines.append("Overdue:")
        lines += [f"  • {t['text']}" + (f" (was due {t['due']})" if t['due'] else "") for t in overdue]
    if due_today:
        lines.append("Due today:")
        lines += [f"  • {t['text']}" for t in due_today]
    if rest:
        lines.append("Also open:")
        lines += [f"  • {t['text']}" for t in rest[:8]]
    return "\n".join(lines), len(open_)
