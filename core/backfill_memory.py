"""
Vault -> memory-index backfill, one-shot and incremental.

  python -m core.backfill_memory     # index the vault's claw/ notes (only new/changed)

index_changed_notes() is also called by core.server's periodic re-sync thread.
Progress is tracked in <vault>/claw/.claw-index-state.json (path -> content hash),
so re-runs and the 30-minute loop only index notes that are new or actually
changed — the OpenClaw mirror rewriting identical files does not re-ingest them.

No-op (with a message) when the configured backend is the vault — the vault is
its own index.
"""
import hashlib
import json
import pathlib
import re

from . import config, memory_backend

_STATE_FILE = ".claw-index-state.json"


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


def _notes_dir():
    c = config.load()
    return pathlib.Path(c["vault_path"]).expanduser() / c.get("notes_subdir", "claw")


def _load_state(state_path):
    try:
        s = json.loads(state_path.read_text())
        return s if isinstance(s, dict) else {}
    except Exception:
        return {}


def index_changed_notes(verbose=False):
    """
    Index vault claw/ notes that are new or changed since the last run into the
    configured memory backend. Returns the number of notes indexed (0 when the
    backend is the vault — it is its own index).
    """
    backend = memory_backend.get_backend()
    if backend.name != "supermemory":
        return 0
    notes_dir = _notes_dir()
    if not notes_dir.exists():
        return 0
    state_path = notes_dir / _STATE_FILE
    state = _load_state(state_path)

    paths = sorted(notes_dir.rglob("*.md"))
    indexed = failed = 0
    for i, path in enumerate(paths, 1):
        try:
            raw = path.read_text(errors="ignore")
        except OSError:
            continue
        digest = hashlib.md5(raw.encode("utf-8", "ignore")).hexdigest()
        key = str(path)
        if state.get(key) == digest:
            continue  # unchanged since last index
        title, tags, body = _frontmatter(raw)
        title = title or path.stem
        if backend.index_note(title, body, tags, key) is not None:
            state[key] = digest
            indexed += 1
            if verbose:
                print(f"[backfill] {i}/{len(paths)}  {title[:60]}", flush=True)
        else:
            failed += 1
            if verbose:
                print(f"[backfill] {i}/{len(paths)}  FAILED  {title[:60]}", flush=True)
    try:
        state_path.write_text(json.dumps(state, indent=0))
    except OSError:
        pass
    if verbose:
        skipped = len(paths) - indexed - failed
        print(f"[backfill] done: {indexed} indexed, {skipped} unchanged, {failed} failed.")
    return indexed


def main():
    backend = memory_backend.get_backend()
    if backend.name != "supermemory":
        print("[backfill] memory_backend is 'vault' — nothing to index (the vault "
              "is its own index). Set memory_backend: supermemory to backfill.")
        return
    notes_dir = _notes_dir()
    if not notes_dir.exists():
        print(f"[backfill] no notes dir at {notes_dir}")
        return
    print(f"[backfill] indexing new/changed notes from {notes_dir} …")
    index_changed_notes(verbose=True)


if __name__ == "__main__":
    main()
