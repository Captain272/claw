"""
classify() — the sharpest bugs in this repo have lived here.

classify() is pure: a string in, a lane name out, no I/O (the one exception is the
LLM tiebreak, which the test config disables by setting `lane_classifier_url: null`
— and test_classify_is_offline proves the disabled path really is offline).

Every lane's triggers are table-driven below, and the four bugs that shipped to
the user are pinned as explicit REGRESSION tests at the bottom.
"""
import pytest

from core import config, router


# --------------------------------------------------------------------------
# Table: every lane, driven off the REAL trigger lists in config.yaml.
# --------------------------------------------------------------------------
CASES = [
    # --- point: on-screen actuation. Decided before every text lane. ---
    ("click on the submit button",                  "point"),
    ("click the merge button",                      "point"),
    ("point to the address bar",                    "point"),
    ("show me where the settings menu is",          "point"),
    ("double click the file",                       "point"),
    ("right click that",                            "point"),
    ("type my email into the login field",          "point"),
    ("where is the home button",                    "point"),
    ("locate the send button on the screen",        "point"),

    # --- status: beats recall, or "what are my agents doing" hits "what do i" ---
    ("what are my agents doing",                    "status"),
    ("agent status",                                "status"),
    ("what's the status of my agent",               "status"),

    # --- capture: a durable fact stated by the user ---
    ("remember that my flight is at 6pm",           "capture"),
    ("note that the deploy key rotates monthly",    "capture"),
    ("make a note I owe Sam a review",              "capture"),
    ("don't forget the standup moved to 10",        "capture"),

    # --- recall: answer from his OWN notes, no web ---
    ("what did I decide about the pricing model",   "recall"),
    ("what do you remember about my thesis",        "recall"),
    ("remind me what I said about the contract",    "recall"),

    # --- screen: DEIXIS. "that"/"this"/"it" = what he is looking at ---
    ("summarize that",                              "screen"),
    ("read that message",                           "screen"),
    ("what does it say",                            "screen"),
    ("who sent this",                               "screen"),
    ("translate this page",                         "screen"),

    # --- guide: step-by-step walkthrough, before agent/research ---
    ("walk me through running the migration",       "guide"),
    ("teach me how to rebase",                      "guide"),
    ("show me how to set up a webhook",             "guide"),

    # --- think: deeper reasoning, before agent/research ---
    ("think about whether we should rewrite it",    "think"),
    ("figure out why the build is flaky",           "think"),
    ("help me understand why latency doubled",      "think"),

    # --- agent: local tools / automations / schedules ---
    ("schedule a follow up for Friday",             "agent"),
    # "remind me to X" is a TO-DO -> the tracking layer, not a background agent.
    ("remind me to call the bank",                  "tasks"),
    ("send that email to Priya",                    "agent"),

    # --- research: web-grounded ---
    ("research the latest on rust async",           "research"),
    ("look up the tax deadline",                    "research"),
    ("what is a bloom filter",                      "research"),

    # --- fast: everything else ---
    ("hello",                                       "fast"),
    ("what's 2 plus 2",                             "fast"),
    ("thanks",                                      "fast"),
]


@pytest.mark.parametrize("query,lane", CASES, ids=[c[0] for c in CASES])
def test_classify_table(query, lane):
    assert router.classify(query) == lane


def test_classify_is_case_insensitive():
    assert router.classify("CLICK THE SUBMIT BUTTON") == "point"
    assert router.classify("Remember That My Flight Is At 6pm") == "capture"


def test_classify_is_offline(monkeypatch):
    """classify() must not touch the network when the tiebreak is off. The autouse
    network guard would already raise — this pins the intent."""
    assert config.get("lane_classifier_url") in (None, "", False)
    # >6 words + no trigger: the only branch that could ever call out
    assert router.classify(
        "i have been wondering quietly about nothing much at all today") == "fast"


def test_classify_returns_a_known_lane_for_anything():
    """A voice turn must always land somewhere. Garbage in must not raise."""
    lanes = {"point", "status", "capture", "recall", "screen", "guide",
             "think", "agent", "research", "fast"}
    for junk in ("", "   ", "?!?", "asdkjhaskdjh", "a" * 500, "🙂🙂🙂"):
        assert router.classify(junk) in lanes


# ==========================================================================
# REGRESSION TESTS — each of these is a bug that SHIPPED to the user.
# Do not delete. Do not weaken.
# ==========================================================================

class TestRegressionBareClickVerb:
    """
    BUG: `point_triggers` listed only "click on" / "click the". A bare click verb
    ("click home on the LinkedIn page") matched NOTHING, fell through to the fast
    lane, and Claw told the user it had no control of the mouse — denying a
    capability it actually has.

    In a voice command, a click verb is ALWAYS a point request.
    """

    @pytest.mark.parametrize("query", [
        "click home on the LinkedIn page",   # the exact utterance that failed
        "click home",
        "click apply",
        "tap next",
        "press enter",
        "hit save",
        "double-click the icon",
        "right-click it",
    ])
    def test_bare_click_verb_is_point_not_fast(self, query):
        lane = router.classify(query)
        assert lane == "point", (
            f"{query!r} classified as {lane!r}. This is the bug where Claw told the "
            f"user it could not click — a click verb must reach the point lane.")

    def test_the_trigger_list_alone_would_not_have_caught_it(self):
        """Proves the regex branch (not the config list) is what fixes it — so if
        someone deletes that branch as 'redundant', this test fails loudly."""
        triggers = config.get("point_triggers", [])
        assert not any(t in "click home on the linkedin page" for t in triggers), (
            "config now catches this on its own; the regex branch in classify() may "
            "have been removed — re-check that bare click verbs still route to point.")
        assert router.classify("click home on the LinkedIn page") == "point"


class TestRegressionDeixisFabrication:
    """
    BUG: the fast lane FABRICATED a recruiter's name, company and job title for a
    message it had never seen. "Summarize that message" matched no trigger, fell
    into the fast lane — which is screen-blind — and it answered anyway.

    A confident fabrication is worse than any error message. Deictic questions must
    reach a lane that can actually SEE.
    """

    @pytest.mark.parametrize("query", [
        "summarize that message",           # the shape that fabricated a recruiter
        "who sent that",
        "read that message to me",
        "what does that say",
        "reply to this email",
        "explain this error",
        "translate that",
    ])
    def test_deictic_question_never_reaches_the_blind_fast_lane(self, query):
        lane = router.classify(query)
        assert lane != "fast", (
            f"{query!r} -> fast lane, which cannot see the screen. This is the bug "
            f"that invented a recruiter and a company out of nothing.")
        assert lane in ("screen", "point", "guide"), lane

    def test_capture_and_recall_still_win_over_deixis(self):
        """The deixis check sits AFTER capture/recall on purpose — "remember that X"
        is not a question about the screen."""
        assert router.classify("remember that the offer expires Friday") == "capture"
        assert router.classify("what did I say about that") == "recall"


class TestRegressionStatusBeatsRecall:
    """
    "what are my agents doing" contains recall's "what do i"/"what have we" family.
    Status must be checked FIRST or the agent registry question reads his notes.
    """

    def test_agent_status_beats_recall(self):
        assert router.classify("what are my agents doing") == "status"
        assert router.classify("my agents") == "status"

    def test_plain_recall_still_recalls(self):
        assert router.classify("what did I decide about the pricing model") == "recall"


class TestRegressionGuideBeatsAgent:
    """
    "walk me through running the migration" contains the agent trigger "run".
    Guide is checked first; if that order flips, a tutorial silently becomes a
    background job that never speaks an answer.
    """

    def test_guide_beats_agent_run_trigger(self):
        assert "run" in config.get("agent_triggers", [])
        assert router.classify("walk me through running the migration") == "guide"

    def test_think_beats_research(self):
        assert router.classify("figure out why the tests are failing") == "think"


# ── REGRESSION: "Claw agent, ..." never reached the agent lane ────────────────
# The literal phrase was not in `agent_triggers` (schedule / remind me to /
# automate / send / run / open the / turn on / turn off), so the invocation the
# README, SETUP.md and the app's own capability chips all advertise —
# "Claw agent, research local LLM runtimes" — fell through to the RESEARCH lane
# on the word "research". It only appeared to work in wake mode, which forces
# lane="agent" and never calls classify() at all.

def test_naming_the_agent_lane_wins_over_every_heuristic():
    for q in (
        "claw agent, research raft consensus and save it",
        "Claw agent, research local LLM runtimes",     # the app's own chip text
        "hey claw agent schedule a daily market brief",
        "agent, go find me a flight",
    ):
        assert router.classify(q) == "agent", q


def test_a_summons_is_not_confused_with_ordinary_talk_about_agents():
    # plain research must NOT be hijacked by the new rule…
    assert router.classify("research raft consensus and save it") == "research"
    # …and merely mentioning agents is a question, not a summons.
    assert router.classify("what did I decide about claw agents") == "recall"


# ── REGRESSION: identical "what do you see" routed 3 different ways ───────────
# "what do you see on the screen" missed the deixis verbs ("see" wasn't one) AND
# the screen_triggers ("on the screen" != "on my screen"), so ONE word — "the"
# vs "my" — sent an identical question to the BLIND fast lane, which fabricated a
# confident screen description. Live transcript: the same question hit fast, then
# research, then screen across three turns.

def test_every_natural_look_at_my_screen_phrasing_hits_the_screen_lane():
    for q in (
        "what do you see on the screen",
        "what do you see on my screen now",
        "what do you see",
        "what's on my screen",
        "what is on the screen",
        "what am I looking at",
        "can you see my screen",
        "look at my screen",
        "read the screen",
        "describe what is on screen",
    ):
        assert router.classify(q) == "screen", q


def test_screen_look_rule_does_not_hijack_ordinary_questions():
    # no screen / see / looking-at words -> must NOT be pulled into the screen lane
    assert router.classify("what did I decide about pricing") == "recall"
    assert router.classify("remember that rent is due on the 1st") == "capture"
    assert router.classify("click on compose") == "point"
