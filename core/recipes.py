"""
Recipes — Claw's procedural memory.

When the agentic brain works out how to DO something (usually a multi-step task), it
saves the procedure here so it never reinvents it. Next time a similar request comes,
it recalls the recipe and follows it instead of re-reasoning from scratch — faster and
consistent.

Auditable Markdown in the vault, same principle as Tasks. Recipes are stored at the
TOOL / intent level ("open LinkedIn, click Start a post, type the text, click Post") —
NOT pixel coordinates — so they survive layout changes and the model adapts them to
whatever's actually on screen when it replays them.

    ## post to LinkedIn
    When: the user wants to publish a post on LinkedIn
    1. open_app linkedin
    2. click "Start a post"
    3. type_text <the post>
    4. click "Post"
"""
import difflib
import pathlib
import re

from . import config
from .log import get_logger

log = get_logger(__name__)

_HEADER = ("# Recipes\n\nHow Claw does things it has figured out — learned automatically, "
           "so it never reinvents a task it has already solved.\n")


def _file():
    c = config.load()
    p = pathlib.Path(c["vault_path"]).expanduser() / c.get("notes_subdir", "claw") / "Recipes.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(_HEADER + "\n")
    return p


def _parse(text):
    """Every '## name / When: trigger / body' block in `text` → {name, trigger, steps}."""
    out = []
    for block in re.split(r"\n(?=## )", text):
        m = re.match(r"##\s+(.+)", block)
        if not m:
            continue
        name = m.group(1).strip()
        wm = re.search(r"^When:\s*(.+)$", block, re.MULTILINE)
        trigger = wm.group(1).strip() if wm else name
        steps = re.sub(r"^##.+\n(?:When:.*\n)?", "", block, count=1, flags=re.MULTILINE).strip()
        if name:
            out.append({"name": name, "trigger": trigger, "steps": steps})
    return out


def all_recipes():
    """Every saved recipe: {name, trigger, steps}."""
    return _parse(_file().read_text())


def _write(recipes):
    body = "\n\n".join(
        f"## {r['name']}\nWhen: {r['trigger']}\n\n{r['steps']}".rstrip() for r in recipes)
    _file().write_text(_HEADER + "\n" + body + "\n" if body else _HEADER + "\n")


def save(name, when_to_use, steps):
    """Add or update a recipe (keyed by name). Returns {name} or None."""
    name = (name or "").strip()
    steps = (steps or "").strip()
    if not name or not steps:
        return None
    kept = [r for r in all_recipes() if r["name"].lower() != name.lower()]
    kept.append({"name": name, "trigger": (when_to_use or name).strip(), "steps": steps})
    _write(kept)
    log.info("recipes: saved %r (%d total)", name, len(kept))
    return {"name": name}


def _rank(items, task, limit, threshold):
    task = (task or "").lower().strip()
    if not task:
        return []
    tset = set(task.split())
    scored = []
    for r in items:
        hay = (r["name"] + " " + r["trigger"]).lower()
        ratio = difflib.SequenceMatcher(None, task, hay).ratio()
        overlap = len(tset & set(hay.split())) / max(1, len(tset))
        scored.append((max(ratio, overlap), r))
    scored.sort(key=lambda x: x[0], reverse=True)
    return [r for s, r in scored[:limit] if s >= threshold]


def find(task, limit=2, threshold=0.34):
    """The saved recipe(s) most relevant to `task`, best first (fuzzy + word overlap)."""
    return _rank(all_recipes(), task, limit, threshold)


# ── Pitfalls: the other half of learning — what went WRONG and how to avoid it ──────
# Recipes remember successes; pitfalls remember mistakes, so Claw stops repeating them.
_PITFALL_HEADER = ("# Pitfalls\n\nMistakes Claw has made and how to avoid them — learned "
                   "automatically, so it doesn't repeat what went wrong.\n")


def _pfile():
    c = config.load()
    p = pathlib.Path(c["vault_path"]).expanduser() / c.get("notes_subdir", "claw") / "Pitfalls.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    if not p.exists():
        p.write_text(_PITFALL_HEADER + "\n")
    return p


def all_pitfalls():
    """Every recorded pitfall: {name, trigger(=when it applies), steps(=what to avoid/do)}."""
    return _parse(_pfile().read_text())


def save_pitfall(name, when_applies, avoid):
    """Record a mistake + how to avoid it (keyed by name). Returns {name} or None."""
    name = (name or "").strip()
    avoid = (avoid or "").strip()
    if not name or not avoid:
        return None
    kept = [p for p in all_pitfalls() if p["name"].lower() != name.lower()]
    kept.append({"name": name, "trigger": (when_applies or name).strip(), "steps": avoid})
    body = "\n\n".join(
        f"## {p['name']}\nWhen: {p['trigger']}\n\n{p['steps']}".rstrip() for p in kept)
    _pfile().write_text(_PITFALL_HEADER + "\n" + body + "\n" if body else _PITFALL_HEADER + "\n")
    log.info("recipes: saved pitfall %r (%d total)", name, len(kept))
    return {"name": name}


def find_pitfalls(task, limit=2, threshold=0.34):
    """The recorded pitfall(s) most relevant to `task`, best first."""
    return _rank(all_pitfalls(), task, limit, threshold)
