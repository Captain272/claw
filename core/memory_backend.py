"""
Pluggable memory index behind a tiny interface:

  index_note(title, body, tags, path)          -> add/update a note in the index
  query(text, k) -> [{title, snippet, score, path}]
  document_status(doc_id)                      -> ingest status ("done"/"failed"/…)
  delete_document(doc_id)                      -> purge a failed ingest

Backends:
  * VaultBackend       — today's keyword scan over the Obsidian vault (no deps).
  * SupermemoryBackend — semantic index via supermemory's HTTP API. The vault
    stays the canonical human-readable store; supermemory is only the retrieval
    index. EVERY call is wrapped: short timeout, and any failure falls back to
    VaultBackend — supermemory being down must never break the assistant.

Selection: config `memory_backend: vault|supermemory`. SUPERMEMORY_API_KEY is
OPTIONAL: the local supermemory server (supermemory_base_url on 127.0.0.1)
auto-authenticates loopback requests, so no key/header is needed there; the
hosted api.supermemory.ai still takes the key when present. Endpoint paths live
in config (`supermemory_add_path` / `supermemory_search_path`) so they can be
corrected without code changes if the API differs.
"""
import requests

from . import config, creds

_CONTAINER_TAG = "claw"
_TIMEOUT = 5  # seconds — memory indexing must never stall the voice loop


class VaultBackend:
    """The Obsidian vault is both store and index — indexing is a no-op."""
    name = "vault"

    def index_note(self, title, body, tags, path):
        return None  # the note already lives in the vault; nothing to do

    def document_status(self, doc_id):
        return None  # no remote index -> nothing to confirm

    def delete_document(self, doc_id):
        return False

    def query(self, text, k=5):
        from . import memory  # late import: memory <-> backend are cross-wired
        return [
            {"title": h["title"], "snippet": h["snippet"],
             "score": h["score"], "path": h["path"]}
            for h in memory.search(text, limit=k)
        ]


class SupermemoryBackend:
    """HTTP client for supermemory; falls back to VaultBackend on any failure."""
    name = "supermemory"

    def __init__(self):
        self._fallback = VaultBackend()

    def _headers(self):
        # No key -> no header: the local supermemory server auto-authenticates
        # requests from localhost, so keyless operation just works.
        key = creds.get("SUPERMEMORY_API_KEY")
        return {"Authorization": f"Bearer {key}"} if key else {}

    def _url(self, path_key, default):
        base = config.get("supermemory_base_url", "https://api.supermemory.ai").rstrip("/")
        return base + config.get(path_key, default)

    def index_note(self, title, body, tags, path):
        try:
            r = requests.post(
                self._url("supermemory_add_path", "/v3/documents"),
                json={
                    "content": f"# {title}\n\n{body}",
                    "metadata": {
                        "title": str(title or ""),
                        "tags": ",".join(tags or []),
                        "path": str(path or ""),
                    },
                    "containerTag": _CONTAINER_TAG,
                },
                headers=self._headers(), timeout=_TIMEOUT,
            )
            r.raise_for_status()
            return r.json()
        except Exception:
            return None  # indexing is best-effort; the vault copy always exists

    def document_status(self, doc_id):
        """
        Ingestion status of one document (GET /v3/documents/{id}) — the backfill
        confirmation pass promotes a note to done only after supermemory actually
        ingested it. Returns the status string ("done", "queued", "failed", …),
        "missing" on 404, or None when the server is unreachable.
        """
        if not doc_id:
            return None
        try:
            r = requests.get(
                self._url("supermemory_add_path", "/v3/documents") + f"/{doc_id}",
                headers=self._headers(), timeout=_TIMEOUT,
            )
            if r.status_code == 404:
                return "missing"
            r.raise_for_status()
            return (r.json() or {}).get("status") or "unknown"
        except Exception:
            return None  # unreachable -> the caller keeps the doc pending

    def delete_document(self, doc_id):
        """Delete a document (purge a failed ingest before re-indexing). Best-effort."""
        if not doc_id:
            return False
        try:
            r = requests.delete(
                self._url("supermemory_add_path", "/v3/documents") + f"/{doc_id}",
                headers=self._headers(), timeout=_TIMEOUT,
            )
            return r.ok or r.status_code == 404  # already gone counts as deleted
        except Exception:
            return False

    def query(self, text, k=5):
        try:
            r = requests.post(
                self._url("supermemory_search_path", "/v3/search"),
                # NB: /v3/documents takes singular containerTag, but /v3/search
                # silently matches nothing unless given the PLURAL array form.
                json={"q": text, "limit": k, "containerTags": [_CONTAINER_TAG]},
                headers=self._headers(), timeout=_TIMEOUT,
            )
            r.raise_for_status()
            results = (r.json() or {}).get("results") or []
            out = [h for h in (_shape(item) for item in results) if h]
            if out:
                return out[:k]
        except Exception:
            pass
        return self._fallback.query(text, k)  # graceful degrade to keyword scan


def _shape(item):
    """Normalize one supermemory result to {title, snippet, score, path}."""
    if not isinstance(item, dict):
        return None
    md = item.get("metadata") or {}
    snippet = ""
    chunks = item.get("chunks") or []
    if chunks and isinstance(chunks, list) and isinstance(chunks[0], dict):
        snippet = chunks[0].get("content") or ""
    snippet = snippet or item.get("content") or item.get("summary") or ""
    return {
        "title": item.get("title") or md.get("title") or "untitled",
        "snippet": " ".join(str(snippet).split())[:300],
        "score": item.get("score", 0),
        "path": md.get("path") or "",
    }


_BACKEND = None


def get_backend():
    """The configured backend (cached). No key needed for a local supermemory."""
    global _BACKEND
    if _BACKEND is None:
        if config.get("memory_backend", "vault") == "supermemory":
            _BACKEND = SupermemoryBackend()
        else:
            _BACKEND = VaultBackend()
    return _BACKEND
