"""
Memory — Tier 0 (the always-on profile) and Tier 1 (the facts Claw writes itself).

These are the invariants the golden set proves end-to-end, pinned here so they can be
checked in a second, offline, without spending the user's Claude quota. The golden set
(scripts/golden.py) answers "does memory WORK?"; this file answers "did someone break
the mechanism?".

The bug that motivates most of it: the memory backend returned ZERO results for weeks
and nobody noticed, because nothing ever asked memory a question it already knew the
answer to.
"""
import pathlib

import pytest

from core import config, context, memory, profile


@pytest.fixture
def vault():
    v = pathlib.Path(config.get("vault_path"))
    (v / "claw").mkdir(parents=True, exist_ok=True)
    for p in (v / "claw").glob("*.md"):
        p.unlink()
    profile.ensure()
    profile._CACHE.update({"path": None, "mtime": None, "text": ""})
    return v


@pytest.fixture
def key_stub(monkeypatch):
    """Stub the two model calls (topic key + extraction). No CLI, no quota."""
    def _key(text):
        low = text.lower()
        for k in ("exchange", "linter", "linting", "location"):
            if k in low:
                return "linter" if k == "linting" else k
        return "misc"
    monkeypatch.setattr(memory, "_llm_key", _key)
    return _key


# ---------------------------------------------------------------------------
# TIER 0 — the profile is simply THERE. No search, no embeddings.
# ---------------------------------------------------------------------------

def test_profile_is_injected_with_no_query_at_all(vault):
    """The whole thesis: you do not run a vector query to remember your own name."""
    sp = context.system_prompt()          # no query -> nothing to retrieve on
    assert "Abhijeeth" in sp
    assert "WHO YOU ARE TALKING TO" in sp


def test_profile_reaches_the_background_agent_too(vault):
    """Agent jobs run for minutes and act on his behalf. They were the lane that
    didn't know who he was."""
    msg = context.agent_message("book the thing")
    assert "Abhijeeth" in msg
    assert "Request: book the thing" in msg


def test_empty_context_files_cannot_silence_the_profile(vault, monkeypatch):
    """
    THE ORIGINAL BUG. ~/.claw/config.yaml (which WINS the search order) had
    `context_files: []`, so _seed() returned "" and the profile was injected nowhere.
    The profile must not be a config opt-in.
    """
    monkeypatch.setitem(config.load(), "context_files", [])
    assert "Abhijeeth" in context.system_prompt("anything")


def test_budget_never_drops_identity_or_the_disputed_facts(vault):
    """
    Trimming drops trailing sections, and "Disputed" is LAST — so an over-budget
    profile would silently delete the rule that says "do not claim his AWS cert".
    A budget rule that removes the anti-fabrication rules is a fabrication bug on a
    delay fuse.
    """
    text = profile._strip_frontmatter(profile.read())
    for cap in (3000, 2000, 1200, 800):
        block = profile._budgeted(text, cap)
        heads = [l for l in block.splitlines() if l.startswith("## ")]
        assert any("Identity" in h for h in heads), f"identity dropped at cap={cap}"
        assert any("Disputed" in h for h in heads), f"disputed dropped at cap={cap}"


def test_profile_never_comes_back_as_a_search_hit(vault):
    """ONE FACT, ONE HOME. The profile is already in every prompt; if retrieval also
    returned it, a 200-char snippet of it could contradict the full block beside it."""
    hits = memory.search("Abhijeeth Bangalore Hamhey", limit=10)
    assert not [h for h in hits if pathlib.Path(h["path"]) == profile.path()]


def test_the_profile_gets_the_last_word_over_retrieved_notes(vault, key_stub):
    """
    THE FLAKINESS BUG. "What am I currently working on?" passed on some runs and failed
    on others. Not truncation — the profile was intact and "Hamhey" was in the prompt.
    It was POSITION: the profile sat at 16% of the prompt while the retrieved notes (and
    the screen block router.py appends after them) were the last thing before the
    question, so the model answered from the tail and named only the project a note
    happened to mention.

    A memory that is right sometimes is worse than one that is never right, because you
    learn to trust it. So Tier 0 restates its authority AFTER the notes, where the
    competition actually is.
    """
    memory.capture_fact("Obsidia is in active launch phase.", fact_key="obsidia")
    sp = context.system_prompt("obsidia launch")

    notes_at = sp.find("Relevant notes from his Obsidian vault")
    reminder_at = sp.find(profile.reminder())
    assert notes_at > 0, "precondition: a note was actually retrieved"
    assert reminder_at > notes_at, "Tier 0 must get the LAST word, not just the first"


def test_profile_edits_take_effect_without_a_restart(vault):
    """The old _SEED_CACHE never invalidated: editing your own profile did nothing
    until you restarted. That is a good way to teach someone their profile is fake."""
    p = profile.path()
    p.write_text(p.read_text() + "\n## Extra\n- His dog is called Claw.\n")
    assert "dog is called Claw" in context.system_prompt()


# ---------------------------------------------------------------------------
# TIER 1 — provenance
# ---------------------------------------------------------------------------

def test_every_fact_carries_source_and_a_date(vault, key_stub):
    p = memory.capture_fact("He trades on Hyperliquid.", fact_key="exchange")
    fm = memory.frontmatter(p)
    assert fm["fact_key"] == "exchange"
    assert fm["said_on"] == memory._today()
    assert fm["source"] == "said"
    assert fm["status"] == "active"


def test_provenance_string_reaches_the_prompt(vault, key_stub):
    p = memory.capture_fact("He trades on Hyperliquid.", source="observed",
                            fact_key="exchange")
    assert memory.provenance(p) == f"observed {memory._today()}"


# ---------------------------------------------------------------------------
# SUPERSESSION — a 2026 fact must KILL a 2024 fact, not sit beside it.
# ---------------------------------------------------------------------------

def _dated(text, key, when, vault):
    p = memory.capture_fact(text, fact_key=key)
    body = p.read_text()
    for line in body.splitlines():
        if line.startswith("said_on:"):
            p.write_text(body.replace(line, f"said_on: {when}", 1))
            break
    return p


def test_a_new_fact_retires_the_old_one(vault, key_stub):
    old = _dated("He uses Binance as his primary exchange.", "exchange", "2024-03-01", vault)
    new = memory.capture_fact("He now uses Hyperliquid.", fact_key="exchange")

    fm = memory.frontmatter(old)
    assert fm["status"] == "superseded"
    assert fm["superseded_by"] == new.name
    assert fm["superseded_on"]


def test_the_dead_fact_is_not_retrieved(vault, key_stub):
    _dated("He uses Binance as his primary exchange.", "exchange", "2024-03-01", vault)
    memory.capture_fact("He now uses Hyperliquid.", fact_key="exchange")

    blob = " ".join(pathlib.Path(h["path"]).read_text().lower()
                    for h in memory.search("primary exchange", limit=10))
    assert "hyperliquid" in blob
    assert "binance" not in blob, "a retired fact came back from the grave"


def test_the_dead_fact_is_still_visible(vault, key_stub):
    """Stale facts are made VISIBLE, never silently dropped. This is what he greps
    when Claw tells him something he doesn't recognise."""
    _dated("He uses Binance as his primary exchange.", "exchange", "2024-03-01", vault)
    memory.capture_fact("He now uses Hyperliquid.", fact_key="exchange")

    dead = [f for f in memory.stale() if f["fact_key"] == "exchange"]
    assert len(dead) == 1
    assert dead[0]["said_on"] == "2024-03-01"
    assert dead[0]["superseded_by"]
    assert pathlib.Path(dead[0]["path"]).exists()   # non-destructive, reversible


def test_the_killer_does_not_quote_its_victim(vault, key_stub):
    """
    capture_fact auto-links each note to what it overlaps with — and a new fact
    overlaps most strongly with the OLD VERSION OF ITSELF. The live note was being
    written with "## Related — [[He uses Binance...]]" inside it, so the fact we had
    just killed went on speaking from inside the mouth of the fact that killed it.
    """
    _dated("He uses Binance as his primary exchange.", "exchange", "2024-03-01", vault)
    new = memory.capture_fact("He now uses Hyperliquid.", fact_key="exchange")
    assert "binance" not in new.read_text().lower()


def test_only_an_exact_key_supersedes(vault, key_stub):
    """No fuzzy matching. Killing a live fact by accident is worse than keeping a
    duplicate, and a rule he can predict is a rule he can trust."""
    a = memory.capture_fact("He trades on Hyperliquid.", fact_key="exchange")
    memory.capture_fact("He lives in Bangalore.", fact_key="location")
    assert memory.frontmatter(a)["status"] == "active"


def test_the_daily_log_cannot_resurrect_a_dead_fact(vault, key_stub):
    """
    The journal records "Saved note [[He uses Binance...]]" forever. It is a searchable
    file in the vault, so searching "exchange" pulled the retired fact's TITLE back out
    of the log, verbatim. A supersession mechanism a log file can undo is not one.
    """
    _dated("He uses Binance as his primary exchange.", "exchange", "2024-03-01", vault)
    memory.capture_fact("He now uses Hyperliquid.", fact_key="exchange")

    daily = pathlib.Path(config.get("vault_path")) / config.get("daily_subdir")
    assert any("Binance" in p.read_text() for p in daily.glob("*.md")), \
        "precondition: the log does record it"
    assert not [h for h in memory.search("primary exchange", limit=10)
                if daily in pathlib.Path(h["path"]).parents]


# ---------------------------------------------------------------------------
# TIER 1 — auto-capture. Conservative by construction.
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("said", [
    "I have switched to ruff for linting, it is way faster. Any gotchas?",
    "I have gone back to flake8, ruff kept giving me false positives",
    "I reverted to postgres for the main store",
    "I prefer vol-scaled position sizing over fixed lots",
    "my primary exchange is Hyperliquid now",
    "I'm based in HSR Layout now",
])
def test_gate_lets_a_real_fact_through(said):
    """Gate 1 optimises for RECALL: a false positive costs one cheap call that answers
    SKIP; a false negative is a fact lost forever and nobody ever finds out."""
    assert memory._gate(said)


@pytest.mark.parametrize("said", [
    "what is ruff?",                      # question
    "should I use ruff?",                 # hypothetical
    "click the send button",              # command
    "summarize that message",             # command
    "remind me what my exchange is",      # recall, not a statement
    "I ran the tests and they passed",    # true today, worthless tomorrow
    "I fixed the bug in router.py",       # ephemeral
    "I just pushed the commit",           # ephemeral
])
def test_gate_rejects_what_is_not_a_durable_fact(said):
    assert not memory._gate(said)


def test_a_skip_from_the_model_writes_nothing(vault, monkeypatch):
    monkeypatch.setattr(memory, "_spawn", lambda fn: fn())      # run inline
    monkeypatch.setattr("core.fast.chat", lambda **kw: "SKIP")
    memory.observe("I prefer working late at night")
    assert not memory.current_facts()


def test_auto_capture_files_a_fact_nobody_asked_it_to_remember(vault, monkeypatch):
    monkeypatch.setattr(memory, "_spawn", lambda fn: fn())
    monkeypatch.setattr("core.fast.chat",
                        lambda **kw: "FACT | python-linter | He uses ruff for linting.")
    memory.observe("I have switched to ruff for linting, it is way faster. Any gotchas?")

    facts = memory.current_facts()
    assert len(facts) == 1
    assert facts[0]["fact_key"] == "python-linter"
    assert facts[0]["source"] == "observed"     # he never said "remember that"
    assert facts[0]["said_on"] == memory._today()


def test_auto_capture_never_reads_the_models_answer(vault):
    """
    THE HONESTY BAR. The fast lane once fabricated a recruiter's name, company and job
    title for a message it had never seen. Had auto-capture been reading ANSWERS, Claw
    would have filed that invention as a permanent fact about his life and repeated it
    back to him forever. A model's output is not evidence — so observe() is given the
    user's words and nothing else, and this pins that signature.
    """
    import inspect
    params = list(inspect.signature(memory.observe).parameters)
    assert params == ["text"], "observe() must never be handed the reply"
