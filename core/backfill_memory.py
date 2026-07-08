"""
One-shot backfill: index the vault's existing claw/ notes into supermemory.

  python -m core.backfill_memory

No-op (with a message) when the configured backend is the vault — the vault is
its own index. Safe to re-run; supermemory dedupes on content server-side.
"""
import pathlib
import re

from . import config, memory_backend


def _frontmatter(text):
    """Pull title/tags out of a note's frontmatter (best-effort)."""
    title, tags = None, []
    m = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
    if m:
        fm = m.group(1)
        t = re.search(r"^title:\s*(.+)$", fm, re.MULTILINE)
        if t:
            title = t.group(1).strip()
        tg = re.search(r"^tags:\s*\[(.*?)\]", fm, re.MULTILINE)
        if tg:
            tags = [x.strip() for x in tg.group(1).split(",") if x.strip()]
        text = text[m.end():]
    return title, tags, text.strip()


def main():
    backend = memory_backend.get_backend()
    if backend.name != "supermemory":
        print("[backfill] memory_backend is 'vault' — nothing to index (the vault "
              "is its own index). Set memory_backend: supermemory + "
              "SUPERMEMORY_API_KEY to backfill.")
        return

    c = config.load()
    notes_dir = pathlib.Path(c["vault_path"]).expanduser() / c.get("notes_subdir", "claw")
    if not notes_dir.exists():
        print(f"[backfill] no notes dir at {notes_dir}")
        return

    paths = sorted(notes_dir.rglob("*.md"))
    print(f"[backfill] indexing {len(paths)} notes from {notes_dir} …")
    ok = failed = 0
    for i, path in enumerate(paths, 1):
        try:
            raw = path.read_text(errors="ignore")
        except OSError:
            failed += 1
            continue
        title, tags, body = _frontmatter(raw)
        title = title or path.stem
        if backend.index_note(title, body, tags, str(path)) is not None:
            ok += 1
        else:
            failed += 1
        print(f"[backfill] {i}/{len(paths)}  {title[:60]}", flush=True)
    print(f"[backfill] done: {ok} indexed, {failed} failed.")


if __name__ == "__main__":
    main()
