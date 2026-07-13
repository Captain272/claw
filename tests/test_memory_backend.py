"""
The memory backend — READ-ONLY tests (core/memory_backend.py is off-limits to edit).

THE BUG THIS FILE EXISTS FOR
---------------------------
Recall silently returned ZERO results for weeks. The cause was a one-character
mismatch in the supermemory wire protocol:

    POST /v3/documents  takes the SINGULAR  "containerTag":  "claw"
    POST /v3/search     takes the PLURAL    "containerTags": ["claw"]

Search was sending the singular form. supermemory does not error on an unknown
field — it just matches nothing. So every recall returned [], the backend
"gracefully degraded" to the vault keyword scan, and nothing anywhere raised.
The failure was completely invisible: no exception, no log line, no 4xx.

That is the exact shape of bug a test suite exists to catch, and the reason
`test_search_uses_the_PLURAL_containerTags_key` below asserts on the REQUEST BODY
rather than on the return value. Asserting the return value would have passed
even with the bug, because the vault fallback still returned plausible results.
"""
import pytest

from core import memory_backend


class FakeResponse:
    def __init__(self, payload, status_code=200):
        self._payload = payload
        self.status_code = status_code
        self.ok = status_code < 400

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


@pytest.fixture
def wire(monkeypatch):
    """Capture what the backend actually puts on the wire."""
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append({"url": url, "json": json, "headers": headers})
        return FakeResponse({"results": [
            {"title": "Pricing decision",
             "chunks": [{"content": "We went usage-based."}],
             "score": 0.9,
             "metadata": {"title": "Pricing decision", "path": "/vault/pricing.md"}},
        ]})

    monkeypatch.setattr(memory_backend.requests, "post", fake_post)
    return sent


# ==========================================================================
# REGRESSION — the containerTag / containerTags typo. Do not weaken.
# ==========================================================================
def test_search_uses_the_PLURAL_containerTags_key(wire):
    """
    /v3/search matches NOTHING unless the container tag is sent as the plural
    ARRAY form. The singular form is silently ignored by the API — which is why
    this must be asserted on the request body, not on the results.
    """
    backend = memory_backend.SupermemoryBackend()
    backend.query("what did I decide about pricing", k=5)

    assert wire, "the search request was never sent"
    body = wire[-1]["json"]

    assert "containerTags" in body, (
        "search is sending the SINGULAR 'containerTag' again. supermemory ignores the "
        "unknown field, matches nothing, returns [], and the backend silently degrades "
        "to the vault scan — recall goes dead with no error anywhere. This is the bug.")
    assert body["containerTags"] == ["claw"], body
    assert isinstance(body["containerTags"], list), "it must be an ARRAY, not a string"
    assert "containerTag" not in body, "the singular key is not what /v3/search reads"


def test_index_uses_the_SINGULAR_containerTag_key(monkeypatch):
    """The other half of the asymmetry — and the reason the bug was easy to make.
    /v3/documents really does take the singular form. Pin both so a well-meaning
    'consistency' fix doesn't break ingestion instead."""
    sent = []

    def fake_post(url, json=None, headers=None, timeout=None):
        sent.append(json)
        return FakeResponse({"id": "doc-1"})

    monkeypatch.setattr(memory_backend.requests, "post", fake_post)
    memory_backend.SupermemoryBackend().index_note(
        title="T", body="B", tags=["research"], path="/vault/t.md")

    assert sent[-1]["containerTag"] == "claw"
    assert "containerTags" not in sent[-1]


def test_search_actually_returns_the_results_it_was_given(wire):
    """Recall must RECALL. Nothing ever asserted this, which is how a dead backend
    went unnoticed for weeks."""
    hits = memory_backend.SupermemoryBackend().query("pricing", k=5)
    assert hits, "the backend returned no results for a search that clearly matched"
    assert hits[0]["title"] == "Pricing decision"
    assert "usage-based" in hits[0]["snippet"]
    assert hits[0]["path"] == "/vault/pricing.md"


def test_search_hits_the_search_endpoint_not_the_documents_endpoint(wire):
    memory_backend.SupermemoryBackend().query("pricing")
    assert wire[-1]["url"].endswith("/v3/search")


# --------------------------------------------------------------------------
# Fail-soft: supermemory being down must never break recall.
# --------------------------------------------------------------------------
def test_a_dead_supermemory_degrades_to_the_vault_scan(monkeypatch):
    def dead(*a, **k):
        raise ConnectionError("supermemory is not running")

    monkeypatch.setattr(memory_backend.requests, "post", dead)
    from core import memory
    monkeypatch.setattr(memory, "search", lambda text, limit=5: [
        {"title": "From the vault", "snippet": "s", "score": 1, "path": "/v/n.md"}])

    hits = memory_backend.SupermemoryBackend().query("anything")
    assert hits[0]["title"] == "From the vault", (
        "supermemory is only an INDEX — the vault is canonical and must answer when "
        "the index is down")


def test_an_empty_supermemory_result_falls_back_rather_than_returning_nothing(
        monkeypatch):
    """The precise symptom of the containerTag bug: a 200 with zero results. The
    backend must fall back to the vault instead of reporting 'you have no notes'."""
    monkeypatch.setattr(memory_backend.requests, "post",
                        lambda *a, **k: FakeResponse({"results": []}))
    from core import memory
    monkeypatch.setattr(memory, "search", lambda text, limit=5: [
        {"title": "From the vault", "snippet": "s", "score": 1, "path": "/v/n.md"}])

    hits = memory_backend.SupermemoryBackend().query("anything")
    assert hits and hits[0]["title"] == "From the vault"


def test_a_garbage_response_shape_does_not_raise(monkeypatch):
    monkeypatch.setattr(memory_backend.requests, "post",
                        lambda *a, **k: FakeResponse({"results": ["not-a-dict", None, 42]}))
    from core import memory
    monkeypatch.setattr(memory, "search", lambda text, limit=5: [])
    assert memory_backend.SupermemoryBackend().query("anything") == []


def test_indexing_failure_is_swallowed_because_the_vault_is_canonical(monkeypatch):
    def dead(*a, **k):
        raise ConnectionError("down")

    monkeypatch.setattr(memory_backend.requests, "post", dead)
    assert memory_backend.SupermemoryBackend().index_note("t", "b", [], "/p") is None


# --------------------------------------------------------------------------
# Secrets must not travel to a loopback server, and must not be required.
# --------------------------------------------------------------------------
def test_no_api_key_means_no_auth_header(monkeypatch):
    """Keyless is the whole product. The local supermemory server auto-authenticates
    loopback, so a missing key must be normal operation — not an error."""
    from core import creds
    monkeypatch.setattr(creds, "get", lambda k, default=None: None)
    assert memory_backend.SupermemoryBackend()._headers() == {}
