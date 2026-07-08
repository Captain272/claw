"""
Personal context assembly.

Every answer is grounded in (a) who Abhijeeth is + the Claw persona (seed files)
and (b) the most relevant notes already in his Obsidian vault. This is what stops
the fast path from feeling like a generic chatbot.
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


def system_prompt(query=None):
    """
    Build the system prompt: persona + profile seed + relevant vault notes.
    Capped to config.context_max_chars so the fast path stays fast.
    """
    c = config.load()
    cap = c.get("context_max_chars", 6000)
    parts = [
        "You are Claw, Abhijeeth's personal voice copilot. Terse, direct, opinionated. "
        "Answer for speech: concise, no markdown headers, no filler. "
        "You already know him from the profile below — never ask who he is.",
        _seed()[:cap],
    ]
    if query:
        try:
            from . import memory_backend
            notes = memory_backend.get_backend().query(query, k=3)
        except Exception:
            notes = memory.search(query, limit=3)  # today's behavior, no matter what
        if notes:
            recall = "\n".join(
                f"- [[{n['title']}]]: {n['snippet']}" for n in notes
            )
            parts.append(
                "Relevant notes from his Obsidian vault (use if helpful):\n" + recall
            )
    return "\n\n".join(parts)
