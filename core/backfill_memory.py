"""
Vault -> memory-index backfill, one-shot and incremental.

  python -m core.backfill_memory     # index the vault's claw/ notes (only new/changed)

index_changed_notes() is also called by core.server's periodic re-sync thread.
Progress is tracked in <vault>/claw/.claw-index-state.json. A note's hash is
recorded as DONE (plain string value) only after supermemory confirms a
non-failed ingest; until then the entry is a pending dict
{"hash", "id", "status": "pending"} that every pass re-checks via
GET /v3/documents/{id}. Failed/vanished docs are deleted and dropped from state
so the next pass re-indexes them (self-heal) — a "queued then failed" document
can never be marked done forever, which is exactly what poisoned the index
before the revamp (B2).

No-op (with a message) when the configured backend is the vault — the vault is
its own index.
"""
import hashlib
import json
import pathlib
import re

from . import config, memory_backend

_STATE_FILE = ".claw-index-state.json"

# Statuses that mean "ingested for real". Anything not done and not dead is
# still in flight ("queued", "extracting", "chunking", …) and stays pending.
_DONE_STATUSES = {"done", "completed", "success", "indexed"}
_DEAD_STATUSES = {"failed", "missing"}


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


def _entry_hash(entry):
    """Content hash of a state entry — str = confirmed, dict = pending."""
    if isinstance(entry, str):
        return entry
    if isinstance(entry, dict):
        return entry.get("hash")
    return None


def _confirm_pending(backend, state, verbose=False):
    """
    Confirmation pass: poll supermemory for every pending doc and promote it to
    done (plain hash) only when the ingest actually succeeded. Failed/missing
    docs are deleted server-side and dropped from state so the caller's index
    pass re-POSTs them. Returns (confirmed, still_pending, dropped).
    """
    confirmed = pending = dropped = 0
    for key, entry in list(state.items()):
        if isinstance(entry, str):
            continue  # already confirmed
        doc_id = (entry or {}).get("id")
        status = backend.document_status(doc_id)
        if status is None:
            pending += 1  # supermemory unreachable — try again next pass
        elif status in _DEAD_STATUSES:
            backend.delete_document(doc_id)  # purge the corpse before re-index
            del state[key]
            dropped += 1
            if verbose:
                print(f"[backfill] ingest FAILED, will retry: {key}", flush=True)
        elif status in _DONE_STATUSES:
            state[key] = entry.get("hash", "")
            confirmed += 1
        else:
            pending += 1  # queued/extracting/… — still in flight
    return confirmed, pending, dropped


def index_changed_notes(verbose=False):
    """
    Index vault claw/ notes that are new or changed since the last run into the
    configured memory backend, after confirming (or retrying) earlier pending
    ingests. Returns the number of notes (re)submitted (0 when the backend is
    the vault — it is its own index).
    """
    backend = memory_backend.get_backend()
    if backend.name != "supermemory":
        return 0
    notes_dir = _notes_dir()
    if not notes_dir.exists():
        return 0
    state_path = notes_dir / _STATE_FILE
    state = _load_state(state_path)

    # 1) settle earlier submissions: promote confirmed, drop failed for retry
    confirmed, still_pending, dropped = _confirm_pending(backend, state, verbose)

    # 2) submit new/changed notes (and the dropped failures) for ingestion
    paths = sorted(notes_dir.rglob("*.md"))
    indexed = failed = 0
    for i, path in enumerate(paths, 1):
        try:
            raw = path.read_text(errors="ignore")
        except OSError:
            continue
        digest = hashlib.md5(raw.encode("utf-8", "ignore")).hexdigest()
        key = str(path)
        entry = state.get(key)
        if _entry_hash(entry) == digest:
            continue  # unchanged since last submission (confirmed or in flight)
        if isinstance(entry, dict) and entry.get("id"):
            backend.delete_document(entry["id"])  # note changed mid-flight
        title, tags, body = _frontmatter(raw)
        title = title or path.stem
        res = backend.index_note(title, body, tags, key)
        if res is None:
            state.pop(key, None)  # POST failed — retry from scratch next pass
            failed += 1
            if verbose:
                print(f"[backfill] {i}/{len(paths)}  FAILED  {title[:60]}", flush=True)
            continue
        doc_id = (res or {}).get("id") if isinstance(res, dict) else None
        # accepted != ingested: park as pending until a confirmation pass sees a
        # done status. (No id to poll -> old behavior: trust the accept.)
        state[key] = {"hash": digest, "id": doc_id, "status": "pending"} if doc_id else digest
        indexed += 1
        if verbose:
            print(f"[backfill] {i}/{len(paths)}  submitted  {title[:60]}", flush=True)
    try:
        state_path.write_text(json.dumps(state, indent=0))
    except OSError:
        pass
    if verbose:
        skipped = len(paths) - indexed - failed
        print(f"[backfill] done: {indexed} submitted, {skipped} unchanged, "
              f"{failed} failed to submit; earlier passes: {confirmed} confirmed, "
              f"{still_pending} still ingesting, {dropped} failed->retried.")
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
