"""
core/log.py — and above all, PROOF that it does not leak secrets.

The redaction tests are the point of this file. Another agent is landing a
structured profile store holding PAN / DOB / bank details; a leak from there into
a log file is a real-world harm, not a lint failure. So the guarantee is enforced
by a FILTER on the logger, not by discipline at the call site — and these tests
prove the filter holds even when the call site does the wrong thing.
"""
import logging

import pytest

from core import log


@pytest.fixture
def capture(monkeypatch):
    """Capture formatted log lines exactly as they would hit stdout."""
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


# --------------------------------------------------------------------------
# The [claw] prefix — people grep for it. It must not change.
# --------------------------------------------------------------------------
def test_every_line_starts_with_the_claw_prefix(capture):
    l = log.get_logger("core.skills")
    l.info("skills: 3 active of 5")
    l.warning("skills unavailable (continuing without): bad yaml")
    l.error("boom")
    l.debug("chatty")
    assert capture
    for line in capture:
        assert line.startswith("[claw] "), line


def test_info_reads_exactly_like_the_print_it_replaces(capture):
    log.get_logger("core.skills").info("skills: %d active of %d", 3, 5)
    assert capture == ["[claw] skills: 3 active of 5"]


def test_louder_levels_are_labelled_but_keep_the_prefix(capture):
    log.get_logger("core.tts").warning("TTS: cannot enumerate audio devices (%s)", "no dev")
    assert capture == ["[claw] warning: TTS: cannot enumerate audio devices (no dev)"]


def test_a_message_that_already_has_the_prefix_is_not_double_prefixed(capture):
    """Migrating a print is a copy-paste job; someone will leave the prefix in."""
    log.get_logger("core.jobs").info("[claw] synced 4 files")
    assert capture == ["[claw] synced 4 files"]
    assert "[claw] [claw]" not in capture[0]


def test_exceptions_carry_their_traceback(capture):
    l = log.get_logger("core.jobs")
    try:
        raise ValueError("job died")
    except ValueError:
        l.exception("job %s failed", "abc")
    assert "job abc failed" in capture[0]
    assert "ValueError: job died" in capture[0]
    assert "Traceback" in capture[0]


# ==========================================================================
# SECRETS. NEVER LOG THEM.
# ==========================================================================
# Split so secret *scanners* (GitHub push protection) don't flag fixtures.
# At runtime these still concatenate into shapes core/log.py must redact.
SECRETS_BY_SHAPE = [
    "sk-ant-" + "api03-abcdefghijklmnop1234567890",
    "sk-proj-" + "abcdefghijklmnopqrstuvwxyz012345",
    "ghp_" + "abcdefghijklmnopqrstuvwxyz0123456789",
    "xoxb-" + "1234567890-abcdefghijklmnop",
    "AKIA" + "IOSFODNN7EXAMPLE",
    "AIza" + "SyA1234567890abcdefghijklmnopqrstu",
    "eyJhbGciOiJIUzI1NiJ9." + "eyJzdWIiOiIxMjM0NSJ9." + "dBjftJeZ4CVPmB92K27uhbUJU1p1r_wW1g",
]


@pytest.mark.parametrize("secret", SECRETS_BY_SHAPE)
def test_a_secret_is_redacted_by_shape_even_with_no_key_name(capture, secret):
    """The worst case: a raw key pasted straight into a message."""
    log.get_logger("core.fast").error("auth failed for %s", secret)
    line = capture[0]
    assert secret not in line, f"LEAKED: {line}"
    assert log.REDACTED in line


def test_an_authorization_header_is_redacted(capture):
    bearer = "Bearer " + "sk-ant-" + "abcdef1234567890"
    # Concatenate — do not put `{...%s...}` in a %-format string (logging uses %).
    log.get_logger("core.memory_backend").debug("headers: Authorization=" + bearer)
    assert "sk-ant" not in capture[0]
    assert "Bearer sk" not in capture[0]


# --- the structured profile store: PAN / DOB / bank. A leak here is REAL. ---
PROFILE_FIELDS = [
    ("pan", "ABCDE1234F"),
    ("aadhaar", "1234 5678 9012"),
    ("dob", "1991-04-02"),
    ("date_of_birth", "02/04/1991"),
    ("bank_account", "50100123456789"),
    ("account_number", "50100123456789"),
    ("ifsc", "HDFC0001234"),
    ("passport", "Z1234567"),
    ("card_number", "4111 1111 1111 1111"),
    ("cvv", "737"),
    ("password", "hunter2"),
    ("api_key", "totally-secret-value"),
]


@pytest.mark.parametrize("key,value", PROFILE_FIELDS, ids=[k for k, _ in PROFILE_FIELDS])
def test_profile_store_values_are_redacted_by_key_name(capture, key, value):
    """
    A DOB looks like any other date and a bank account looks like any other number
    — SHAPE cannot save you. The key name must. This is why the profile fields are
    in SENSITIVE_KEYS.
    """
    log.get_logger("core.profile_store").info("autofilling %s: %s", key, value)
    line = capture[0]
    assert value not in line, f"LEAKED {key}: {line}"
    assert log.REDACTED in line


def test_logging_a_whole_profile_dict_leaks_nothing(capture):
    """The realistic accident: someone logs the profile object to debug autofill."""
    profile = {
        "name": "Abhijeeth",                  # not a secret — must survive
        "pan": "ABCDE1234F",
        "dob": "1991-04-02",
        "bank_account": "50100123456789",
        "ifsc": "HDFC0001234",
        "nested": {"cvv": "737", "city": "Bangalore"},
    }
    log.get_logger("core.autofill").info("profile: %s", log.safe(profile))
    line = capture[0]
    for leaked in ("ABCDE1234F", "1991-04-02", "50100123456789", "HDFC0001234", "737"):
        assert leaked not in line, f"LEAKED {leaked}: {line}"
    assert "Abhijeeth" in line, "redaction must not eat the non-secret fields"
    assert "Bangalore" in line


def test_safe_redacts_nested_structures():
    out = log.safe({"a": {"token": "abc", "keep": "yes"}, "b": [{"cvv": "737"}]})
    assert out["a"]["token"] == log.REDACTED
    assert out["a"]["keep"] == "yes"
    assert out["b"][0]["cvv"] == log.REDACTED


def test_the_filter_catches_it_even_when_the_call_site_forgets_safe(capture):
    """THE test. Redaction must not depend on the call site remembering anything —
    forgotten redaction is the only kind that ever ships."""
    profile = {"pan": "ABCDE1234F", "dob": "1991-04-02"}
    log.get_logger("core.autofill").info("profile: %s", profile)   # no safe()!
    line = capture[0]
    assert "ABCDE1234F" not in line, f"LEAKED via a bare dict: {line}"
    assert "1991-04-02" not in line, f"LEAKED via a bare dict: {line}"


def test_an_f_string_call_site_is_still_redacted(capture):
    """People will use f-strings. The filter runs on the final message either way."""
    key = "sk-ant-" + "api03-abcdefghijklmnop1234567890"
    log.get_logger("core.fast").info(f"calling with {key}")
    assert key not in capture[0]


def test_env_is_never_dumped(capture, monkeypatch):
    fake = "sk-live-" + "abcdefghijklmnopqrst"
    monkeypatch.setenv("SUPERMEMORY_API_KEY", fake)
    log.get_logger("core.creds").debug("env: %s", dict(os_environ_subset()))
    assert fake not in capture[0]


def os_environ_subset():
    import os
    return {k: v for k, v in os.environ.items() if k.endswith("_API_KEY")}


def test_mask_keeps_only_a_tail():
    sample = "sk-ant-" + "supersecret-3f9a"
    assert log.mask(sample, keep=4).endswith("3f9a")
    assert "supersecret" not in log.mask(sample, keep=4)
    assert log.mask(None) == log.REDACTED
    assert log.mask("short", keep=0) == log.REDACTED


def test_redact_is_idempotent():
    once = log.redact("key " + "sk-ant-" + "api03-abcdefghijklmnop1234567890")
    assert log.redact(once) == once


def test_redaction_never_raises_on_weird_input():
    class Explodes:
        def __str__(self):
            raise RuntimeError("nope")

    assert log.redact(Explodes()) == log.REDACTED     # fails CLOSED
    assert log.redact(None) == "None"
    assert log.redact(b"\x00\xff") is not None


# --------------------------------------------------------------------------
# Levels + config
# --------------------------------------------------------------------------
def test_level_comes_from_the_env(monkeypatch):
    monkeypatch.setenv("CLAW_LOG_LEVEL", "WARNING")
    assert log._level() == logging.WARNING
    monkeypatch.setenv("CLAW_LOG_LEVEL", "DEBUG")
    assert log._level() == logging.DEBUG


def test_level_falls_back_to_config_then_info(monkeypatch):
    monkeypatch.delenv("CLAW_LOG_LEVEL", raising=False)
    from core import config
    monkeypatch.setattr(config, "get", lambda k, d=None: "ERROR" if k == "log_level" else d)
    assert log._level() == logging.ERROR
    monkeypatch.setattr(config, "get", lambda k, d=None: None)
    assert log._level() == logging.INFO


def test_a_garbage_level_does_not_crash_boot(monkeypatch):
    monkeypatch.setenv("CLAW_LOG_LEVEL", "LOUDER")
    assert log._level() == logging.INFO


def test_below_level_messages_are_suppressed(monkeypatch, capture):
    logging.getLogger("claw").setLevel(logging.WARNING)
    l = log.get_logger("core.x")
    l.info("quiet")
    l.warning("loud")
    assert len(capture) == 1 and "loud" in capture[0]


def test_configure_is_idempotent_and_does_not_stack_handlers():
    log.configure(force=True)
    n = len(logging.getLogger("claw").handlers)
    for _ in range(5):
        log.configure()
    assert len(logging.getLogger("claw").handlers) == n


def test_it_does_not_hijack_the_root_logger():
    log.configure(force=True)
    assert logging.getLogger("claw").propagate is False


def test_json_mode_emits_one_object_per_line(monkeypatch):
    rec = logging.LogRecord("claw.router", logging.INFO, __file__, 1,
                            "route=%s", ("fast",), None)
    import json
    out = json.loads(log.JsonFormatter().format(rec))
    assert out["msg"] == "route=fast"
    assert out["level"] == "INFO" and out["tag"] == "claw"


def test_get_logger_namespaces_by_module():
    assert log.get_logger("core.router").name == "claw.router"
    assert log.get_logger("core").name == "claw"


# ==========================================================================
# REGRESSION — logger reentrancy.
#
# core/log.py reads the profile store to scrub the user's real DOB/address/CTC out
# of log lines. But profile_store ITSELF logs (a duplicated key is a warning). So:
#
#     redact() -> _profile_secrets() -> profile_store.load()
#              -> load() logs a warning -> formatter -> redact() -> ...
#
# The recursion is not infinite — the mtime cache fills and it unwinds — which is
# exactly what made it sneaky: nothing crashed, and the only symptom was ONE load()
# emitting the same warning ~100 times. Any module log.py reads from can close this
# loop merely by logging, so the guard lives in log.py.
# ==========================================================================
def test_a_module_that_logs_while_the_logger_reads_it_does_not_recurse(capture,
                                                                       monkeypatch,
                                                                       tmp_path):
    from core import profile_store as ps

    p = tmp_path / "profile.yaml"
    p.write_text(                      # a DUPLICATED key -> load() emits a warning
        "version: 1\n"
        "fields:\n"
        "  email: right@example.com\n"
        "  pan: ABCDE1234F\n"
        "  email: wrong@example.com\n"
    )
    monkeypatch.setattr(ps, "path", lambda: p)
    log._PROFILE_CACHE.update(stamp=None, values=())

    ps.load()

    dupes = [l for l in capture if "listed more than once" in l]
    assert len(dupes) == 1, (
        f"profile_store.load() emitted its warning {len(dupes)} times. The logger is "
        f"re-entering itself: redact() -> _profile_secrets() -> load() -> log -> "
        f"redact() -> ...")


def test_the_reentrancy_guard_does_not_disable_redaction(capture, monkeypatch,
                                                         tmp_path):
    """The guard returns CACHED values while re-entered. Prove that normal (non-
    reentrant) logging still scrubs — i.e. the fix didn't quietly turn the net off."""
    from core import profile_store as ps

    p = tmp_path / "profile.yaml"
    p.write_text("version: 1\nfields:\n  pan: ABCDE1234F\n  dob: '1991-04-02'\n")
    monkeypatch.setattr(ps, "path", lambda: p)
    log._PROFILE_CACHE.update(stamp=None, values=())

    log.get_logger("core.autofill").info("typed 1991-04-02 into the box")
    assert "1991-04-02" not in capture[-1], "the reentrancy guard disabled redaction"
