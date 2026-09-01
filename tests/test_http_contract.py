"""
HTTP contract tests — the layer that actually matters.

These assert the JSON shape the Electron front-end destructures. They are written
against the HTTP surface, not against Python internals, ON PURPOSE: three agents
are rewriting core/ right now, and a contract test survives a refactor that moves
every function in the file. If `/ask` still returns {route, answer, speak,
note_path}, the renderer still works — whatever happened underneath.

Nothing here calls a model: `fake_llm` stubs the lane calls, and the autouse
guards in conftest hard-block the network and the `claude` CLI.
"""
import io
import json

import pytest

CONTRACT = {"route", "answer", "speak", "note_path"}


# --------------------------------------------------------------------------
# /health
# --------------------------------------------------------------------------
def test_health(client):
    r = client.get("/health")
    assert r.status_code == 200
    body = r.json()
    assert {"ok": True, "service": "claw-core"}.items() <= body.items()
    # /health also names the BRAIN that is answering, so a bench run cannot mislabel
    # router results as agentic (bench/runner.py reads this when given --url).
    assert body["brain"] in ("router", "agentic", "unknown")


# --------------------------------------------------------------------------
# /ask — the core contract
# --------------------------------------------------------------------------
def test_ask_returns_the_full_contract(client, fake_llm):
    r = client.post("/ask", json={"text": "hello", "speak": False})
    assert r.status_code == 200
    body = r.json()
    assert CONTRACT <= set(body), f"missing contract keys: {CONTRACT - set(body)}"
    assert body["query"] == "hello"       # /ask echoes the query back
    assert body["route"] == "fast"
    assert body["speak"] == "An answer."


def test_ask_speak_true_goes_through_the_streaming_speaker(client, fake_llm):
    from core import tts
    r = client.post("/ask", json={"text": "hello", "speak": True})
    assert r.status_code == 200
    assert CONTRACT <= set(r.json())
    assert tts.spoken_in_test, "speak=true must actually hand text to the TTS layer"


def test_ask_point_lane_returns_targets_and_point(client, fake_llm, monkeypatch):
    import core.pointer as pointer
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: {
        "found": True, "action": "click", "label": "Submit",
        "x": 10, "y": 20, "w": 40, "h": 12, "kind": "ax"})
    body = client.post("/ask", json={"text": "click the submit button",
                                     "speak": False}).json()
    assert CONTRACT <= set(body)
    assert body["route"] == "point"
    assert body["point"] == {"x": 10, "y": 20}
    assert body["targets"][0]["label"] == "Submit"
    assert body["targets"][0]["w"] == 40     # a real AX frame -> the overlay draws a BOX


def test_ask_agent_lane_returns_job_id(client, fake_llm, monkeypatch):
    from core import jobs
    monkeypatch.setattr(jobs, "submit", lambda q: "job-abc")
    body = client.post("/ask", json={"text": "schedule a follow up",
                                     "speak": False}).json()
    assert CONTRACT <= set(body)
    assert body["route"] == "agent"
    assert body["job_id"] == "job-abc"


def test_ask_with_empty_text_does_not_500(client, fake_llm):
    r = client.post("/ask", json={"text": "", "speak": False})
    assert r.status_code == 200
    assert CONTRACT <= set(r.json())


def test_ask_rejects_a_malformed_body(client):
    assert client.post("/ask", json={}).status_code == 422       # `text` is required


# --------------------------------------------------------------------------
# /listen — STT in, spoken answer out
# --------------------------------------------------------------------------
def _wav():
    return ("clip.wav", io.BytesIO(b"RIFF....WAVEfmt "), "audio/wav")


def test_listen_returns_transcript_plus_the_contract(client, fake_llm, monkeypatch):
    from core import stt
    monkeypatch.setattr(stt, "transcribe", lambda p: "hello")
    body = client.post("/listen", files={"audio": _wav()},
                       data={"speak": "false"}).json()
    assert body["transcript"] == "hello"
    assert CONTRACT <= set(body)
    assert body["route"] == "fast"


def test_listen_streaming_emits_transcript_then_deltas_then_final(client, fake_llm,
                                                                  monkeypatch):
    from core import stt
    monkeypatch.setattr(stt, "transcribe", lambda p: "hello")
    with client.stream("POST", "/listen", files={"audio": _wav()},
                       data={"speak": "false", "stream": "true"}) as r:
        assert r.status_code == 200
        lines = [json.loads(l) for l in r.iter_lines() if l.strip()]

    kinds = [l["type"] for l in lines]
    assert kinds[0] == "transcript"
    assert kinds[-1] == "final"
    assert "delta" in kinds, "the streaming path must emit deltas, not just a final"
    final = lines[-1]
    assert CONTRACT <= set(final)
    assert final["transcript"] == "hello"


def test_listen_empty_transcript_degrades_and_does_not_crash(client, fake_llm,
                                                             monkeypatch):
    from core import stt
    monkeypatch.setattr(stt, "transcribe", lambda p: "")
    body = client.post("/listen", files={"audio": _wav()},
                       data={"speak": "false"}).json()
    assert body["error"] == "empty transcript"
    assert CONTRACT <= set(body), "even an STT failure must return the full contract"
    assert body["route"] is None


# --------------------------------------------------------------------------
# /speak/*
# --------------------------------------------------------------------------
def test_speak(client):
    from core import tts
    r = client.post("/speak", json={"text": "hi there"})
    assert r.status_code == 200
    assert r.json()["ok"] is True
    assert "hi there" in tts.spoken_in_test


def test_speak_stop(client):
    r = client.post("/speak/stop")
    assert r.status_code == 200 and r.json()["ok"] is True


def test_speak_status(client):
    r = client.get("/speak/status")
    assert r.status_code == 200
    assert isinstance(r.json()["speaking"], bool)


# --------------------------------------------------------------------------
# /audio/devices — real call (tts.list_devices already fails soft to empty lists)
# --------------------------------------------------------------------------
def test_audio_devices_shape(client):
    body = client.get("/audio/devices").json()
    assert set(body) == {"outputs", "inputs", "selected"}
    assert isinstance(body["outputs"], list) and isinstance(body["inputs"], list)
    for d in body["outputs"] + body["inputs"]:
        assert {"index", "name", "default"} <= set(d)


# --------------------------------------------------------------------------
# /skills
# --------------------------------------------------------------------------
def test_skills_gallery_shape(client):
    body = client.get("/skills").json()
    assert {"skills", "categories", "active"} <= set(body)
    assert isinstance(body["skills"], list)
    assert isinstance(body["categories"], list) and body["categories"]
    for s in body["skills"]:
        assert {"id", "name", "active"} <= set(s)
        assert isinstance(s["active"], bool)
    assert set(body["active"]) <= {s["id"] for s in body["skills"]}


def test_skill_crud_and_activation_roundtrip(client):
    made = client.post("/skills", json={
        "name": "Test Skill", "body": "Always answer in haiku.",
        "category": "General", "description": "d", "activate": False}).json()
    assert made["id"] == "test-skill"

    assert client.get("/skills/test-skill").json()["body"] == "Always answer in haiku."

    client.post("/skills/test-skill/activate")
    assert "test-skill" in client.get("/skills").json()["active"]

    client.post("/skills/test-skill/deactivate")
    assert "test-skill" not in client.get("/skills").json()["active"]

    assert client.delete("/skills/test-skill").status_code == 200
    assert client.get("/skills/test-skill").status_code == 404


def test_unknown_skill_404s_not_500s(client):
    assert client.get("/skills/nope-not-here").status_code == 404


# --------------------------------------------------------------------------
# /agents
# --------------------------------------------------------------------------
def test_agents_list_shape(client):
    r = client.get("/agents")
    assert r.status_code == 200
    body = r.json()
    assert "agents" in body and isinstance(body["agents"], list)


def test_unknown_agent_404s(client):
    assert client.get("/agents/nope-not-here").status_code == 404


# --------------------------------------------------------------------------
# /integrations
# --------------------------------------------------------------------------
def test_integrations_shape(client):
    r = client.get("/integrations")
    assert r.status_code == 200
    body = r.json()
    assert "integrations" in body
    for i in body["integrations"]:
        assert {"key", "name"} <= set(i)


def test_integrations_relevant_never_500s(client):
    """The pitch endpoint: POST an utterance, get back the one integration worth
    suggesting (or null). It must never throw on an utterance it has no pitch for."""
    r = client.post("/integrations/relevant", json={"text": "what's the weather"})
    assert r.status_code == 200
    assert "integration" in r.json()


# --------------------------------------------------------------------------
# /jobs
# --------------------------------------------------------------------------
def test_jobs_list_shape(client):
    body = client.get("/jobs").json()
    assert "jobs" in body and isinstance(body["jobs"], list)


def test_unknown_job_404s(client):
    assert client.get("/jobs/nope").status_code == 404


# --------------------------------------------------------------------------
# The guards themselves. If these ever pass silently, the suite has stopped
# protecting the user's quota — which is the whole reason they exist.
# --------------------------------------------------------------------------
def test_the_network_guard_actually_blocks(client):
    import requests
    from conftest import NetworkBlocked
    with pytest.raises(NetworkBlocked):
        requests.get("https://example.com")


def test_the_claude_cli_guard_actually_blocks():
    import subprocess
    from conftest import ClaudeCLIBlocked
    with pytest.raises(ClaudeCLIBlocked):
        subprocess.run(["claude", "-p", "hello"])


def test_the_suite_is_not_writing_to_the_real_home():
    import os
    import pathlib
    assert "claw-test-home" in os.environ["HOME"]
    assert not (pathlib.Path.home() / "Documents" / "Winterfell").exists() or \
        "claw-test-home" in str(pathlib.Path.home())
