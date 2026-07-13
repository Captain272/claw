"""
The structured profile — the store whose values get TYPED INTO REAL FORMS.

The failure mode this file guards is not "Claw looks silly". It is a wrong phone
number, or a blank, submitted on a job application. So the contract is absolute:

  * a key returns ONE value or NOTHING — never a near-miss;
  * a key Claw does not KNOW must read as missing everywhere, so the caller stops
    and says so instead of typing something;
  * a sensitive value must never be handed to the model, which speaks out loud,
    writes vault notes, and logs.
"""
import pytest

from core import profile_store as ps

from tests.conftest import CLAW_DIR


@pytest.fixture
def store(monkeypatch):
    """A profile with one real value, one BLANK, and one sensitive value."""
    CLAW_DIR.mkdir(parents=True, exist_ok=True)
    (CLAW_DIR / "profile.yaml").write_text(
        "version: 1\n"
        "fields:\n"
        "  full_name: Ada Lovelace\n"
        "  email: ada@example.com\n"
        "  pan: ABCDE1234F\n"
        "  linkedin: ''\n"        # left blank for later — NOT a fact
        "  notice_period: '   '\n"  # whitespace only — also NOT a fact
    )
    ps.load.cache_clear() if hasattr(ps.load, "cache_clear") else None
    return ps


def test_a_known_key_returns_its_exact_value(store):
    assert store.get("email") == "ada@example.com"
    assert store.get("full_name") == "Ada Lovelace"


def test_an_unknown_key_returns_nothing_rather_than_a_near_miss(store):
    # There is no fuzzy fallback and there never will be one. "mail" is not "email".
    assert store.get("mothers_maiden_name") is None
    assert store.has("mothers_maiden_name") is False


# ── REGRESSION: a blank was reported as KNOWN ────────────────────────────────
# `has()` tested `get(key) is not None`, and `missing()` tested `key not in
# fields` — so a key present with an EMPTY value passed both. Autofill therefore
# believed it knew the user's LinkedIn and typed an empty string into the form:
# a silent wrong-fill. A confident blank is the quietest kind of fabrication.

def test_a_blank_field_is_missing_not_known(store):
    assert store.get("linkedin") is None
    assert store.has("linkedin") is False


def test_a_whitespace_only_field_is_missing_too(store):
    assert store.get("notice_period") is None
    assert store.has("notice_period") is False


def test_missing_reports_blanks_so_the_caller_stops_and_asks(store):
    # If this ever returns [] again, Claw fills a form with empty strings.
    assert set(store.missing(["email", "linkedin", "notice_period", "github"])) == {
        "linkedin", "notice_period", "github",
    }


def test_keys_omits_blanks(store):
    ks = store.keys()
    assert "email" in ks and "full_name" in ks
    assert "linkedin" not in ks
    assert "notice_period" not in ks


# ── REGRESSION: a duplicated key silently won ────────────────────────────────
# profile.yaml is hand-edited, and YAML keeps the LAST duplicate without a word.
# Seeding the real profile, a blank `github: ""` lower in the file silently
# overrode the real URL above it. On a form that means Claw confidently types
# the wrong value. A duplicated key is AMBIGUOUS, and this module never guesses.

def test_a_duplicated_key_is_detected(store):
    text = (
        "version: 1\n"
        "fields:\n"
        "  email: right@example.com\n"
        "  phone: '+91 999'\n"
        "  email: wrong@example.com\n"
    )
    assert store.duplicate_keys(text) == ["email"]


def test_a_duplicated_key_is_refused_not_resolved(store, monkeypatch):
    p = store.path()
    p.write_text(
        "version: 1\n"
        "fields:\n"
        "  email: right@example.com\n"
        "  full_name: Ada Lovelace\n"
        "  email: wrong@example.com\n"
    )
    # It must NOT return either value — we cannot know which the user meant.
    assert store.get("email") is None
    assert store.missing(["email"]) == ["email"]
    # ...and the unambiguous key beside it still works.
    assert store.get("full_name") == "Ada Lovelace"


def test_comments_and_nested_values_are_not_mistaken_for_duplicates(store):
    text = (
        "version: 1\n"
        "fields:\n"
        "  # email: commented@example.com\n"
        "  email: real@example.com\n"
        "  summary: >-\n"
        "    a line with a colon: not a key\n"
        "updated:\n"
        "  email: 2026-07-13\n"     # a different top-level block — not a dupe
    )
    assert store.duplicate_keys(text) == []


# ── the security boundary ────────────────────────────────────────────────────

def test_identity_documents_and_money_are_sensitive_by_default(store):
    for key in ("pan", "aadhaar", "passport", "dob", "address", "bank", "ctc", "salary"):
        assert store.is_sensitive(key), f"{key} must never reach the model"


def test_ordinary_contact_fields_are_not_sensitive(store):
    for key in ("full_name", "email", "phone"):
        assert not store.is_sensitive(key)
