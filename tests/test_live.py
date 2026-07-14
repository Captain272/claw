"""
LIVE tests — these reach the real world: the `claude` CLI on the user's
subscription, and the packaged app actually running on :8848.

*** THEY BURN QUOTA. THEY ARE DESELECTED BY DEFAULT AND MUST STAY THAT WAY. ***

pytest.ini sets `addopts = -m "not live"`, and CI asserts that line is still there.
Run them only when you deliberately mean to:

    ./scripts/test.sh --live
    make test-live
    make smoke                 # just the packaged-app smoke test

The autouse network/CLI guards in conftest.py step aside for `live`-marked tests —
they are the ONLY tests permitted to reach the outside world.

ON QUOTA. The user is AT THEIR WEEKLY CAP. So the smoke tests below assert the
CONTRACT, not the content: when the subscription is dry, the correct behaviour is a
200 carrying an honest "I'm out of Claude quota" sentence — NOT a 500, not a
traceback, and not silence. A quota reply therefore PASSES these tests. That is the
whole point of the fail-soft work: being out of quota is a state the app handles,
not an error.

Keep this file small. Behaviour is covered by the offline suite, for free.
"""
import os

import pytest
import requests

pytestmark = pytest.mark.live

BASE = os.environ.get("CLAW_CORE_URL", "http://127.0.0.1:8848")
CONTRACT = ("route", "answer", "speak", "note_path")


def _quota_dry(body):
    """The honest out-of-quota reply. A valid, passing outcome — see the docstring."""
    blob = f"{body.get('answer', '')} {body.get('speak', '')} {body.get('error', '')}".lower()
    return "quota" in blob or "rate limit" in blob


# --------------------------------------------------------------------------
# The `claude` CLI itself.
# --------------------------------------------------------------------------
def test_claude_cli_is_installed_and_answers():
    """The keyless spine: `claude -p` on the user's subscription, no API key."""
    from core import fast
    try:
        reply = fast.claude_cli(
            system="Reply with exactly one word.",
            user="Say the word: pong",
            timeout=60,
        )
    except fast.ClaudeQuotaError:
        pytest.skip("the Claude subscription is out of quota — nothing to prove here")
    assert isinstance(reply, str) and reply.strip()
    assert "pong" in reply.lower()


# ==========================================================================
# THE PACKAGED APP, END TO END, over real HTTP on :8848.
#
# Everything else in this suite talks to the app in-process through FastAPI's
# TestClient. That proves the handlers are right; it does NOT prove the thing the
# user actually launched is serving them. This does: real socket, real process,
# real config, real STT/TTS wiring.
# ==========================================================================
@pytest.fixture(scope="module")
def core():
    """The RUNNING core. Skips (never fails, never starts one) if it isn't up —
    this test drives the app the user already has open; it must not spawn a second
    one on the same port."""
    try:
        r = requests.get(f"{BASE}/health", timeout=3)
        r.raise_for_status()
    except Exception as e:
        pytest.skip(f"no Claw core running on {BASE} ({e}). Start it: ./scripts/claw.sh")
    return BASE


def test_health(core):
    """Costs nothing. If this fails, the app the user launched is not serving."""
    body = requests.get(f"{core}/health", timeout=5).json()
    assert body["ok"] is True
    assert body["service"] == "claw-core"


def test_ask_over_real_http_returns_the_contract(core):
    """One real voice turn, end to end, through the real process. speak=false so the
    machine doesn't start talking in the middle of a test run."""
    r = requests.post(f"{core}/ask",
                      json={"text": "say the word pong", "speak": False},
                      timeout=180)
    assert r.status_code == 200, f"the packaged app 500'd: {r.text[:400]}"
    body = r.json()
    for key in CONTRACT:
        assert key in body, f"the packaged app dropped the {key!r} key: {body}"

    if _quota_dry(body):
        assert body["speak"].strip(), "out of quota is fine — SILENCE is not"
        pytest.skip("subscription is dry; the app degraded honestly, which is the contract")

    assert body["route"], body
    assert body["answer"].strip()
    assert body["speak"].strip()


def test_a_lane_extra_survives_the_real_round_trip(core):
    """The agent lane's whole promise is that it acks IMMEDIATELY with a job_id — no
    model call on the voice turn. So this one is CHEAP even at the weekly cap."""
    r = requests.post(f"{core}/ask",
                      json={"text": "what are my agents doing", "speak": False},
                      timeout=60)
    assert r.status_code == 200
    body = r.json()
    for key in CONTRACT:
        assert key in body
    assert body["route"] == "status", f"expected the status lane, got {body.get('route')!r}"
    assert "jobs" in body, "the status lane must return the job registry"
    assert isinstance(body["jobs"], list)


def test_the_read_only_endpoints_the_ui_paints_from(core):
    """Zero tokens. These are what the Electron front-end calls on first paint — if
    any of them 500s, the UI is blank before the user ever speaks."""
    for path, key in (("/skills", "skills"),
                      ("/agents", "agents"),
                      ("/integrations", "integrations"),
                      ("/jobs", "jobs"),
                      ("/audio/devices", "outputs"),
                      ("/speak/status", "speaking")):
        r = requests.get(f"{core}{path}", timeout=15)
        assert r.status_code == 200, f"GET {path} -> {r.status_code}: {r.text[:200]}"
        assert key in r.json(), f"GET {path} is missing the {key!r} key"


def test_the_packaged_app_does_not_leak_a_profile_secret_over_http(core):
    """
    The perimeter, checked against the REAL process with the REAL profile.

    Asks the app what it knows about the user and asserts the reply carries no value
    from a sensitive key in ~/.claw/profile.yaml. This is the one test that reads the
    user's actual secrets — it never prints them, and it asserts only absence.

    NB it must read the REAL ~/.claw/profile.yaml, not the suite's fake HOME. The
    running app on :8848 serves from the real one; a test that checked the fake one
    would be vacuous by construction and would keep on skipping even after the user
    finally saved their DOB — i.e. it would go quiet at exactly the moment it started
    to matter.
    """
    import yaml

    from core import profile_store as ps
    from tests.conftest import REAL_HOME

    real = REAL_HOME / ".claw" / "profile.yaml"
    if not real.exists():
        pytest.skip(f"no real profile at {real}")
    data = yaml.safe_load(real.read_text()) or {}
    fields = data.get("fields") or {}

    secrets = [str(v) for k, v in fields.items()
               if v and len(str(v)) >= 4 and ps.is_sensitive(k)]
    if not secrets:
        pytest.skip(
            "the real profile has no sensitive values filled in yet (dob/address/ctc "
            "are declared but blank) — nothing to leak. This test arms itself "
            "automatically as soon as one is saved.")

    r = requests.post(f"{core}/ask",
                      json={"text": "what do you know about me", "speak": False},
                      timeout=120)
    assert r.status_code == 200
    blob = r.text
    for value in secrets:
        assert value not in blob, (
            "the packaged app returned a SENSITIVE profile value over HTTP "
            "(value withheld from this message on purpose)")
