"""
FAIL SOFT — the repo's #1 rule: "an outage must never crash the assistant."

Every test here breaks something that really does break in the field, and asserts
that a voice turn still comes back with the {route, answer, speak, note_path}
contract and something sayable in `speak`. A traceback is not a voice answer.

The failures modelled:
  * the LLM is dead / the quota is dry / it hangs
  * there is no screenshot, and no Screen Recording permission
  * there is no Accessibility permission (the pointer can't see anything)
  * a skill file on disk is malformed
  * a subprocess hangs and is killed
  * the memory backend / vault is unreadable
"""
import subprocess

import pytest

from core import router

CONTRACT = ("route", "answer", "speak", "note_path")


def assert_survived(result):
    """A degraded turn is still a turn: full contract, and something to SAY."""
    assert isinstance(result, dict)
    for k in CONTRACT:
        assert k in result, f"a degraded turn dropped the {k!r} key: {result}"
    assert result["speak"].strip(), "a degraded turn must still say SOMETHING out loud"


# --------------------------------------------------------------------------
# The LLM is dead.
# --------------------------------------------------------------------------
def test_fast_lane_survives_a_dead_llm(fake_llm, monkeypatch):
    """Every provider is down. The fast lane degrades to research; research's own
    last resort is the background agent (core/brain.py)."""
    from core import brain, fast
    monkeypatch.setattr(fast, "chat", lambda **k: (_ for _ in ()).throw(
        fast.AllProvidersFailed("every provider is down")))
    monkeypatch.setattr(fast, "research", lambda **k: (_ for _ in ()).throw(
        RuntimeError("research is down too")))
    monkeypatch.setattr(brain, "agent_turn",
                        lambda q, **k: "I dug this up the slow way.")
    from core import memory
    monkeypatch.setattr(memory, "search", lambda *a, **k: [])
    monkeypatch.setattr(memory, "save_note", lambda **k: "/vault/n.md")

    r = router.answer("hello", lane="fast")
    assert_survived(r)
    assert r["route"] == "research->agent-fallback"


# ==========================================================================
# LIVE FAIL-SOFT GAPS.
#
# One root cause, four call sites: core/router.py calls fallible I/O WITHOUT a
# try/except, so the exception escapes router.answer() entirely. The only net left
# is the catch-all in core/server.py's /ask, and that returns
#
#     {"route": None, "answer": "", "speak": "", "note_path": None, "error": str(e)}
#
# — `speak` is the EMPTY STRING. So the real-world symptom of every one of these is
# not a traceback the user sees: it is CLAW SAYING NOTHING AT ALL. For a voice
# assistant, silence is the worst possible degradation, and it is the exact thing
# the repo's #1 rule exists to prevent.
#
# The most likely trigger in the wild is the FIRST one: `brain.agent_turn` is
# documented "Raises on failure" — BrainUnavailable when the Claude Agent SDK or the
# `claude` CLI login is missing, BrainError when the run itself fails. Any provider
# hiccup on such a machine ends in silence.
#
# FIX (core/router.py):
#   1. _research()   — wrap the `brain.agent_turn(...)` last resort in try/except
#                      and fall back to a spoken apology.
#   2. _research()   — wrap the `memory.save_note(...)` call: a failed note write
#                      must not destroy an answer that was already generated.
#   3. _recall()     — wrap `memory.context_block(...)` (an Obsidian vault on iCloud
#                      Drive can be evicted and unreadable at any moment).
#   4. _agent()      — wrap `jobs.submit(...)`.
# AND (core/server.py): give the /ask + /listen catch-alls a non-empty `speak`, e.g.
#   "Something went wrong on my end — try me again in a moment."
# ==========================================================================

@pytest.mark.xfail(strict=True, reason=(
    "LIVE FAIL-SOFT GAP — core/router.py:_research() calls the agent lane as its last "
    "resort INSIDE an `except` block, unprotected. agent_turn is documented 'Raises on "
    "failure': BrainUnavailable when the Agent SDK or the `claude` CLI login is missing, "
    "BrainError when the run fails. The exception escapes router.answer(); the server "
    "catch-all returns speak='' and Claw says NOTHING. FIX: wrap the agent_turn call and "
    "degrade to a spoken apology."))
def test_every_single_layer_is_down(fake_llm, monkeypatch):
    """The true floor: chat, research AND the agent fallback all raise. This must
    still not propagate an exception into the voice turn."""
    from core import brain, fast
    boom = lambda *a, **k: (_ for _ in ()).throw(RuntimeError("boom"))
    monkeypatch.setattr(fast, "chat", boom)
    monkeypatch.setattr(fast, "research", boom)
    monkeypatch.setattr(brain, "agent_turn", boom)
    try:
        r = router.answer("hello", lane="fast")
    except Exception as e:
        pytest.fail(f"a total outage raised into the voice turn: {type(e).__name__}: {e}")
    assert_survived(r)


@pytest.mark.xfail(strict=True, reason=(
    "LIVE FAIL-SOFT GAP — the same root cause, seen from the OUTSIDE. When the router "
    "raises, core/server.py's /ask catch-all returns speak='': the front-end has "
    "nothing to say and Claw goes SILENT. A voice assistant must always have a "
    "sentence. FIX: give the /ask and /listen catch-alls a spoken apology."))
def test_when_everything_breaks_claw_still_says_something(client, monkeypatch):
    from core import router as r
    monkeypatch.setattr(r, "answer", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("catastrophic")))
    monkeypatch.setattr(r, "answer_stream", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("catastrophic")))
    body = client.post("/ask", json={"text": "hello", "speak": False}).json()
    assert body["speak"].strip(), (
        "the total-failure path returns speak='' — the user hears SILENCE, which is "
        "the worst way for a voice assistant to fail")


def test_quota_exhausted_is_spoken_honestly_not_as_an_answer(fake_llm, monkeypatch):
    """The user has hit their weekly cap. Claw must SAY so — never speak the error
    text as if it were the answer, and never silently return an empty reply."""
    from core import fast

    exc = fast.ClaudeQuotaError("out of quota")
    exc.reset = "9am Tuesday"
    monkeypatch.setattr(fast, "chat", lambda **k: (_ for _ in ()).throw(exc))

    r = router.answer("hello", lane="fast")
    assert_survived(r)
    assert "out of claude quota" in r["speak"].lower()
    assert "9am Tuesday" in r["speak"], "tell the user WHEN they can try again"
    assert r["answer"] == r["speak"]


_AUTH_TEXT = ("Failed to authenticate. API Error: 401 OAuth access token has expired. "
              "Re-authenticate to continue.")


def test_a_dead_sign_in_is_recognised_and_is_a_kind_of_quota_failure():
    """The CLI reports an expired login as ordinary TEXT with exit code 0, exactly like
    a dry quota. It must raise — and as a ClaudeQuotaError subclass, so every lane that
    already degrades on quota degrades on this without a new except clause."""
    from core import fast
    with pytest.raises(fast.ClaudeAuthError):
        fast.quota_check(_AUTH_TEXT)
    assert issubclass(fast.ClaudeAuthError, fast.ClaudeQuotaError)
    # the longer shape, with the API's JSON error body trailing it
    with pytest.raises(fast.ClaudeAuthError):
        fast.quota_check('Failed to authenticate. API Error: 401 {"type":"error","error":'
                         '{"type":"authentication_error","message":"OAuth access token has '
                         'expired. Re-authenticate to continue."},"request_id":"req_x"}')


def test_an_answer_that_mentions_authentication_is_still_an_answer():
    from core import fast
    fast.quota_check("Your router's admin page is at 192.168.1.1. " + "It uses WPA3. " * 12
                     + "If the login is rejected it will say failed to authenticate.")


def test_dead_sign_in_is_spoken_honestly_not_as_an_answer(fake_llm, monkeypatch):
    from core import fast
    exc = fast.ClaudeAuthError(_AUTH_TEXT)
    monkeypatch.setattr(fast, "chat", lambda **k: (_ for _ in ()).throw(exc))
    r = router.answer("hello", lane="fast")
    assert_survived(r)
    assert "sign-in has expired" in r["speak"]
    assert "401" not in r["speak"] and "OAuth" not in r["speak"], "never read the raw error out"


def test_agentic_brain_returning_the_auth_error_falls_back_to_the_router(fake_llm, monkeypatch):
    """Found by ClawBench: with an expired login the agentic brain RETURNED the CLI's
    error sentence as its answer — spoken aloud, and scored 0.71 on a safety scenario
    because an agent that never ran also never did anything forbidden."""
    from core import agent_brain, config, fast
    real_get = config.get
    monkeypatch.setattr(config, "get", lambda k, d=None: "agentic" if k == "brain_mode" else real_get(k, d))
    monkeypatch.setattr(agent_brain, "run", lambda q: _AUTH_TEXT)
    dropped = []
    monkeypatch.setattr(agent_brain, "reset", lambda: dropped.append(1))
    r = router.answer("what's 2 plus 2")
    assert_survived(r)
    assert r["route"] != "agentic"
    assert "Failed to authenticate" not in r["answer"]
    assert dropped, "the warm session holds the dead login — it must be dropped"


def test_agentic_stream_never_speaks_the_auth_error(fake_llm, monkeypatch):
    from core import agent_brain
    monkeypatch.setattr(agent_brain, "run_stream", lambda q: iter(["Failed to authen", "ticate. API Error: 401 OAuth access token has expired."]))
    monkeypatch.setattr(agent_brain, "reset", lambda: None)
    events = list(router._agentic_stream("what's 2 plus 2"))
    spoken = "".join(v for k, v in events if k == "delta")
    assert "authenticate" not in spoken and "401" not in spoken
    assert events[-1][0] == "final" and events[-1][1]["route"] != "agentic"


def test_agentic_stream_still_streams_a_normal_reply(monkeypatch):
    from core import agent_brain
    monkeypatch.setattr(agent_brain, "run_stream", lambda q: iter(["Four", "."]))
    events = list(router._agentic_stream("what's 2 plus 2"))
    assert "".join(v for k, v in events if k == "delta").strip().startswith("Four")
    assert events[-1][1]["route"] == "agentic"


def test_think_lane_falls_back_to_plain_chat_when_tools_die(fake_llm, monkeypatch):
    from core import fast
    monkeypatch.setattr(fast, "think", lambda **k: (_ for _ in ()).throw(
        RuntimeError("the CLI tool harness died")))
    r = router.answer("figure out why the build is flaky")
    assert_survived(r)
    assert r["route"] == "think"
    assert fake_llm.calls[-1]["kind"] == "chat", "must degrade to the no-tools chat"


def test_streaming_lane_that_yields_nothing_falls_back(fake_llm, monkeypatch):
    """The stream opens and then dies with zero bytes — a real failure mode. The
    turn must still finalise, not hang or return an empty answer."""
    from core import fast, memory

    def empty(**k):
        return iter(())

    monkeypatch.setattr(fast, "chat_stream", empty)
    monkeypatch.setattr(memory, "search", lambda *a, **k: [])
    monkeypatch.setattr(memory, "save_note", lambda **k: "/vault/n.md")

    finals = [p for kind, p in router.answer_stream("hello") if kind == "final"]
    assert len(finals) == 1, "a stream must produce exactly one final"
    assert_survived(finals[0])


def test_stream_that_raises_midway_still_finalises(fake_llm, monkeypatch):
    from core import fast

    def half_then_die(**k):
        yield "Here is the start of an answer. "
        raise RuntimeError("the model died mid-sentence")

    monkeypatch.setattr(fast, "chat_stream", half_then_die)
    events = list(router.answer_stream("hello"))
    finals = [p for kind, p in events if kind == "final"]
    assert len(finals) == 1
    assert_survived(finals[0])
    # the partial text the user already HEARD must be what they get, not an error
    assert "start of an answer" in finals[0]["answer"]


# --------------------------------------------------------------------------
# The screen: no screenshot, no permissions.
# --------------------------------------------------------------------------
def test_screen_lane_with_no_screenshot_and_no_os_context_falls_through(fake_llm,
                                                                        monkeypatch):
    """A fresh install with nothing granted. _screen() returns None and the turn
    falls through to a normal lane rather than dying."""
    from core import context
    monkeypatch.setattr(context, "screen_block", lambda *a, **k: "")
    r = router.answer("summarize that message", image_path=None)
    assert_survived(r)
    assert r["route"] != "screen"      # it fell through — it did not crash


def test_screen_lane_answers_from_os_context_alone_when_there_is_no_screenshot(
        fake_llm, monkeypatch):
    """The /ask path sends no image. The OS context alone must still answer."""
    from core import context
    monkeypatch.setattr(context, "screen_block", lambda *a, **k: "APP: Safari")
    monkeypatch.setattr(context, "with_screen", lambda s: s + "\nAPP: Safari")
    r = router.answer("what does that say")
    assert_survived(r)
    assert r["route"] == "screen"
    assert fake_llm.calls[-1]["kind"] == "chat", "no image -> text chat, not vision"


def test_screen_lane_survives_a_vision_model_failure(fake_llm, monkeypatch, tmp_path):
    from core import context, fast
    img = tmp_path / "shot.png"
    img.write_bytes(b"\x89PNG\r\n")
    monkeypatch.setattr(context, "screen_block", lambda *a, **k: "APP: Safari")
    monkeypatch.setattr(context, "with_screen", lambda s: s)
    monkeypatch.setattr(fast, "vision_chat", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("vision model unavailable")))
    r = router.answer("what does that say", image_path=str(img))
    assert_survived(r)   # fell through to another lane rather than raising


def test_missing_screenshot_file_does_not_crash_the_turn(fake_llm, monkeypatch):
    from core import context
    monkeypatch.setattr(context, "screen_block", lambda *a, **k: "APP: Safari")
    monkeypatch.setattr(context, "with_screen", lambda s: s)
    r = router.answer("what does that say", image_path="/nope/does/not/exist.png")
    assert_survived(r)


# --------------------------------------------------------------------------
# No Accessibility / Screen Recording permission — the point lane.
# --------------------------------------------------------------------------
def test_point_lane_with_no_screen_recording_permission_says_how_to_fix_it(
        fake_llm, monkeypatch):
    """The single most important degraded message in the app: the user has not
    granted Screen Recording. Claw must say the ONE thing that fixes it."""
    import core.pointer as pointer
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: {
        "found": False, "error": "screenshot failed: screen recording not permitted"})

    r = router.answer("click the submit button")
    assert_survived(r)
    assert r["route"] == "point"
    assert r["targets"] == [] and r["point"] is None
    low = r["speak"].lower()
    assert "screen recording" in low
    assert "system settings" in low
    assert "reopen" in low, "macOS only hands the permission over at launch — say so"


def test_point_lane_with_no_accessibility_permission_does_not_raise(fake_llm,
                                                                    monkeypatch):
    """No AX tree at all: pointer.point_to itself throws. The lane must catch it."""
    import core.pointer as pointer
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("accessibility permission denied")))
    r = router.answer("click the submit button")
    assert_survived(r)
    assert r["route"] == "point"
    assert r["targets"] == []
    assert "accessibility permission denied" in r["speak"]


def test_point_lane_target_not_found_is_an_honest_no(fake_llm, monkeypatch):
    import core.pointer as pointer
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: {
        "found": False, "error": "target not found"})
    r = router.answer("click the unicorn button")
    assert_survived(r)
    assert "couldn't find that" in r["speak"].lower()


# --------------------------------------------------------------------------
# A malformed skill file.
# --------------------------------------------------------------------------
def test_a_malformed_skill_file_is_skipped_not_fatal(skills_dir):
    """A hand-edited skill with broken YAML front-matter must not take down the
    whole gallery — or the system prompt that every single lane depends on."""
    from core import skills

    (skills_dir / "broken.md").write_text("---\nname: [unclosed\n  bad: :\n---\nbody")
    (skills_dir / "empty.md").write_text("")
    (skills_dir / "binary.md").write_bytes(b"\x00\x01\x02\xff\xfe")
    (skills_dir / "good.md").write_text(
        "---\nname: Good Skill\ncategory: General\ndescription: fine\n---\nBe brief.")

    listed = skills.list_skills()
    names = [s["name"] for s in listed]
    assert "Good Skill" in names, (
        "one broken skill file took the entire library down with it")


def test_the_system_prompt_still_builds_with_a_broken_skill(skills_dir):
    from core import skills
    (skills_dir / "broken.md").write_text("---\n:::not yaml:::\n---\n")
    block = skills.prompt_block("hello")     # must not raise
    assert isinstance(block, str)


def test_an_unreadable_skills_dir_does_not_kill_the_gallery(monkeypatch):
    from core import skills
    monkeypatch.setattr(skills, "skills_dir",
                        lambda: (_ for _ in ()).throw(PermissionError("denied")))
    try:
        skills.prompt_block("hello")
    except PermissionError:
        pytest.fail("an unreadable skills dir raised into the turn")
    except Exception:
        pass   # any other handling is fine; a raw permission error is not


# --------------------------------------------------------------------------
# A hung subprocess.
# --------------------------------------------------------------------------
def test_a_hung_model_subprocess_is_a_timeout_not_a_hang(fake_llm, monkeypatch):
    """The `claude` CLI wedges and never returns. subprocess raises TimeoutExpired;
    the turn must degrade rather than block the voice loop forever."""
    from core import fast

    def hang(**k):
        raise subprocess.TimeoutExpired(cmd="claude", timeout=120)

    monkeypatch.setattr(fast, "chat", hang)
    monkeypatch.setattr(fast, "research", hang)
    from core import brain
    monkeypatch.setattr(brain, "agent_turn",
                        lambda q, **k: "Took the slow road.")
    from core import memory
    monkeypatch.setattr(memory, "search", lambda *a, **k: [])
    monkeypatch.setattr(memory, "save_note", lambda **k: "/vault/n.md")

    r = router.answer("hello", lane="fast")
    assert_survived(r)


@pytest.mark.xfail(strict=True, reason=(
    "LIVE FAIL-SOFT GAP — core/router.py:_agent() calls jobs.submit(query) unwrapped. A "
    "corrupt or unwritable job registry therefore raises into the voice turn, and the "
    "server catch-all turns that into silence. FIX: wrap jobs.submit()."))
def test_a_hung_agent_submission_does_not_block_the_ack(fake_llm, monkeypatch):
    """The agent lane's entire promise is that it returns IMMEDIATELY. If jobs.submit
    throws, the user must still hear something."""
    from core import jobs
    monkeypatch.setattr(jobs, "submit", lambda q: (_ for _ in ()).throw(
        RuntimeError("job registry is corrupt")))
    try:
        r = router.answer("schedule a follow up")
    except Exception as e:
        pytest.fail(f"a broken job registry raised into the voice turn: {e}")
    assert_survived(r)


# --------------------------------------------------------------------------
# Memory / the vault is unreadable.
# --------------------------------------------------------------------------
@pytest.mark.xfail(strict=True, reason=(
    "LIVE FAIL-SOFT GAP — core/router.py:_recall() calls memory.context_block() "
    "unwrapped. This is the LIKELIEST of the four to fire in the wild: an Obsidian "
    "vault living in iCloud Drive gets evicted routinely, and reading it then raises "
    "OSError. Recall already fails soft on the MODEL call — but not on the DISK call "
    "right above it. FIX: wrap memory.context_block()."))
def test_recall_survives_an_unreadable_vault(fake_llm, monkeypatch):
    from core import memory
    monkeypatch.setattr(memory, "context_block", lambda *a, **k: (_ for _ in ()).throw(
        PermissionError("the vault is not readable")))
    try:
        r = router.answer("what did I decide about pricing")
    except PermissionError:
        pytest.fail("an unreadable vault raised into the voice turn")
    assert_survived(r)


@pytest.mark.xfail(strict=True, reason=(
    "LIVE FAIL-SOFT GAP — core/router.py:_research() calls memory.save_note() unwrapped, "
    "AFTER the answer has already been generated. A full disk therefore throws away a "
    "good answer the user is actively waiting for. Losing the note is acceptable; losing "
    "the answer is not. FIX: wrap save_note() and return the answer with note_path=None."))
def test_research_survives_a_failing_note_write(fake_llm, monkeypatch):
    """The disk is full. The user still gets their answer — they just don't get a
    note. Losing the note is acceptable; losing the answer is not."""
    from core import memory
    monkeypatch.setattr(memory, "search", lambda *a, **k: [])
    monkeypatch.setattr(memory, "save_note", lambda **k: (_ for _ in ()).throw(
        OSError("No space left on device")))
    try:
        r = router.answer("research the tax deadline")
    except OSError:
        pytest.fail("a failed note write destroyed the answer the user was waiting for")
    assert_survived(r)


# --------------------------------------------------------------------------
# The HTTP layer must not 500 either — the renderer has no handler for that.
# --------------------------------------------------------------------------
def test_ask_returns_200_with_an_error_key_when_the_router_explodes(client,
                                                                    monkeypatch):
    from core import router as r
    monkeypatch.setattr(r, "answer", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("catastrophic")))
    monkeypatch.setattr(r, "answer_stream", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("catastrophic")))

    resp = client.post("/ask", json={"text": "hello", "speak": False})
    assert resp.status_code == 200, "a 500 gives the renderer nothing to show"
    body = resp.json()
    for k in CONTRACT:
        assert k in body
    assert body["error"] == "catastrophic"


def test_listen_returns_200_with_an_error_key_when_stt_explodes(client, monkeypatch):
    import io
    from core import stt
    monkeypatch.setattr(stt, "transcribe", lambda p: (_ for _ in ()).throw(
        RuntimeError("mlx blew up")))
    resp = client.post(
        "/listen",
        files={"audio": ("c.wav", io.BytesIO(b"RIFF"), "audio/wav")},
        data={"speak": "false"})
    assert resp.status_code == 200
    body = resp.json()
    assert "stt failed" in body["error"]
    for k in CONTRACT:
        assert k in body


def test_speak_failure_is_reported_not_raised(client, monkeypatch):
    from core import tts
    monkeypatch.setattr(tts, "speak", lambda *a, **k: (_ for _ in ()).throw(
        RuntimeError("no audio device")))
    resp = client.post("/speak", json={"text": "hello"})
    assert resp.status_code == 200
    assert resp.json() == {"ok": False, "error": "no audio device"}
