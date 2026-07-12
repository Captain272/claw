"""
The Skills Library — `.md` skill packs Claw can switch on and off.

A skill is one markdown file in ~/.claw/skills/ with YAML front-matter and a
body. The body IS the instruction text: when a skill is ACTIVE its body is
concatenated into the system prompt (core/context.py), so activating one really
does change how Claw answers — that is the whole point of the gallery.

    ---
    name: Trading Research
    author: Claw
    category: Trading            # Design | Coding | Writing | Video | Trading | General
    triggers: [backtest, sharpe]  # phrases that auto-arm the skill for one query
    description: One line shown on the gallery card.
    bullets:                      # the "inside this skill" points in the detail pane
      - Forces walk-forward validation
      - Names the leak before the number
    always_on: false              # true -> can't be switched off (the Claw persona)
    ---
    <markdown body — the actual instructions>

Design notes
------------
* **State lives outside the files.** Active/inactive is a JSON set in
  ~/.claw/skills.state.json, so hand-written/imported skill files are never
  rewritten by a toggle.
* **Budgeted.** prompt_block() hard-caps the concatenated bodies at
  `skills_max_chars` (config, default 4000) and each single body at
  `skill_max_chars` (default 1600). A skill library must never eat the context
  window the vault notes and the user profile need — a truncated skill is
  marked with a "[trimmed]" line so the model knows it isn't the whole thing.
* **Fail soft.** A malformed file is skipped with a log line; the library (and
  the core) keep working. Nothing in here may raise into a voice turn.
* **always_on.** The Claw persona ships as a skill with always_on: true. That
  is what moves the persona OUT of OpenClaw's workspace (~/.openclaw/workspace/
  IDENTITY.md, which calls Claw a lobster) and into something Claw owns.
"""
import json
import os
import pathlib
import re
import shutil

try:
    import yaml
except ImportError:  # pragma: no cover — pyyaml is a hard dep of core.config too
    yaml = None

from . import config

CATEGORIES = ["Design", "Coding", "Writing", "Video", "Trading", "General"]

# bundled first-party skills, copied into the user dir on first run (same
# pattern as core/default_config.yaml -> ~/.claw/config.yaml in core/config.py)
SEED_DIR = pathlib.Path(__file__).resolve().parent / "skills_seed"

_FRONT_MATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*\n?(.*)\Z", re.DOTALL)


# ---- paths -----------------------------------------------------------------

def skills_dir():
    """~/.claw/skills (override with config `skills_dir`). Created on demand."""
    p = pathlib.Path(
        os.path.expanduser(str(config.get("skills_dir") or "~/.claw/skills"))
    )
    try:
        p.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        print(f"[claw] skills: cannot create {p}: {e}", flush=True)
    return p


def _state_path():
    return skills_dir().parent / "skills.state.json"


def _load_state():
    """{"active": [name, ...]} — never raises."""
    try:
        data = json.loads(_state_path().read_text())
        active = data.get("active")
        return set(active) if isinstance(active, list) else set()
    except FileNotFoundError:
        return set()
    except Exception as e:
        print(f"[claw] skills: unreadable state file ({e}) — starting empty", flush=True)
        return set()


def _save_state(active):
    try:
        _state_path().write_text(json.dumps({"active": sorted(active)}, indent=2))
        return True
    except OSError as e:
        print(f"[claw] skills: cannot persist state: {e}", flush=True)
        return False


# ---- loading ---------------------------------------------------------------

def slug(name):
    """'Trading Research' -> 'trading-research'. The stable id used everywhere."""
    s = re.sub(r"[^a-z0-9]+", "-", str(name).strip().lower()).strip("-")
    return s or "skill"


def _flat(x):
    """
    One list item -> a string. An unquoted "Foo: bar" line in YAML parses as a
    MAPPING, not a string ({'Foo': 'bar'}), and a hand-written skill will do that
    sooner or later — render it back to "Foo: bar" instead of leaking a Python
    repr into the gallery.
    """
    if isinstance(x, dict):
        return "; ".join(f"{k}: {v}" for k, v in x.items())
    return str(x).strip()


def _as_list(v):
    if isinstance(v, list):
        return [s for s in (_flat(x) for x in v) if s]
    if isinstance(v, str) and v.strip():
        return [p.strip() for p in v.split(",") if p.strip()]
    return []


def _parse(path):
    """One skill file -> dict, or None when it's malformed (logged, never raised)."""
    try:
        raw = path.read_text(errors="ignore")
    except OSError as e:
        print(f"[claw] skills: cannot read {path.name}: {e}", flush=True)
        return None

    m = _FRONT_MATTER.match(raw)
    if not m:
        print(f"[claw] skills: skipping {path.name} — no YAML front-matter", flush=True)
        return None
    try:
        meta = yaml.safe_load(m.group(1)) or {}
    except Exception as e:
        print(f"[claw] skills: skipping {path.name} — bad front-matter: {e}", flush=True)
        return None
    if not isinstance(meta, dict):
        print(f"[claw] skills: skipping {path.name} — front-matter is not a mapping",
              flush=True)
        return None

    body = (m.group(2) or "").strip()
    name = str(meta.get("name") or path.stem).strip()
    if not body:
        print(f"[claw] skills: skipping {path.name} — empty body (nothing to inject)",
              flush=True)
        return None

    category = str(meta.get("category") or "General").strip().title()
    if category not in CATEGORIES:
        category = "General"

    return {
        "id": slug(name),
        "name": name,
        "author": str(meta.get("author") or "Unknown").strip(),
        "category": category,
        "triggers": _as_list(meta.get("triggers")),
        "description": str(meta.get("description") or "").strip(),
        "bullets": _as_list(meta.get("bullets")),
        "always_on": bool(meta.get("always_on")),
        "body": body,
        "chars": len(body),
        "path": str(path),
    }


def list_skills():
    """
    Every skill in the library, with its `active` flag resolved.
    always_on skills are listed first (the persona), then alphabetically.
    Never raises — a broken file is skipped, not fatal.
    """
    seed_defaults()
    active = _load_state()
    out = []
    for p in sorted(skills_dir().glob("*.md")):
        s = _parse(p)
        if not s:
            continue
        s["active"] = bool(s["always_on"] or s["id"] in active)
        out.append(s)
    out.sort(key=lambda s: (not s["always_on"], s["name"].lower()))
    return out


def get(name):
    """One skill by name or id. None when unknown."""
    want = slug(name)
    return next((s for s in list_skills() if s["id"] == want), None)


def active_skills():
    """The skills whose bodies ride into the system prompt right now."""
    return [s for s in list_skills() if s["active"]]


# ---- activation ------------------------------------------------------------

def activate(name):
    """Switch a skill on. Returns the skill dict, or None when unknown."""
    s = get(name)
    if not s:
        return None
    active = _load_state()
    active.add(s["id"])
    _save_state(active)
    s["active"] = True
    return s


def deactivate(name):
    """Switch a skill off. always_on skills (the persona) stay on."""
    s = get(name)
    if not s:
        return None
    if s["always_on"]:
        return s                      # pinned — the persona can't be switched off
    active = _load_state()
    active.discard(s["id"])
    _save_state(active)
    s["active"] = False
    return s


# ---- prompt injection ------------------------------------------------------

def triggered(query):
    """
    Inactive skills whose `triggers` appear in the query — armed for this one
    turn only. Lets a skill author say "use me when they mention a backtest"
    without the user hunting through the gallery. Off via `skills_auto_trigger`.
    """
    if not query or not config.get("skills_auto_trigger", True):
        return []
    low = str(query).lower()
    return [s for s in list_skills()
            if not s["active"] and any(t.lower() in low for t in s["triggers"])]


def prompt_block(query=None):
    """
    The concatenated bodies of the ACTIVE skills (plus any trigger-armed ones),
    as a system-prompt section. "" when nothing is active.

    BUDGET — this rides on every reply, so it is capped hard:
      * each body      -> `skill_max_chars`  (default 3000)
      * the whole block-> `skills_max_chars` (default 6000)
    Skills are emitted in list order (always_on/persona first), and a skill that
    doesn't fit the remaining budget is dropped rather than cut mid-sentence —
    except for the per-skill trim, which appends an explicit "[trimmed]" marker
    so the model never mistakes a fragment for the full instruction.

    ALWAYS-ON SKILLS ARE NEVER TRIMMED. The persona is an always-on skill, and a
    half-delivered identity is worse than a long one: the rules that get cut are
    the ones at the bottom (don't fabricate, don't claim you can't see the screen)
    — exactly the ones that hurt when they're missing. They still count against
    the total, so a huge persona squeezes out other skills rather than being cut.
    """
    try:
        skills = active_skills() + triggered(query)
    except Exception as e:                    # a skills bug must not kill a reply
        print(f"[claw] skills: prompt_block failed ({e}) — continuing without", flush=True)
        return ""
    if not skills:
        return ""

    total_cap = int(config.get("skills_max_chars", 6000))
    one_cap = int(config.get("skill_max_chars", 3000))
    parts, used = [], 0
    for s in skills:
        body = s["body"]
        if len(body) > one_cap and not s["always_on"]:
            body = body[:one_cap].rstrip() + "\n[trimmed — this skill's full text is longer]"
        chunk = f"## Skill: {s['name']}\n{body}"
        if used + len(chunk) > total_cap and not s["always_on"]:
            continue                          # doesn't fit — skip it, don't half-inject
        parts.append(chunk)
        used += len(chunk)
    if not parts:
        return ""
    return (
        "ACTIVE SKILLS — the user has switched these on. Follow them for this "
        "answer; they outrank your default style but not the user's explicit "
        "instructions.\n\n" + "\n\n".join(parts)
    )


# ---- authoring -------------------------------------------------------------

def _write(path, meta, body):
    """Serialize front-matter + body to `path`. The only writer — one format."""
    front = yaml.safe_dump(meta, sort_keys=False, allow_unicode=True).strip()
    path.write_text(f"---\n{front}\n---\n\n{body.strip()}\n")


def create_skill(name, body, category="General", description="", author="You",
                 triggers=None, bullets=None, activate_now=False):
    """
    Write a new skill file into ~/.claw/skills/. Returns the skill dict.
    Raises ValueError on bad input or a name collision — callers turn that into
    a 4xx; nothing here can corrupt an existing skill.
    """
    name = str(name or "").strip()
    body = str(body or "").strip()
    if not name:
        raise ValueError("name is required")
    if not body:
        raise ValueError("body is required — the body IS the instruction")
    category = str(category or "General").strip().title()
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {CATEGORIES}")

    path = skills_dir() / f"{slug(name)}.md"
    if path.exists():
        raise ValueError(f"a skill named {name!r} already exists")

    _write(path, {
        "name": name,
        "author": str(author or "You").strip(),
        "category": category,
        "triggers": _as_list(triggers),
        "description": str(description or "").strip(),
        "bullets": _as_list(bullets),
    }, body)

    s = _parse(path)
    if not s:                                  # we just wrote it; be paranoid anyway
        raise ValueError("skill was written but could not be parsed back")
    if activate_now:
        activate(s["id"])
        s["active"] = True
    else:
        s["active"] = False
    return s


def update_skill(name, **fields):
    """
    Edit an existing skill in place. Accepts any of: name, category, description,
    author, triggers, bullets, body. Unspecified fields keep their current value.

    The FILE NAME (and therefore the skill id, and therefore the active-state key)
    never changes — renaming a skill must not silently deactivate it. Returns the
    updated skill dict; None when unknown; ValueError on bad input.
    """
    s = get(name)
    if s is None:
        return None
    path = pathlib.Path(s["path"])

    body = str(fields.get("body", s["body"]) or "").strip()
    if not body:
        raise ValueError("body is required — the body IS the instruction")
    new_name = str(fields.get("name", s["name"]) or "").strip()
    if not new_name:
        raise ValueError("name is required")
    category = str(fields.get("category", s["category"]) or "General").strip().title()
    if category not in CATEGORIES:
        raise ValueError(f"category must be one of {CATEGORIES}")

    meta = {
        "name": new_name,
        "author": str(fields.get("author", s["author"]) or "You").strip(),
        "category": category,
        "triggers": _as_list(fields.get("triggers", s["triggers"])),
        "description": str(fields.get("description", s["description"]) or "").strip(),
        "bullets": _as_list(fields.get("bullets", s["bullets"])),
    }
    if s["always_on"]:
        meta["always_on"] = True               # the persona stays pinned through an edit

    _write(path, meta, body)
    out = _parse(path)
    if not out:
        raise ValueError("skill was written but could not be parsed back")
    out["active"] = bool(out["always_on"] or out["id"] in _load_state())
    return out


def delete_skill(name):
    """
    Delete a skill's .md and drop it from the active set.
    Returns the deleted card, None when unknown. always_on skills (the persona)
    refuse — deleting Claw's identity from the gallery would be a foot-gun, and
    the file would just be re-seeded on the next boot anyway.
    """
    s = get(name)
    if s is None:
        return None
    if s["always_on"]:
        raise ValueError(f"{s['name']} is always on and can't be deleted")
    try:
        pathlib.Path(s["path"]).unlink()
    except OSError as e:
        raise ValueError(f"could not delete {s['name']}: {e}")
    active = _load_state()
    if s["id"] in active:
        active.discard(s["id"])
        _save_state(active)
    s["active"] = False
    return s


# ---- authoring BY VOICE ("Claw, make a skill that …") -----------------------

_AUTHOR_SYSTEM = """You write Claw skills. A skill is a system-prompt fragment that
changes how an AI voice assistant answers — it is INSTRUCTIONS FOR THE ASSISTANT,
never a reply to the user and never a description of a skill.

Return ONLY a JSON object, no prose, no code fences:
{"name": "<3-4 words, title case>",
 "category": "<one of: Design, Coding, Writing, Video, Trading, General>",
 "description": "<one sentence, what it makes Claw do>",
 "triggers": ["<phrase that should arm this skill>", ...],
 "bullets": ["<3-4 'inside this skill' points>", ...],
 "body": "<the instructions, markdown, 2nd person ('When the user asks X, do Y'),
           600-1200 characters, concrete and opinionated, no emojis>"}"""


def create_from_request(request, author="You", activate_now=True):
    """
    Author a skill from a plain-language request — "make a skill that always
    checks my backtests for lookahead bias". The local `claude` CLI writes the
    front-matter and the body; we validate and write the file.

    This is what "save a skill by voice" runs. Returns the skill dict.
    Raises ValueError when the request is empty or the model's JSON is unusable —
    the caller speaks that; it never writes a half-formed file.
    """
    import json as _json
    from . import fast                          # local import: fast pulls in requests

    request = str(request or "").strip()
    if not request:
        raise ValueError("nothing to build a skill from")

    raw = fast.claude_cli(_AUTHOR_SYSTEM, f"Write a Claw skill for: {request}",
                          timeout=90)
    text = re.sub(r"^```[a-zA-Z]*\s*|\s*```$", "", (raw or "").strip())
    start = text.find("{")
    if start < 0:
        raise ValueError("the model didn't return a skill")
    try:
        data, _ = _json.JSONDecoder().raw_decode(text[start:])
    except Exception as e:
        raise ValueError(f"the model's skill wasn't valid JSON: {e}")
    if not isinstance(data, dict) or not data.get("body"):
        raise ValueError("the model returned a skill with no body")

    name = str(data.get("name") or "").strip() or _title_from(request)
    # voice can't resolve a collision, so make the name unique instead of failing
    existing = {s["id"] for s in list_skills()}
    base, n = name, 2
    while slug(name) in existing:
        name, n = f"{base} {n}", n + 1

    return create_skill(
        name=name, body=data["body"], category=data.get("category", "General"),
        description=data.get("description", ""), author=author,
        triggers=data.get("triggers"), bullets=data.get("bullets"),
        activate_now=activate_now,
    )


_MAKE_SKILL_RE = re.compile(
    r"^\s*(?:claw[,\s]+)?(?:can you\s+|please\s+)?"
    r"(?:make|create|write|build|add|save)\s+(?:me\s+)?"
    r"(?:a|an|the)?\s*(?:new\s+)?skill\s*"
    r"(?:that|which|to|for|called|named|:)?\s*(.+)$",
    re.IGNORECASE | re.DOTALL,
)


def parse_make_request(text):
    """
    "Claw, make a skill that reviews my Solidity for reentrancy" -> the request
    ("reviews my Solidity for reentrancy"), or None when this isn't a make-a-skill
    utterance. Exposed so the router can own the lane decision (core/router.py is
    not ours to edit) — see the note in the handover.
    """
    m = _MAKE_SKILL_RE.match(str(text or "").strip())
    if not m:
        return None
    req = m.group(1).strip(" .?!")
    return req or None


def _title_from(request):
    """Fallback skill name when the model didn't give one."""
    words = [w for w in re.split(r"\W+", str(request)) if w][:4]
    return " ".join(w.capitalize() for w in words) or "New Skill"


def voice_lane(query):
    """
    The whole "make a skill by voice" lane, in router-result shape
    ({route, answer, speak, note_path}) — or None when `query` isn't a
    make-a-skill utterance, so the router can fall through to its other lanes.

    Lives here rather than in core/router.py so the router only needs a two-line
    hook. Never raises: a failure comes back as a spoken sentence, because a
    voice turn that 500s is a voice turn the user just lost.
    """
    request = parse_make_request(query)
    if not request:
        return None
    try:
        s = create_from_request(request, author="Abhijeeth", activate_now=True)
    except Exception as e:
        msg = f"I couldn't write that skill: {e}"
        return {"route": "skill", "answer": msg, "speak": msg, "note_path": None}
    msg = (f"Made a skill called {s['name']} and switched it on. "
           f"{s['description']}").strip()
    return {"route": "skill", "answer": msg, "speak": msg, "note_path": None,
            "skill": {k: v for k, v in s.items() if k != "body"}}


# ---- first-run seeding -----------------------------------------------------

_SEEDED = False


def seed_defaults():
    """
    Copy the bundled first-party skills into ~/.claw/skills/ on first run, so the
    gallery is never empty. Mirrors core/config.py's config template seeding: a
    file that already exists is left alone (yours wins), and the Claw persona is
    switched on by default. Idempotent, best-effort, never raises.
    """
    global _SEEDED
    if _SEEDED:
        return 0
    _SEEDED = True
    if not SEED_DIR.is_dir():
        return 0
    dest = skills_dir()
    n = 0
    for src in sorted(SEED_DIR.glob("*.md")):
        target = dest / src.name
        if target.exists():
            continue
        try:
            shutil.copyfile(src, target)
            n += 1
        except OSError as e:
            print(f"[claw] skills: could not seed {src.name}: {e}", flush=True)
    if n:
        print(f"[claw] skills: seeded {n} first-party skill(s) into {dest}", flush=True)
    return n
