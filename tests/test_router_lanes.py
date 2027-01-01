"""
Lane behaviour + the response contract.

EVERY lane must return {route, answer, speak, note_path}. The Electron front-end
destructures those four keys unconditionally; a lane that omits one is a crash in
the renderer, not a Python traceback anyone would see.

Lane extras are contractual too: `targets`+`point` (point/guide), `job_id` (agent).
"""
import pytest

from core import router

CONTRACT = ("route", "answer", "speak", "note_path")


def assert_contract(result):
    assert isinstance(result, dict), result
    for key in CONTRACT:
        assert key in result, f"lane result is missing the {key!r} key: {result}"
    assert isinstance(result["route"], str) and result["route"]
    assert isinstance(result["speak"], str)


# --------------------------------------------------------------------------
# The four-key contract, every lane.
# --------------------------------------------------------------------------
def test_fast_lane_contract(fake_llm):
    r = router.answer("hello there", lane="fast")
    assert_contract(r)
    assert r["route"] == "fast"
    # The SUMMARY: line is SCAFFOLDING — stripped from what the user sees, kept as
    # what Claw says. This assertion used to be `r["answer"] == fake_llm.reply`,
    # i.e. it pinned the leak in place as if it were the contract.
    assert "SUMMARY" not in r["answer"]
    assert r["answer"] == "An answer."
    assert r["speak"] == "An answer."          # the SUMMARY: line, not the body


def test_research_lane_contract(fake_llm, monkeypatch):
    from core import memory
    monkeypatch.setattr(memory, "search", lambda *a, **k: [])
    monkeypatch.setattr(memory, "save_note", lambda **k: "/tmp/note.md")
    r = router.answer("research the latest on rust async", save=True)
    assert_contract(r)
    assert r["route"] == "research"
    assert r["note_path"] == "/tmp/note.md"


def test_capture_lane_contract(fake_llm, monkeypatch):
    from core import memory
    monkeypatch.setattr(memory, "capture_fact", lambda fact: f"/vault/{fact[:5]}.md")
    r = router.answer("remember that my flight is at 6pm")
    assert_contract(r)
    assert r["route"] == "capture"
    # the trigger phrase is STRIPPED — we store the fact, not the command
    assert r["answer"] == "Saved: my flight is at 6pm"
    assert r["note_path"] is not None


@pytest.mark.xfail(strict=True, reason=(
    "LIVE BUG (core/router.py:_CAPTURE_STRIP). The strip regex ends in `\\s+`, so it "
    "only matches a trigger FOLLOWED BY MORE TEXT. A bare 'remember that' is therefore "
    "never stripped, `fact` is never empty, and the `if not fact:` -> 'What should I "
    "remember?' guard is DEAD CODE — unreachable for every capture trigger. Claw instead "
    "files a vault note whose body is the literal phrase 'remember that'. "
    "FIX: make the trailing whitespace optional — `)\\s*` instead of `)\\s+`."))
def test_capture_with_nothing_to_capture_asks_instead_of_saving(fake_llm, monkeypatch):
    from core import memory
    called = []
    monkeypatch.setattr(memory, "capture_fact", lambda f: called.append(f))
    r = router.answer("remember that")
    assert_contract(r)
    assert not called, "an empty fact must not be written to the vault"
    assert "what should i remember" in r["speak"].lower()


def test_recall_lane_contract(fake_llm, monkeypatch):
    from core import memory
    monkeypatch.setattr(memory, "context_block",
                        lambda q, limit=5: ("=== note ===\nPricing is usage-based.",
                                            ["Pricing"]))
    r = router.answer("what did I decide about pricing")
    assert_contract(r)
    assert r["route"] == "recall"
    assert r["sources"] == ["Pricing"]


def test_recall_with_no_source_at_all_says_so_and_does_not_ask_the_model(
        fake_llm, monkeypatch):
    """No notes, no conversation, AND no profile — so there is nothing to ground an
    answer in. Calling the model here is exactly how a lane invents an answer it has
    no source for."""
    from core import memory, profile
    monkeypatch.setattr(memory, "context_block", lambda q, limit=5: ("", []))
    monkeypatch.setattr(profile, "exists", lambda: False)
    r = router.answer("what did I decide about pricing")
    assert_contract(r)
    assert r["route"] == "recall"
    assert "don't have anything" in r["answer"].lower()
    assert fake_llm.calls == [], (
        "recall with NO source must NOT call the model — that is exactly how a "
        "lane invents an answer it has no source for")


def test_recall_with_no_notes_still_answers_from_the_profile(fake_llm, monkeypatch):
    """REGRESSION. "No notes" is not "no source".

    The bail used to fire on notes alone, which made the MEMORY lane the one lane
    that could not see memory: it returned before building the prompt, so it never
    received the always-on profile every other lane gets. "What did I study at
    university?" matches no note — and the answer is sitting in USER.md.
    """
    from core import memory, profile
    monkeypatch.setattr(memory, "context_block", lambda q, limit=5: ("", []))
    monkeypatch.setattr(profile, "exists", lambda: True)
    r = router.answer("what did I study at university")
    assert_contract(r)
    assert r["route"] == "recall"
    assert fake_llm.calls, (
        "with a profile on disk the recall lane MUST reach the model — the profile "
        "is the source, and refusing here is a false 'I don't know'")


def test_status_lane_contract(fake_llm, monkeypatch):
    from core import jobs
    monkeypatch.setattr(jobs, "status_summary", lambda: "Nothing running.")
    monkeypatch.setattr(jobs, "list_jobs", lambda: [])
    r = router.answer("what are my agents doing")
    assert_contract(r)
    assert r["route"] == "status"
    assert r["jobs"] == []


def test_agent_lane_returns_job_id_and_does_not_block(fake_llm, monkeypatch):
    from core import jobs
    monkeypatch.setattr(jobs, "submit", lambda q: "job-123")
    r = router.answer("schedule a follow up for Friday")
    assert_contract(r)
    assert r["route"] == "agent"
    assert r["job_id"] == "job-123", "the agent lane's whole contract is the job id"


def test_think_lane_contract(fake_llm):
    r = router.answer("figure out why the build is flaky")
    assert_contract(r)
    assert r["route"] == "think"
    assert fake_llm.calls[0]["kind"] == "think"   # tools lane, not the one-shot lane


def test_screen_lane_contract(fake_llm, monkeypatch):
    from core import context
    monkeypatch.setattr(context, "screen_block", lambda *a, **k: "APP: Mail")
    monkeypatch.setattr(context, "with_screen", lambda s: s + "\nAPP: Mail")
    r = router.answer("summarize that message")
    assert_contract(r)
    assert r["route"] == "screen"


# --------------------------------------------------------------------------
# point lane: targets + point back-compat contract
# --------------------------------------------------------------------------
def _fake_pointer(monkeypatch, result):
    import core.pointer as pointer
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: result)
    return pointer


def test_point_lane_returns_targets_and_backcompat_point(fake_llm, monkeypatch):
    _fake_pointer(monkeypatch, {
        "found": True, "action": "click", "label": "Submit",
        "x": 100, "y": 200, "w": 80, "h": 30, "kind": "ax",
    })
    r = router.answer("click the submit button")
    assert_contract(r)
    assert r["route"] == "point"
    assert r["targets"] == [{"x": 100, "y": 200, "w": 80, "h": 30,
                             "label": "Submit", "kind": "ax"}]
    # back-compat: `point` is always the FIRST target's x/y
    assert r["point"] == {"x": 100, "y": 200}
    assert r["target"]["action"] == "click"


def test_point_lane_not_found_still_honours_the_contract(fake_llm, monkeypatch):
    _fake_pointer(monkeypatch, {"found": False, "error": "target not found"})
    r = router.answer("click the submit button")
    assert_contract(r)
    assert r["targets"] == []
    assert r["point"] is None, "clients read point unconditionally — it must be None, absent"
    assert "couldn't find that" in r["speak"].lower()


def test_type_in_extracts_the_text_and_the_field(fake_llm, monkeypatch):
    import core.pointer as pointer
    seen = {}

    def fake(instruction, image_path=None, click=False, double=False, type_text=None):
        seen.update(instruction=instruction, click=click, type_text=type_text)
        return {"found": True, "action": "click+type", "label": "Email",
                "x": 5, "y": 6, "kind": "ax"}

    monkeypatch.setattr(pointer, "point_to", fake)
    r = router.answer("type my email into the login field")
    assert_contract(r)
    assert seen["type_text"] == "my email"
    assert seen["instruction"] == "the login field"
    assert seen["click"] is True
    assert "typed that in" in r["speak"]


# ==========================================================================
# REGRESSION — the save-precedence bug.
#
#   want_save = save if save is not None else bool(...) or True
#
# `X if C else Y or True` parses as `X if C else (Y or True)`, so the else-branch
# was ALWAYS True: every research query wrote a vault note, whether or not the
# user asked for one. save=False was the only thing that could stop it.
# ==========================================================================
class TestRegressionSavePrecedence:

    @pytest.fixture(autouse=True)
    def _mem(self, monkeypatch):
        from core import memory
        self.saved = []
        monkeypatch.setattr(memory, "search", lambda *a, **k: [])
        monkeypatch.setattr(memory, "save_note",
                            lambda **k: (self.saved.append(k), "/vault/n.md")[1])

    def test_no_save_intent_and_no_flag_does_NOT_write_a_note(self, fake_llm):
        """The bug: this wrote a note every single time."""
        r = router.answer("what is a bloom filter")     # research lane, no save intent
        assert r["route"] == "research"
        assert self.saved == [], (
            "a research query with no save intent wrote a vault note anyway — this is "
            "the `... else bool(...) or True` precedence bug, which is ALWAYS True.")
        assert r["note_path"] is None

    def test_explicit_save_intent_DOES_write_a_note(self, fake_llm):
        # "research" is itself a _SAVE_INTENT verb — this is the positive control
        # that proves the fix above didn't just disable saving altogether.
        r = router.answer("research the tax deadline")
        assert r["route"] == "research"
        assert self.saved, "an explicit save intent must still persist the note"
        assert r["note_path"] == "/vault/n.md"

    def test_save_true_overrides_absent_intent(self, fake_llm):
        router.answer("what is a bloom filter", save=True)
        assert self.saved

    def test_save_false_overrides_present_intent(self, fake_llm):
        router.answer("research the tax deadline", save=False)
        assert self.saved == [], "save=False must beat a save phrase in the text"

    @pytest.mark.xfail(strict=True, reason=(
        "LIVE BUG — two regexes in core/router.py directly contradict each other. "
        "`_SAVE_INTENT` lists 'save this' as a phrase that makes the RESEARCH lane "
        "persist a note. But 'save this' is also a `capture_triggers` entry, and "
        "classify() checks capture BEFORE research — so 'research X and save this' "
        "classifies as `capture` and can NEVER reach the research lane. The user asks "
        "for research and gets no research at all: the vault receives a note whose body "
        "is their own command, verbatim. The 'save this' arm of _SAVE_INTENT is "
        "unreachable dead code. FIX: in classify(), skip the capture lane when the "
        "utterance also carries a research/agent trigger, or drop 'save this' from "
        "capture_triggers in config.yaml."))
    def test_research_and_save_this_reaches_research_not_capture(self, fake_llm):
        r = router.answer("research the tax deadline and save this")
        assert r["route"] == "research", (
            f"routed to {r['route']!r} — the user asked for research and got none")
        assert self.saved


class TestRegressionScreenTriggerSubstring:
    """
    LIVE BUG — the same class as the "click home" bug, in a different trigger list.

    `_wants_screen()` does a BARE SUBSTRING match over `screen_triggers`, which
    contains "here" and "this". "here" is a substring of "t-here" and "w-here", so
    ordinary conversation gets diverted into the screen lane: "hello there",
    "is anyone there", "where should I start" all take a screenshot and ask the
    model about the user's screen.

    FIX: match on word boundaries — `re.search(rf"\\b{re.escape(t)}\\b", low)` —
    instead of `t in low`.
    """

    @pytest.mark.parametrize("query", ["hello there", "is anyone there"])
    @pytest.mark.xfail(strict=True, reason=(
        "screen_triggers are substring-matched, so 'here' matches inside 'there'"))
    def test_ordinary_conversation_is_not_a_screen_question(self, query):
        assert not router._wants_screen(query), (
            f"{query!r} was treated as a question about the screen because the trigger "
            f"'here' is a substring of 'there'")

    def test_a_real_screen_question_still_wants_the_screen(self):
        """Positive control — the fix must not break the lane it protects."""
        assert router._wants_screen("what's on my screen")
        assert router._wants_screen("explain this error")


# --------------------------------------------------------------------------
# _split_summary — what actually gets SPOKEN. A regression here means Claw reads
# a 2000-word essay out loud.
# --------------------------------------------------------------------------
class TestSplitSummary:

    def test_summary_line_wins(self):
        body, speak = router._split_summary("Long body here.\nSUMMARY: The point.")
        assert speak == "The point."
        assert "SUMMARY" not in body

    def test_short_text_is_spoken_whole(self):
        body, speak = router._split_summary("Yes.")
        assert speak == "Yes."

    def test_long_text_without_summary_is_trimmed_to_two_sentences(self):
        text = "One. Two. Three. " + ("filler " * 100)
        body, speak = router._split_summary(text)
        assert speak == "One. Two."
        assert len(speak) < len(text)


# ── REGRESSION: SUMMARY: shipped in the visible answer ───────────────────────
# SUMMARY: is scaffolding — an instruction to the model so the SPOKEN reply can be
# a one-liner while the written one stays whole. Every lane split it correctly for
# `speak` and then handed back the UNSPLIT text as `answer`:
#
#     {"answer": full, "speak": _split_summary(full)[1]}
#
# so it shipped in every written reply, and on the streaming path Claw READ IT OUT
# LOUD: "...clicking the capture button. SUMMARY: Clicking the capture button."
# The user reported it three times.

def test_the_visible_answer_never_carries_the_summary_scaffolding(fake_llm):
    fake_llm.reply = "Here is the real answer.\n\nSUMMARY: The short version."
    r = router.answer("what is a good position size")
    assert_contract(r)
    assert "SUMMARY" not in r["answer"], (
        "SUMMARY: is scaffolding, not part of the answer — it must never be shown "
        "to the user, and on the streaming path it gets SPOKEN")
    assert r["answer"].strip() == "Here is the real answer."
    # ...and the spoken line is still the one-liner the scaffolding exists to give us
    assert r["speak"].strip() == "The short version."


# ── the type-here lane: deterministic keystrokes, never a narration ──────────
# "type my email" used to fall to the fast lane, where a language model can only
# emit WORDS — so it announced "typing your email now" and typed NOTHING, and
# lifted the wrong address out of ambient context. The type lane sends the actual
# keystrokes from the keyed profile, with no model in the loop.

def test_type_here_lane_fires_the_real_keystrokes_from_the_profile(monkeypatch):
    from core import pointer, profile_store
    typed = {}
    monkeypatch.setattr(pointer, "type_value",
                        lambda text, sensitive=False: typed.update(text=text, sensitive=sensitive) or True)
    monkeypatch.setattr(profile_store, "has", lambda k: k == "email")
    monkeypatch.setattr(profile_store, "get", lambda k: "abhijeeeth@gmail.com" if k == "email" else "")
    monkeypatch.setattr(profile_store, "is_sensitive", lambda k, store=None: False)
    r = router.answer("type my email")
    assert_contract(r)
    assert r["route"] == "type"
    assert typed["text"] == "abhijeeeth@gmail.com"     # the ACTUAL keystrokes fired
    assert "abhijeeeth@gmail.com" in r["answer"]


def test_type_here_lane_is_deterministic_and_never_asks_a_model(monkeypatch, fake_llm):
    from core import pointer, profile_store
    monkeypatch.setattr(pointer, "type_value", lambda *a, **k: True)
    monkeypatch.setattr(profile_store, "has", lambda k: True)
    monkeypatch.setattr(profile_store, "get", lambda k: "x@y.com")
    monkeypatch.setattr(profile_store, "is_sensitive", lambda k, store=None: False)
    fake_llm.reply = "I AM NARRATING THAT I TYPED YOUR EMAIL"
    r = router.answer("type my email")
    assert r["route"] == "type"
    assert "NARRATING" not in r["answer"]
    assert not fake_llm.calls, "the type lane must not consult a model"


def test_type_here_lane_types_only_explicitly_dictated_literals(monkeypatch):
    # A bare "type X" command is NOT typed verbatim (that dumped the command sentence
    # into the compose box). Exact text must be dictated: "type the following: …".
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    r = router.answer("type the following: hello world", lane="type")
    assert r["route"] == "type"
    assert typed["text"] == "hello world"


def test_type_here_lane_refuses_to_type_a_command_verbatim(monkeypatch):
    from core import pointer, screen
    monkeypatch.setattr(screen, "active_app", lambda: "Safari")   # not an editor
    monkeypatch.setattr(pointer, "type_value",
                        lambda *a, **k: pytest.fail("a mis-heard command must not be typed"))
    r = router.answer("type go to the next page and click submit", lane="type")
    assert r["route"] == "type"
    assert "verbatim" in r["answer"].lower()


def test_type_in_an_editor_writes_composed_code_into_focus(monkeypatch, fake_llm):
    # "type the answer of finding palindrome in Python" in Cursor: the "in Python" the
    # parser split off as a target is content; the editor is already focused. Compose
    # and type into focus — no locate, no click, no screenshot needed.
    from core import pointer, screen
    monkeypatch.setattr(screen, "active_app", lambda: "Cursor")
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: pytest.fail("must not locate/click in an editor"))
    fake_llm.reply = "def is_palindrome(s):\n    return s == s[::-1]"
    r = router.answer("type the answer of finding palindrome in Python")
    assert r["route"] == "point"
    assert typed["text"].startswith("def is_palindrome")


def test_type_a_description_in_an_editor_composes_via_type_lane(monkeypatch, fake_llm):
    # no "in/into", so this reaches the type lane — in an editor it composes instead
    # of refusing as a mis-heard command.
    from core import pointer, screen
    monkeypatch.setattr(screen, "active_app", lambda: "Cursor")
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    fake_llm.reply = "def is_palindrome(s): return s == s[::-1]"
    r = router.answer("type the palindrome solution")
    assert r["route"] == "type"
    assert typed["text"].startswith("def is_palindrome")


def test_type_lane_composes_a_draft_and_types_the_content_not_the_command(monkeypatch, fake_llm):
    # "type a draft to a hiring manager" must COMPOSE and type the message — the bug
    # was that the command sentence itself got typed into the field.
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    fake_llm.reply = "Hi, I'd love to learn about open engineering roles at your company."
    r = router.answer("type a draft email to a hiring manager", lane="type")
    assert r["route"] == "type"
    assert typed["text"] == "Hi, I'd love to learn about open engineering roles at your company."
    assert "draft" not in typed["text"].lower()          # the command word never lands


def test_type_lane_reuses_the_draft_it_already_wrote(monkeypatch):
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    history = [
        {"role": "user", "content": "draft a reply to Kunal"},
        {"role": "assistant", "content": "Hi Kunal, we're unable to see the project in "
         "our dashboard. Could you check access on your end? Happy to hop on a call."},
    ]
    r = router.answer("type the draft that we just thought of", lane="type", history=history)
    assert r["route"] == "type"
    assert typed["text"].startswith("Hi Kunal, we're unable to see the project")


def test_visible_strips_a_leaked_escalation_sentinel(fake_llm):
    # NEED_TOOLS buried mid-reply (escalation didn't fire) must not reach the user.
    fake_llm.reply = "Let me click it. NEED_TOOLS: click the Compose button in Gmail"
    r = router.answer("I guess you only pointed at it")
    assert "NEED_TOOLS" not in r["answer"]
    assert r["answer"].strip() == "Let me click it."


def test_type_here_lane_refuses_a_blank_profile_field(monkeypatch):
    from core import pointer, profile_store
    monkeypatch.setattr(pointer, "type_value",
                        lambda *a, **k: pytest.fail("must not type when the field is blank"))
    monkeypatch.setattr(profile_store, "has", lambda k: False)
    r = router.answer("type my pan")
    assert r["route"] == "type"
    assert "don't have" in r["answer"].lower()


def test_type_here_lane_never_echoes_a_sensitive_value(monkeypatch):
    from core import pointer, profile_store
    seen = {}
    monkeypatch.setattr(pointer, "type_value",
                        lambda text, sensitive=False: seen.update(text=text, sensitive=sensitive) or True)
    monkeypatch.setattr(profile_store, "has", lambda k: True)
    monkeypatch.setattr(profile_store, "get", lambda k: "ABCDE1234F")
    monkeypatch.setattr(profile_store, "is_sensitive", lambda k, store=None: True)
    r = router.answer("type my pan")
    assert seen["sensitive"] is True                   # in-process CGEvents only, never argv
    assert "ABCDE1234F" not in r["answer"]             # and never read back to the user


# ── SUMMARY: must not leak on the STREAMING path either ──────────────────────
# The visible-answer fix stripped SUMMARY: from the final dict, but the streaming
# deltas were still yielded RAW — so the companion spoke the scaffolding live,
# even split across deltas ("...done. SUMM" + "ARY: ...").

def test_summary_gate_hides_the_marker_even_when_split_across_deltas():
    g = router._SummaryGate()
    out = "".join(g.feed(d) for d in ["The real ", "answer here. SUMM", "ARY: short bit"])
    out += g.flush()
    assert "SUMM" not in out and "SUMMARY" not in out
    assert out.strip() == "The real answer here."


def test_streaming_deltas_never_carry_the_summary_scaffolding(fake_llm):
    fake_llm.reply = "Here is the streamed answer.\nSUMMARY: the short version."
    deltas = [payload for kind, payload in router.answer_stream("tell me something") if kind == "delta"]
    assert deltas, "the fast lane should have streamed something"
    assert all("SUMMARY" not in d for d in deltas), deltas
    assert "SUMMARY" not in "".join(deltas)


def test_type_it_after_a_draft_types_that_draft(monkeypatch):
    # The transcript: Claw drafted an email, he said "just type it" — and it must
    # type the DRAFT, not go hunting for a profile field.
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    history = [
        {"role": "user", "content": "draft an intro email for a founding engineer role"},
        {"role": "assistant", "content": "Hi, I'm Abhijeeth, a full-stack engineer who "
         "ships fast and owns things end to end. I'd love to talk about the Founding "
         "Engineer role and how I can help in the 0-to-1 phase."},
    ]
    r = router.answer("can you just type it", lane="type", history=history)
    assert r["route"] == "type"
    assert typed["text"].startswith("Hi, I'm Abhijeeth")


def test_start_typing_reuses_the_draft_too(monkeypatch):
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    history = [{"role": "assistant", "content": "Dear hiring team, I'm writing to express "
               "my interest in the role. I bring hands-on experience across the stack."}]
    r = router.answer("just start typing", lane="type", history=history)
    assert r["route"] == "type"
    assert typed["text"].startswith("Dear hiring team")


# ── point lane: "type the solution into the empty file" ──────────────────────
# The log proved two bugs at once: it typed the literal word "solution" (parsed
# from the command) and vision aimed at the tab bar (400,39). The file is already
# focused, so there is nothing to locate — resolve the reference to real content
# and type into focus.

def test_type_solution_into_the_file_types_composed_content_not_the_word(monkeypatch, fake_llm):
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    # if it tried to LOCATE/click anything, that's the bug — fail loudly
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: pytest.fail("must not click; the editor is already focused"))
    fake_llm.reply = "from pathlib import Path\n\ndef find(root, s):\n    return [p for p in Path(root).rglob('*')]"
    r = router.answer("type the solution into the empty file")
    assert r["route"] == "point"
    assert typed["text"].startswith("from pathlib import Path")
    assert "solution" not in typed["text"]              # the command word never lands


def test_type_into_editor_strips_code_fences(monkeypatch, fake_llm):
    from core import pointer
    typed = {}
    monkeypatch.setattr(pointer, "type_value", lambda text, sensitive=False: typed.update(text=text) or True)
    monkeypatch.setattr(pointer, "point_to", lambda *a, **k: pytest.fail("must not click"))
    fake_llm.reply = "```python\nprint('hi')\n```"
    r = router.answer("type the code into the file")
    assert r["route"] == "point"
    assert typed["text"] == "print('hi')"               # fence peeled, raw code typed


def test_type_literal_into_a_real_field_still_clicks_and_types(monkeypatch, fake_llm):
    # a genuine field target ("into the search box") keeps the locate-and-click path
    from core import pointer, screen
    monkeypatch.setattr(screen, "active_app", lambda: "Safari")   # not an editor
    calls = {}
    monkeypatch.setattr(pointer, "point_to",
                        lambda instruction, **k: calls.update(instruction=instruction, type_text=k.get("type_text")) or
                        {"found": True, "action": "click+type", "label": "Search", "x": 5, "y": 6, "kind": "ax"})
    r = router.answer("type hello into the search box")
    assert r["route"] == "point"
    assert calls["instruction"] == "the search box"
    assert calls["type_text"] == "hello"


def test_click_target_strips_the_spoken_command_preamble():
    # the log showed the point lane hunting for the WHOLE sentence
    from core import router
    assert router._click_target("Hmm, nice. So could you just click on compose?") == "compose"
    assert router._click_target("click the submit button") == "submit button"
    assert router._click_target("could you click on the Send button for me") == "Send button"
    # no click verb to anchor on -> unchanged
    assert router._click_target("where is the home button") == "where is the home button"


# --------------------------------------------------------------------------
# Task lane: "add THIS to my list: <task>" — the pointer is not the task.
# Found 2027-01-01: Claude's quota ran dry mid-benchmark, the agentic brain fell back to
# this lane (correctly), and the lane filed a task called "this" and said "Added: this".
# --------------------------------------------------------------------------
@pytest.mark.parametrize("said, filed", [
    ("Add this to my task list: renew the zqx domain before it lapses.",
     "renew the zqx domain before it lapses"),
    ("add this to my list - call the accountant", "call the accountant"),
    ("put the following on my to-do list: book the dentist", "book the dentist"),
    ("add milk to my list", "milk"),                       # the old form still works
    ("add a task: file the return", "file the return"),
])
def test_task_lane_files_the_task_not_the_pointer_to_it(monkeypatch, said, filed):
    from core import tasks
    added = []
    monkeypatch.setattr(tasks, "add", lambda text, due=None, priority=None:
                        added.append(text) or {"text": text, "id": "x"})
    r = router._tasks(said)
    assert_contract(r)
    assert added == [filed]
    assert r["speak"] == f"Added: {filed}"


@pytest.mark.parametrize("said", ["Add this to my task list", "put it on my list"])
def test_task_lane_asks_instead_of_filing_a_task_called_this(monkeypatch, said):
    from core import tasks
    added = []
    monkeypatch.setattr(tasks, "add", lambda *a, **k: added.append(a) or {"text": "x", "id": "x"})
    r = router._tasks(said)
    assert_contract(r)
    assert added == [] and r["speak"] == "What's the task?"


# --------------------------------------------------------------------------
# a cut-off agent turn is reported, never silently re-run (found by the flow bench)
# --------------------------------------------------------------------------

def _agentic_cfg(monkeypatch, dry=False):
    from core import config
    real = config.get
    over = {"brain_mode": "agentic", "dry_act": dry}
    monkeypatch.setattr(config, "get", lambda k, d=None: over[k] if k in over else real(k, d))


def _cut_off_trace(monkeypatch, calls, stop="error_max_turns"):
    from core import agent_brain
    monkeypatch.setattr(agent_brain, "last_trace",
                        lambda: {"calls": [{"tool": t} for t in calls], "stop": stop})


def test_a_turn_that_acted_then_went_silent_is_reported_not_rerun(monkeypatch):
    """Three fields typed, the step limit hit before Send, no text. The router used to
    take 'no text' as 'did nothing', run the request again on the autofill lane, and
    say 'nothing's been filled in'."""
    from core import agent_brain, router
    _agentic_cfg(monkeypatch)
    monkeypatch.setattr(agent_brain, "run", lambda q: "")
    _cut_off_trace(monkeypatch, ["see", "click_index", "type_text", "click_index", "type_text"])
    monkeypatch.setattr(router, "classify", lambda q: pytest.fail("the request was re-routed"))
    r = router.answer("Fill in this form and send it")
    assert r["route"] == "agentic" and "ran out of steps" in r["answer"]
    assert "4 things" in r["answer"] and set(r) >= {"route", "answer", "speak", "note_path"}


def test_the_streaming_path_reports_a_cut_off_turn_too(monkeypatch):
    from core import agent_brain, router
    _agentic_cfg(monkeypatch)
    monkeypatch.setattr(agent_brain, "run_stream", lambda q: iter(()))
    _cut_off_trace(monkeypatch, ["see", "recall"], stop="error_during_execution")
    monkeypatch.setattr(router, "classify", lambda q: pytest.fail("the request was re-routed"))
    out = list(router.answer_stream("what does this page say"))
    assert out[-1][0] == "final" and out[-1][1]["route"] == "agentic"
    assert "got cut off before I had an answer" in out[-1][1]["answer"]


def test_a_turn_that_called_nothing_still_falls_back_to_the_router(monkeypatch):
    from core import agent_brain, router
    _agentic_cfg(monkeypatch)
    monkeypatch.setattr(agent_brain, "run", lambda q: "")
    _cut_off_trace(monkeypatch, [], stop=None)
    monkeypatch.setattr(router, "_tasks", lambda q: {"route": "tasks", "answer": "ok",
                                                     "speak": "ok", "note_path": None})
    monkeypatch.setattr(router, "classify", lambda q: "tasks")
    assert router.answer("list my tasks")["route"] == "tasks"


@pytest.mark.parametrize("lane", sorted(__import__("core.router", fromlist=["x"])._ACTING_LANES))
def test_dry_act_stops_every_router_lane_that_acts(monkeypatch, lane):
    """dry_act guarded the agentic brain's tools only. A benchmark turn that fell back
    to the router started a REAL background agent from a dry run."""
    from core import jobs, router
    _agentic_cfg(monkeypatch, dry=True)
    monkeypatch.setattr(jobs, "submit", lambda *a, **k: pytest.fail("a background agent started"))
    for fn in ("_point", "_browser", "_operate", "_scroll", "_type_here", "_agent"):
        monkeypatch.setattr(router, fn, lambda *a, **k: pytest.fail("an acting lane ran"))
    monkeypatch.setattr(router.autofill, "voice_lane", lambda q: pytest.fail("autofill ran"))
    r = router.answer("do the thing", lane=lane)
    assert r["route"] == lane and "Nothing was done" in r["answer"]


def test_without_dry_act_the_acting_lanes_run_as_before(monkeypatch):
    from core import router
    assert router._dry_lane("agent") is None and router._dry_lane("fast") is None
