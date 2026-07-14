"""
SECRETS MUST NOT ESCAPE. This file is the perimeter check.

~/.claw/profile.yaml holds the user's PAN, date of birth, home address, bank
details and CTC. Claw is not a library that returns strings to a caller — it
SPEAKS out loud, WRITES notes into an Obsidian vault that syncs to iCloud, LOGS to
stdout, and PASTES context into model prompts. Every one of those is an egress,
and a leak through any of them is a real-world harm, not a failing lint rule.

So this file enumerates the egresses and asserts the values never reach them:

    egress            guarded by
    ─────────────────────────────────────────────────────────────────────
    the model prompt  profile_store.model_value/model_block -> placeholders
    the spoken line   profile_store.redact()  (value-based)
    the vault note    profile_store.redact()  (value-based)
    stdout / logs     core/log.py             (key + shape + VALUE based)
    disk (session)    autofill._save_session  (keys and coords, never values)

The value-based nets are the load-bearing ones. A DOB is "1991-04-02" — no key
name, no recognizable shape. Only something that KNOWS the user's actual DOB can
scrub it, which is why core/log.py consults profile_store rather than relying on
its own regexes.
"""
import json
import logging

import pytest

from core import log
from core import profile_store as ps

from tests.conftest import CLAW_DIR

# The real shapes, in the user's own formats. If any of these strings turns up in
# a spoken line, a note, or a log, the test has caught a genuine leak.
SECRETS = {
    "pan": "ABCDE1234F",
    "dob": "1991-04-02",                        # looks like ANY other date
    "address": "42 Brigade Road, Bangalore 560001",   # prose — no shape at all
    "bank_account": "50100123456789",
    "ifsc": "HDFC0001234",
    "ctc": "4200000",                           # just a number
    "passport": "Z1234567",
}
NOT_SECRETS = {
    "full_name": "Ada Lovelace",
    "email": "ada@example.com",
    "github": "github.com/ada",
}


@pytest.fixture
def seeded(monkeypatch):
    """A profile that looks like the user's real one."""
    CLAW_DIR.mkdir(parents=True, exist_ok=True)
    lines = ["version: 1", "fields:"]
    for k, v in {**NOT_SECRETS, **SECRETS}.items():
        lines.append(f"  {k}: '{v}'")
    (CLAW_DIR / "profile.yaml").write_text("\n".join(lines) + "\n")
    log._PROFILE_CACHE.update(stamp=None, values=())   # bust log.py's mtime cache
    return ps


def assert_no_secret_in(text, where):
    blob = str(text)
    for key, value in SECRETS.items():
        assert value not in blob, f"LEAKED {key} ({value!r}) into {where}: {blob!r}"


# --------------------------------------------------------------------------
# The store itself agrees these are sensitive. (If this fails, everything below
# is vacuous — which is the trap a leak test must never fall into.)
# --------------------------------------------------------------------------
def test_the_fixture_values_really_are_classified_sensitive(seeded):
    for key in SECRETS:
        assert seeded.is_sensitive(key), (
            f"{key} is NOT sensitive, so every other test in this file is vacuous")
    for key in NOT_SECRETS:
        assert not seeded.is_sensitive(key)


# --------------------------------------------------------------------------
# EGRESS 1 — the model prompt.
# --------------------------------------------------------------------------
def test_the_model_block_carries_placeholders_not_values(seeded):
    block = seeded.model_block()
    assert_no_secret_in(block, "the model prompt")
    assert "{{profile.pan}}" in block, "the model still needs to know the key EXISTS"
    assert "Ada Lovelace" in block, "non-sensitive fields must survive — a name isn't a secret"


def test_model_value_returns_a_placeholder_for_every_sensitive_key(seeded):
    for key in SECRETS:
        assert seeded.model_value(key) == "{{profile." + key + "}}"
    assert seeded.model_value("email") == "ada@example.com"


# --------------------------------------------------------------------------
# EGRESS 2 + 3 — anything spoken, and anything written to the vault.
# --------------------------------------------------------------------------
@pytest.mark.parametrize("key,value", list(SECRETS.items()), ids=list(SECRETS))
def test_redact_strips_every_sensitive_value(seeded, key, value):
    line = f"I typed {value} into the box."
    assert_no_secret_in(seeded.redact(line), "a redacted line")


def test_a_spoken_line_that_quotes_a_secret_is_scrubbed(seeded):
    spoken = (f"I filled your PAN {SECRETS['pan']} and your date of birth "
              f"{SECRETS['dob']} on the form.")
    assert_no_secret_in(seeded.redact(spoken), "the TTS buffer")


def test_a_vault_note_body_is_scrubbable(seeded):
    note = f"## Application\n- address: {SECRETS['address']}\n- ctc: {SECRETS['ctc']}\n"
    assert_no_secret_in(seeded.redact(note), "an Obsidian note")


def test_non_sensitive_values_survive_redaction(seeded):
    """A redactor that eats everything is useless — nobody would keep it on."""
    out = seeded.redact("Ada Lovelace <ada@example.com> github.com/ada")
    assert "Ada Lovelace" in out and "ada@example.com" in out


# --------------------------------------------------------------------------
# EGRESS 4 — stdout / the log. THE HARD ONE.
#
# core/log.py's own regexes are key-name and shape based, and they physically
# cannot catch a bare DOB, a street address or a salary — none of those has a
# key name or a shape. So log.py consults profile_store for the real VALUES.
# --------------------------------------------------------------------------
@pytest.fixture
def capture(seeded):
    lines = []

    class Sink(logging.Handler):
        def emit(self, record):
            lines.append(self.format(record))

    log.configure(force=True)
    logger = logging.getLogger("claw")
    for h in list(logger.handlers):
        logger.removeHandler(h)
    sink = Sink()
    sink.setFormatter(log.ClawFormatter())
    sink.addFilter(log.RedactingFilter())
    logger.addHandler(sink)
    logger.setLevel(logging.DEBUG)
    yield lines
    log.configure(force=True)


@pytest.mark.parametrize("key,value", list(SECRETS.items()), ids=list(SECRETS))
def test_a_bare_profile_value_is_never_logged(capture, key, value):
    """
    The realistic accident: someone debugging autofill logs the value they typed,
    with no key name anywhere near it.

        log.info("typed %s", value)

    A DOB / address / CTC has no shape to match on. Only the value-based net saves
    this line, and this is the test that proves the net is plugged in.
    """
    log.get_logger("core.autofill").info("typed %s into the field", value)
    assert_no_secret_in(capture[0], "a log line")
    assert log.REDACTED in capture[0]


def test_logging_the_whole_profile_dict_leaks_nothing(capture, seeded):
    log.get_logger("core.autofill").info("profile: %s", seeded.load()["fields"])
    assert_no_secret_in(capture[0], "a logged profile dict")


def test_an_f_string_of_a_secret_is_still_scrubbed(capture):
    dob = SECRETS["dob"]
    log.get_logger("core.autofill").info(f"filling dob={dob}")
    assert_no_secret_in(capture[0], "an f-string log call")


def test_a_traceback_carrying_a_secret_is_scrubbed(capture):
    """An exception message is the sneakiest egress: nobody writes it on purpose."""
    l = log.get_logger("core.autofill")
    try:
        raise ValueError(f"could not type {SECRETS['bank_account']} into the field")
    except ValueError:
        l.exception("fill failed")
    assert_no_secret_in(capture[0], "an exception traceback")


def test_non_secret_log_content_survives(capture):
    log.get_logger("core.autofill").info("filled %s for %s", "email", "Ada Lovelace")
    assert "Ada Lovelace" in capture[0] and "email" in capture[0]


def test_the_logger_never_logs_the_profile_it_reads(capture, seeded):
    """log.py reads the secret store on every line. It must not narrate that."""
    log.get_logger("core.x").debug("hello")
    joined = " ".join(capture)
    assert_no_secret_in(joined, "the logger's own bookkeeping")
    assert "profile.yaml" not in joined


def test_redaction_survives_an_unreadable_profile(monkeypatch, capture):
    """No profile yet (fresh install), or the file is corrupt. The logger must keep
    working — fail soft, not closed."""
    monkeypatch.setattr(ps, "load", lambda: (_ for _ in ()).throw(OSError("gone")))
    log._PROFILE_CACHE.update(stamp=None, values=())
    log.get_logger("core.x").info("still logging")
    assert "still logging" in capture[0]


def test_the_profile_cache_refreshes_when_the_file_changes(seeded, capture):
    """A value added mid-session must be scrubbed too — otherwise the FIRST time
    the user saves their PAN is exactly when it leaks."""
    seeded.set("aadhaar", "999988887777", sensitive=True)
    log._PROFILE_CACHE.update(stamp=None, values=())   # simulate the mtime bump
    log.get_logger("core.autofill").info("typed 999988887777")
    assert "999988887777" not in capture[0], "a newly-saved secret leaked on first use"


# --------------------------------------------------------------------------
# EGRESS 5 — disk. The autofill session record must not become a second,
# unprotected copy of the profile.
# --------------------------------------------------------------------------
def test_the_autofill_session_file_stores_keys_and_coords_never_values(seeded,
                                                                       monkeypatch):
    from core import autofill

    session = [{"key": "pan", "label": "PAN", "role": "AXTextField",
                "x": 10, "y": 20, "w": 100, "h": 24}]
    autofill._save_session("example.com", session)

    raw = autofill._session_path().read_text()
    assert_no_secret_in(raw, "~/.claw/autofill_session.json")
    on_disk = json.loads(raw)
    assert on_disk["fields"][0]["key"] == "pan"      # the KEY is fine — it's a name
    assert "value" not in on_disk["fields"][0]


def test_the_session_file_is_chmod_600(seeded):
    from core import autofill
    autofill._save_session("example.com", [{"key": "pan", "label": "PAN",
                                            "role": "AXTextField",
                                            "x": 1, "y": 2, "w": 3, "h": 4}])
    mode = autofill._session_path().stat().st_mode & 0o777
    assert mode == 0o600, f"the session file is {oct(mode)} — it must not be world-readable"


# ==========================================================================
# EGRESS 6 — ARGV. The one that publishes a national ID to `ps aux`.
#
# Claw types into forms by shelling out to a `mouse-controller` helper:
#
#     subprocess.run([mouse_bin, "type", text])        # <- text is an ARGV ARGUMENT
#
# Argv is WORLD-READABLE on macOS. For as long as that process lives, ANY other
# process on the machine — any app, any script, any npm postinstall — can read the
# full command line out of `ps aux`. A PAN or a date of birth passed that way is
# not "in memory"; it is published.
#
# So secrets are typed by core/pointer.py IN-PROCESS, as CGEvent keystrokes posted
# from the Claw process itself. They never become an argument to anything. And when
# that in-process path is unavailable, pointer.type_value(sensitive=True) REFUSES
# and types nothing — it does not quietly downgrade to the argv helper.
#
# A refusal is recoverable. `ps aux` is not.
# ==========================================================================
class _ArgvSpy:
    """Records every argv list any subprocess would have been launched with."""

    def __init__(self):
        self.calls = []

    def run(self, cmd, *a, **k):
        self.calls.append(list(map(str, cmd)))

        class R:
            returncode = 0
            stdout = ""
            stderr = ""
        return R()

    def flat(self):
        return " ".join(" ".join(c) for c in self.calls)


@pytest.fixture
def argv(monkeypatch):
    from core import pointer
    spy = _ArgvSpy()
    monkeypatch.setattr(pointer.subprocess, "run", spy.run)
    monkeypatch.setattr(pointer, "mouse_bin", lambda: "/usr/local/bin/mouse-controller")
    return spy


def test_a_sensitive_value_is_never_passed_as_a_subprocess_argument(seeded, argv,
                                                                    monkeypatch):
    """The in-process typing path is UNAVAILABLE (no pyobjc/Quartz). A sensitive
    value must then be REFUSED — never handed to the argv helper as a fallback."""
    from core import pointer
    monkeypatch.setattr(pointer, "_type_in_process", lambda text: False)

    ok = pointer.type_value(SECRETS["pan"], sensitive=True)

    assert ok is False, "a secret was typed despite the in-process path being down"
    assert argv.calls == [], (
        "the mouse-controller was invoked with a SENSITIVE value on the command line. "
        "`ps aux` now shows the user's PAN to every process on the machine.")
    assert_no_secret_in(argv.flat(), "subprocess argv")


def test_a_sensitive_value_typed_in_process_never_reaches_argv(seeded, argv,
                                                               monkeypatch):
    """The happy path: CGEvents are available, so the secret is typed as keystrokes
    from this process and no subprocess is spawned at all."""
    from core import pointer
    typed = []
    monkeypatch.setattr(pointer, "_type_in_process",
                        lambda text: typed.append(text) or True)

    assert pointer.type_value(SECRETS["dob"], sensitive=True) is True
    assert typed == [SECRETS["dob"]]                  # it really was typed
    assert argv.calls == []                           # ...and never shelled out
    assert_no_secret_in(argv.flat(), "subprocess argv")


def test_a_NON_sensitive_value_may_fall_back_to_the_helper(seeded, argv, monkeypatch):
    """The refusal must be scoped to secrets. An email address falling back to the
    helper is fine — otherwise the whole feature stops working off-Quartz."""
    from core import pointer
    monkeypatch.setattr(pointer, "_type_in_process", lambda text: False)

    assert pointer.type_value("ada@example.com", sensitive=False) is True
    assert argv.calls, "a non-sensitive value should still use the helper fallback"
    assert "ada@example.com" in argv.flat()


def test_autofill_marks_sensitive_fields_sensitive_when_it_types_them(seeded,
                                                                      monkeypatch):
    """
    The LINK that makes all of the above real. pointer.type_value() only protects a
    value if its caller says the value is sensitive. If autofill ever stops passing
    `sensitive=`, the argv defence silently switches itself off and every PAN goes
    back onto the command line.
    """
    from core import autofill

    seen = []
    monkeypatch.setattr(autofill.pointer, "mouse_bin", lambda: "/bin/true")
    monkeypatch.setattr(autofill.pointer, "click_point", lambda x, y: True)
    monkeypatch.setattr(autofill.pointer, "clear_focused", lambda: True)
    monkeypatch.setattr(autofill.screen, "is_focused", lambda s: True)
    monkeypatch.setattr(autofill.screen, "element_value", lambda el: "")
    monkeypatch.setattr(
        autofill.pointer, "type_value",
        lambda text, sensitive=False: seen.append((text, sensitive)) or True)

    steps = autofill.plan(
        [{"role": "AXTextField", "label": "PAN", "placeholder": "", "value": "",
          "secure": False, "x": 1, "y": 2, "w": 9, "h": 9, "_el": None},
         {"role": "AXTextField", "label": "Email address", "placeholder": "",
          "value": "", "secure": False, "x": 1, "y": 3, "w": 9, "h": 9, "_el": None}],
        site="example.com", use_model=False)
    autofill.fill(steps, site="example.com")

    by_value = dict(seen)
    assert by_value.get(SECRETS["pan"]) is True, (
        "autofill typed the PAN WITHOUT marking it sensitive — pointer.type_value "
        "will now happily fall back to the argv helper and publish it to `ps aux`.")
    assert by_value.get("ada@example.com") is False, (
        "the email was marked sensitive; over-marking disables the helper fallback "
        "for values that don't need it")
