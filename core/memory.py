"""
Obsidian vault as Claw's second brain.

Writes structured markdown notes (frontmatter + body + [[wikilinks]]) into the
Winterfell vault, appends to a daily log, and does lightweight keyword/graph
retrieval over existing notes so answers stay grounded in what Claw already knows.

No heavyweight deps — plain markdown so Obsidian's own graph/backlinks just work.
"""
import datetime
import pathlib
import re
import threading

from . import config

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")

# Noise words that add no retrieval signal (esp. recall phrasing like "according to my notes").
_STOPWORDS = {
    "the", "and", "for", "are", "was", "were", "what", "whats", "which", "who", "whom",
    "when", "where", "why", "how", "did", "does", "do", "you", "your", "yours", "our",
    "my", "mine", "me", "i", "we", "us", "about", "according", "notes", "note", "most",
    "more", "some", "any", "that", "this", "these", "those", "with", "from", "into",
    "have", "has", "had", "been", "being", "is", "of", "to", "in", "on", "at", "as",
    "it", "its", "be", "or", "an", "a", "tell", "know", "say", "said", "recall",
    "remember", "remind", "prefer", "preferred", "things", "stuff",
}


def _terms(query):
    return [t for t in _SLUG_RE.split(query.lower())
            if len(t) > 2 and t not in _STOPWORDS]


def _cfg():
    c = config.load()
    vault = pathlib.Path(c["vault_path"]).expanduser()
    notes = vault / c.get("notes_subdir", "claw")
    daily = vault / c.get("daily_subdir", "claw/daily")
    return vault, notes, daily


def _slug(title):
    return _SLUG_RE.sub("-", title.lower()).strip("-")[:80] or "note"


def _today():
    # local date; callers can override for tests
    return datetime.date.today().isoformat()


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def save_note(title, body, links=None, tags=None, source=None):
    """
    Write a markdown note into the vault. Returns the file path.
    `links` -> rendered as a Links section of [[wikilinks]] (Obsidian graph edges).
    """
    _, notes_dir, _ = _cfg()
    notes_dir.mkdir(parents=True, exist_ok=True)
    links = links or []
    tags = tags or []

    fm = ["---", f"title: {title}", f"created: {_now()}", "type: claw-note"]
    if tags:
        fm.append("tags: [" + ", ".join(tags) + "]")
    if source:
        fm.append(f"source: {source}")
    fm.append("---")

    parts = ["\n".join(fm), "", f"# {title}", "", body.strip(), ""]
    if links:
        parts.append("## Related")
        parts.extend(f"- [[{l}]]" for l in links)
        parts.append("")

    path = notes_dir / f"{_slug(title)}.md"
    # avoid clobbering a different note with the same slug
    if path.exists() and title not in path.read_text():
        path = notes_dir / f"{_slug(title)}-{_now().replace(' ', '-').replace(':', '')}.md"
    path.write_text("\n".join(parts))
    append_daily(f"Saved note [[{title}]]" + (f" — {source}" if source else ""))
    # mirror into the configured memory index (supermemory when enabled) —
    # fire-and-forget, never blocks or breaks the save. Covers capture_fact too.
    _index_async(title, body.strip(), tags, path)
    return path


def _index_async(title, body, tags, path):
    """Best-effort index into the memory backend on a daemon thread."""
    def _do():
        try:
            from . import memory_backend
            memory_backend.get_backend().index_note(title, body, tags, str(path))
        except Exception:
            pass  # indexing must never break a save
    try:
        threading.Thread(target=_do, daemon=True).start()
    except Exception:
        pass


def capture_fact(text, tags=None):
    """
    Store a durable fact stated by the user ("remember that ...") as a small note,
    no web/LLM. Returns the file path. Title is derived from the fact's first clause.
    """
    text = text.strip()
    title = re.split(r"[.\n]", text, 1)[0].strip()
    title = (title[:70] + "…") if len(title) > 70 else title
    return save_note(
        title=title or "Fact", body=text,
        links=_SUGGEST(text), tags=(tags or []) + ["fact"], source="claw-capture",
    )


def note_date(path):
    """
    A note's date for recency reasoning in recall context: frontmatter
    `created:`/`date:` when present, else the file's mtime. '' when unknown —
    supermemory hits sometimes carry no path.
    """
    if not path:
        return ""
    try:
        p = pathlib.Path(path)
        head = p.read_text(errors="ignore")[:600]
        m = re.search(r"^(?:created|date):\s*(\d{4}-\d{2}-\d{2})", head, re.MULTILINE)
        if m:
            return m.group(1)
        return datetime.date.fromtimestamp(p.stat().st_mtime).isoformat()
    except Exception:
        return ""


def read_note(path, max_chars=1200):
    """Return a note's body text (frontmatter stripped), capped."""
    try:
        text = pathlib.Path(path).read_text(errors="ignore")
    except OSError:
        return ""
    text = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.DOTALL)
    return text.strip()[:max_chars]


def context_block(query, limit=5, per_note=900):
    """
    Build a grounded context block from the user's own notes for the recall lane.
    Returns (block_text, [titles]) — empty block if nothing relevant. Each note
    header carries its date (frontmatter or mtime) for recency reasoning.
    """
    try:
        from . import memory_backend
        hits = memory_backend.get_backend().query(query, k=limit)
    except Exception:
        hits = search(query, limit=limit)  # keep today's behavior no matter what
    if not hits:
        return "", []
    chunks, titles = [], []
    for h in hits:
        # vault hits carry a path -> read the full note; supermemory hits may
        # only carry the indexed snippet -> use that
        body = read_note(h["path"], max_chars=per_note) if h.get("path") else ""
        body = body or (h.get("snippet") or "")
        if body:
            date = note_date(h.get("path"))
            when = f" ({date})" if date else ""
            chunks.append(f"### {h['title']}{when}\n{body}")
            titles.append(h["title"])
    return "\n\n".join(chunks), titles


# late-bound to avoid import cycle with router's link suggester
def _SUGGEST(text):
    return [h["title"] for h in search(text, limit=3)]


def append_daily(line):
    """Append a timestamped bullet to today's daily log note."""
    _, _, daily_dir = _cfg()
    daily_dir.mkdir(parents=True, exist_ok=True)
    path = daily_dir / f"{_today()}.md"
    if not path.exists():
        path.write_text(f"---\ntype: daily\ndate: {_today()}\n---\n\n# {_today()}\n\n")
    with path.open("a") as fh:
        fh.write(f"- {datetime.datetime.now().strftime('%H:%M')} — {line}\n")
    return path


def search(query, limit=5):
    """
    Lightweight retrieval: rank vault notes by keyword overlap with the query.
    Returns [{title, path, snippet, score}] for context injection / recall.
    """
    vault, _, _ = _cfg()
    if not vault.exists():
        return []
    terms = _terms(query)
    if not terms:
        return []
    hits = []
    for path in vault.rglob("*.md"):
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        low = text.lower()
        title = _title_of(text, path)
        title_low = title.lower()
        # body mentions + heavy boost for terms in the title or filename
        score = sum(low.count(t) for t in terms)
        score += 5 * sum(1 for t in terms if t in title_low)
        score += 3 * sum(1 for t in terms if t in path.stem.lower())
        if score:
            hits.append({
                "title": title,
                "path": str(path),
                "snippet": _snippet(text, terms),
                "score": score,
            })
    hits.sort(key=lambda h: h["score"], reverse=True)
    return hits[:limit]


def backlinks(title):
    """Find notes that [[link]] to `title` — the graph edges into a note."""
    vault, _, _ = _cfg()
    out = []
    for path in vault.rglob("*.md"):
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        for m in _WIKILINK_RE.finditer(text):
            if m.group(1).strip().lower() == title.strip().lower():
                out.append(str(path))
                break
    return out


def _title_of(text, path):
    m = re.search(r"^title:\s*(.+)$", text, re.MULTILINE)
    if m:
        return m.group(1).strip()
    m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    return m.group(1).strip() if m else path.stem


def _snippet(text, terms, width=200):
    low = text.lower()
    for t in terms:
        i = low.find(t)
        if i >= 0:
            start = max(0, i - width // 2)
            return text[start:start + width].replace("\n", " ").strip()
    return text[:width].replace("\n", " ").strip()
