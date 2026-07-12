"""
Personal context assembly.

Every answer is grounded in (a) who Abhijeeth is + the Claw persona (seed files)
and (b) the most relevant notes already in his Obsidian vault. This is what stops
the fast path from feeling like a generic chatbot.

A third source is the Skills Library (core/skills.py): the bodies of the skills
the user has switched ON in the gallery, injected right after the personal
context so they shape the reply. That block is budgeted (skills_max_chars) —
skills must never crowd out the profile or the vault recall. The Claw persona
itself is one of these skills (always_on), which is why Claw now owns its own
identity instead of borrowing OpenClaw's.

For the on-screen lanes (screen/guide/point) there's a fourth source:
`screen_block()` adds what macOS says is actually in front of him — the active
app, window title, browser URL, and the real interactive elements of the focused
window (core/screen.py). That's *knowing* the app instead of inferring it from
pixels; the screenshot still rides along, because AX and vision cover each
other's blind spots.
"""
import pathlib

from . import config, memory

_SEED_CACHE = None


def _seed():
    """Load + cache the static context seed files (USER.md, IDENTITY.md, ...)."""
    global _SEED_CACHE
    if _SEED_CACHE is not None:
        return _SEED_CACHE
    c = config.load()
    chunks = []
    for f in c.get("context_files", []):
        p = pathlib.Path(f).expanduser()
        if p.exists():
            chunks.append(f"### {p.name}\n{p.read_text(errors='ignore')}")
    _SEED_CACHE = "\n\n".join(chunks)
    return _SEED_CACHE


def skills_block(query=None):
    """
    The active skills' instruction bodies (core/skills.py), already budgeted.
    "" when nothing is active. Never raises — a skills failure degrades to a
    reply without skills, it never costs the user their answer.
    """
    try:
        from . import skills
        return skills.prompt_block(query)
    except Exception as e:
        print(f"[claw] skills block skipped: {e}", flush=True)
        return ""


def system_prompt(query=None):
    """
    Build the system prompt: base + profile seed + ACTIVE SKILLS + relevant vault
    notes. Capped to config.context_max_chars (seed) and skills_max_chars (skills)
    so the fast path stays fast.

    The base sentence below is only a floor — the real persona now lives in the
    always-on "Claw Persona" skill, so it can be edited (and shipped) like any
    other skill. Keep the floor: if the skills dir is empty or unreadable, Claw
    must still sound like Claw.
    """
    c = config.load()
    cap = c.get("context_max_chars", 6000)
    parts = [
        "You are Claw, Abhijeeth's personal voice copilot. Terse, direct, opinionated. "
        "Answer for speech: concise, no markdown headers, no filler. Never use emojis. "
        "You already know him from the profile below — never ask who he is.",
        _seed()[:cap],
    ]
    block = skills_block(query)
    if block:
        parts.append(block)
    if query:
        try:
            from . import memory_backend
            notes = memory_backend.get_backend().query(query, k=5)
        except Exception:
            notes = memory.search(query, limit=5)  # today's behavior, no matter what
        if notes:
            # each snippet is dated (frontmatter or mtime) so the model can
            # reason about recency ("my latest…", "back in June…")
            lines = []
            for n in notes:
                date = memory.note_date(n.get("path"))
                when = f" ({date})" if date else ""
                lines.append(f"- [[{n['title']}]]{when}: {n['snippet']}")
            recall = "\n".join(lines)
            parts.append(
                "Relevant notes from his Obsidian vault (use if helpful):\n" + recall
            )
    return "\n\n".join(parts)


def screen_block(elements=None):
    """
    OS-grounded screen context for the screen/guide/point lanes: the active app,
    window title, browser URL, and the focused window's real interactive elements
    (see core/screen.py). Prepended to those lanes' system prompts so the model
    KNOWS it's on github.com in Chrome instead of guessing from the pixels.

    Returns "" when nothing is knowable (no Accessibility permission, no frontmost
    app), so callers can concatenate it unconditionally. Never raises.
    """
    try:
        from . import screen
        return screen.prompt_block(elements=elements)
    except Exception:
        return ""


def with_screen(system, elements=None):
    """`system` + the screen block (when there is one). Convenience for the lanes."""
    block = screen_block(elements=elements)
    return f"{system}\n\n{block}" if block else system


def agent_message(query):
    """
    A background agent job's message, with the active skills prepended.

    The OpenClaw agent has no system-prompt slot we control (core/openclaw.py
    shells out to `openclaw agent -m <message>`), so the skills ride in-band,
    above the request. Same block, same budget as the voice lanes — an active
    skill has to mean the same thing in a 200-second agent job as it does in a
    two-second reply, or the gallery is a lie.
    """
    block = skills_block(query)
    return f"{block}\n\n---\n\nRequest: {query}" if block else query
