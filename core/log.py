"""
Structured logging for Claw Core — the replacement for ad-hoc `print(f"[claw] ...")`.

WHY THIS EXISTS
---------------
The core is ~56 `print()` calls deep. Prints have no level (you cannot turn the
noise down), no timestamps, no module attribution, and no way to be machine-read.
Worse, a print will happily put a secret on stdout, and stdout on a packaged build
goes wherever the launcher points it.

WHAT IT GUARANTEES
------------------
1. THE `[claw]` PREFIX IS PRESERVED. Every line still starts with `[claw] ` — the
   user greps for that, and packaging/log-tailing scripts key on it. Nothing that
   worked before breaks.
2. LEVELS. `log_level` in config.yaml, overridden by the `CLAW_LOG_LEVEL` env var.
3. SECRETS ARE NEVER LOGGED. Every record is run through a redacting filter before
   it is formatted — so redaction cannot be forgotten at a call site, which is the
   only kind of redaction that actually holds. It covers:
     * API keys and tokens by SHAPE (sk-…, sk-ant-…, Bearer …, ghp_…, AKIA…, JWTs)
     * anything under a sensitive KEY NAME (api_key, token, secret, password, …)
     * the structured profile store's fields — PAN, Aadhaar, DOB, bank account,
       IFSC, passport, card numbers. A leak there is a REAL one, so these are
       redacted by key name AND by shape, and `mask()` is provided for the cases
       where a call site holds the raw value.
   `.env` is never read or dumped here, and os.environ is never logged wholesale.

USAGE
-----
    from .log import get_logger
    log = get_logger(__name__)

    log.info("skills: %d active of %d", n_active, n_total)   # -> [claw] skills: 3 active of 5
    log.warning("skills unavailable (continuing without): %s", e)
    log.exception("job %s failed", job_id)                   # includes the traceback

Set CLAW_LOG_JSON=1 to emit one JSON object per line instead (for log shipping).
Lazy-format with %s args rather than f-strings: an f-string is evaluated even when
the level is off, and it also bypasses nothing — the filter still catches it, but
the interpolation cost is paid for nothing.
"""
import json
import logging
import os
import re
import sys
import threading
from logging.handlers import RotatingFileHandler

_PREFIX = "[claw] "
_CONFIGURED = False

# --------------------------------------------------------------------------
# Redaction.
#
# Two independent nets, because either alone is not enough:
#   * BY SHAPE  — catches a key that was pasted into a message with no key name
#                 around it ("auth failed for sk-ant-api03-XXXX").
#   * BY KEY NAME — catches a value with no recognizable shape ("dob: 1991-04-02",
#                 "account_number: 50100123456789"). A DOB looks exactly like any
#                 other date, so ONLY the key name can save it — which is why the
#                 profile fields must never be logged bare, and why mask() exists.
# --------------------------------------------------------------------------
REDACTED = "[REDACTED]"

# Field names whose VALUE is always sensitive. The profile-store fields (PAN, DOB,
# bank, …) are in here deliberately: another agent owns that store, and a leak from
# it is a real one.
SENSITIVE_KEYS = (
    # credentials
    "api_key", "apikey", "api-key", "token", "access_token", "refresh_token",
    "secret", "client_secret", "password", "passwd", "pwd", "authorization",
    "auth", "bearer", "session_key", "private_key", "credential", "credentials",
    # the structured profile store — identity + financial
    "pan", "pan_number", "aadhaar", "aadhar", "ssn", "nin",
    "dob", "date_of_birth", "birth_date", "birthdate",
    "passport", "passport_number", "licence", "license_number",
    "bank", "bank_account", "account_number", "acct", "iban", "ifsc", "swift",
    "sort_code", "routing_number", "upi", "upi_id",
    "card", "card_number", "cvv", "cvc", "pin", "expiry",
    "salary", "compensation",
)

_KEY_ALT = "|".join(sorted((re.escape(k) for k in SENSITIVE_KEYS), key=len, reverse=True))

# key: value / key = value / "key": "value"  (JSON, YAML, repr, f-string — all of them)
_KV_RE = re.compile(
    rf"""(?ix)
    (["']?\b(?:{_KEY_ALT})\b["']?)      # 1: the key, maybe quoted
    (\s*[:=]\s*)                        # 2: the separator
    (["']?)                             # 3: an opening quote, maybe
    ([^\s,;}}\)\]"']+)                  # 4: the value  <- redacted
    """
)

# Values that are recognizably secret on their own.
_SHAPE_RES = (
    re.compile(r"\bsk-ant-[A-Za-z0-9_\-]{8,}", re.I),          # Anthropic
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}", re.I),             # OpenAI-style
    re.compile(r"\b(?:ghp|gho|ghu|ghs|github_pat)_[A-Za-z0-9_]{16,}"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}"),            # Slack
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),                       # AWS key id
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}"),                  # Google
    re.compile(r"\bey[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]+"),  # JWT
    re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._\-]{8,}"),         # Authorization header
    re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b"),                  # Indian PAN
    re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}(?:[ -]?\d{4})?\b"),  # Aadhaar / card / acct
)


# --------------------------------------------------------------------------
# THE THIRD NET: the user's ACTUAL profile values.
#
# Key names and shapes cannot save you from the values that matter most. The
# user's date of birth is "1991-04-02" — that is indistinguishable from any other
# date. Their address is prose. Their CTC is a number. So:
#
#     log.info("typed %s into the box", value)     # value = the real DOB
#
# has no sensitive key name in it and no recognizable secret shape — both of the
# nets above sail straight past it, and the DOB lands in the log.
#
# core/profile_store.py knows the actual values, and which of its keys are
# sensitive. So we ask it, and scrub those literal strings out of every line.
# This is the same net profile_store.redact() puts under prompts and TTS; a log
# file is just one more egress, and it deserves the same one.
#
# Rules this must obey, because it is handling the crown jewels:
#   * NEVER log what it reads (no debug line here, ever).
#   * Fail OPEN on read errors but CLOSED on content: if the store can't be read
#     we simply have nothing to scrub — we must not crash the logger.
#   * Cheap: profile_store.load() re-reads and re-parses the YAML on every call,
#     so cache on (mtime, size) rather than paying that per log line.
#   * Only scrub values of length >= 4 — scrubbing "3" would blank out every
#     number in every log line.
# --------------------------------------------------------------------------
_PROFILE_CACHE = {"stamp": None, "values": ()}

# REENTRANCY GUARD — load-bearing, not defensive clutter.
#
# The cycle is real and it bites immediately: redact() -> _profile_secrets() ->
# profile_store.load() -> load() logs its "duplicate key" warning -> the formatter
# calls redact() -> _profile_secrets() -> load() -> ...
#
# It is not infinite (the mtime cache eventually fills and unwinds it), which is
# worse than if it were: it terminates, so nothing crashes, and the only symptom is
# that a single load() emitted the same warning ~100 times. Any module that log.py
# reads from can close this loop just by logging, so the guard belongs HERE, at the
# one place that does the reading.
#
# While re-entered we return the cached values. That is the safe direction: the only
# way to reach this line is from inside a log call that profile_store itself made,
# and profile_store never logs a VALUE — only key names and paths.
_LOADING = threading.local()


def _profile_secrets():
    """The user's sensitive profile VALUES, longest first. Never raises, never recurses.

    Note what this does NOT call: profile_store.load(). load() LOGS (a duplicated key
    is a warning), and a logger that logs while deciding how to log is the cycle
    described above. So the YAML is parsed here directly — a plain, silent read — and
    only profile_store's pure classifier (is_sensitive, which never logs) is reused.
    The reentrancy guard below stays as a belt: any future call into a module that
    logs would otherwise reopen the loop.
    """
    if getattr(_LOADING, "busy", False):
        return _PROFILE_CACHE["values"]
    try:
        _LOADING.busy = True
        import yaml

        from . import profile_store

        p = profile_store.path()
        stat = p.stat() if p.exists() else None
        stamp = (stat.st_mtime_ns, stat.st_size) if stat else None
        if stamp == _PROFILE_CACHE["stamp"]:
            return _PROFILE_CACHE["values"]

        data = yaml.safe_load(p.read_text()) or {}      # silent read — never load()
        fields = data.get("fields") or {}
        store = {"fields": fields,
                 "sensitive": [profile_store.canon(k)
                               for k in (data.get("sensitive") or [])]}
        values = tuple(sorted(
            (str(v) for k, v in fields.items()
             if v and len(str(v)) >= 4 and profile_store.is_sensitive(k, store)),
            key=len, reverse=True))          # longest first: don't leave substrings
        _PROFILE_CACHE.update(stamp=stamp, values=values)
        return values
    except Exception:
        return _PROFILE_CACHE["values"]      # stale is better than crashing the logger
    finally:
        _LOADING.busy = False


def redact(text):
    """Scrub secrets out of a string. Idempotent; never raises."""
    try:
        s = str(text)
    except Exception:
        return REDACTED
    s = _KV_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{m.group(3)}{REDACTED}", s)
    for rx in _SHAPE_RES:
        s = rx.sub(REDACTED, s)
    for value in _profile_secrets():         # the user's real DOB / address / CTC
        if value in s:
            s = s.replace(value, REDACTED)
    return s


def mask(value, keep=0):
    """
    Explicitly mask a value a call site is holding (a token, a PAN, an account no).

    Use this instead of trusting the filter when you KNOW the value is a secret —
    the filter is the safety net, not the plan.
        log.info("using key %s", mask(key, keep=4))   ->  [claw] using key ****3f9a
    """
    if value is None:
        return REDACTED
    s = str(value)
    if keep <= 0 or len(s) <= keep:
        return REDACTED
    return "*" * max(4, len(s) - keep) + s[-keep:]


def safe(obj):
    """
    Redact a dict/list for logging — by KEY NAME, recursively. This is what to use
    for anything that came out of the profile store or a config blob.
        log.debug("profile: %s", safe(profile))
    """
    lowered = {k.lower() for k in SENSITIVE_KEYS}
    if isinstance(obj, dict):
        return {
            k: (REDACTED if str(k).lower().replace("-", "_") in lowered else safe(v))
            for k, v in obj.items()
        }
    if isinstance(obj, (list, tuple)):
        return type(obj)(safe(v) for v in obj)
    if isinstance(obj, str):
        return redact(obj)
    return obj


class RedactingFilter(logging.Filter):
    """
    First of two nets. Runs on EVERY record, BEFORE %-interpolation, so it catches
    secrets that are already recognizable in the format string or in a single
    argument (including dict args, which are redacted by key name via safe()).

    It CANNOT catch a secret that only becomes recognizable once the args are
    interpolated into the message — `("%s: %s", "dob", "1991-04-02")` — because at
    filter time there is no `dob: …` pair anywhere yet. ClawFormatter closes that
    hole by redacting the composed line. Keep both: this one protects any handler
    someone attaches later, the formatter guarantees the line we actually print.
    """

    def filter(self, record):
        try:
            record.msg = redact(record.msg)
            if record.args:
                if isinstance(record.args, dict):
                    record.args = {k: redact(v) for k, v in safe(record.args).items()}
                else:
                    record.args = tuple(redact(a) if isinstance(a, str) else a
                                        for a in safe(record.args))
        except Exception:
            record.msg, record.args = REDACTED, ()   # fail CLOSED: never leak
        return True


# --------------------------------------------------------------------------
# Formatters
# --------------------------------------------------------------------------
class ClawFormatter(logging.Formatter):
    """
    Human-readable, and byte-compatible with what people already grep for:

        [claw] skills: 3 active of 5
        [claw] warning: skills unavailable (continuing without): bad yaml

    INFO gets no level word (that's what the old prints looked like); anything
    louder or quieter is labelled. The line ALWAYS starts with "[claw] ".

    REDACTION HAPPENS HERE, on the COMPOSED message — and that placement is the
    whole ballgame. `log.info("autofilling %s: %s", "dob", "1991-04-02")` has no
    secret in the format string and no secret in either argument taken alone: the
    `dob: 1991-04-02` pair only exists AFTER %-interpolation. A filter, which runs
    before interpolation, cannot see it. So the last thing that touches the line
    before it leaves the process is the thing that scrubs it.
    """

    def format(self, record):
        msg = redact(record.getMessage())
        if msg.startswith(_PREFIX):          # a migrated print that kept its prefix
            msg = msg[len(_PREFIX):]
        level = "" if record.levelno == logging.INFO else f"{record.levelname.lower()}: "
        out = f"{_PREFIX}{level}{msg}"
        if record.exc_info:
            out += "\n" + redact(self.formatException(record.exc_info))
        return out


class JsonFormatter(logging.Formatter):
    """One JSON object per line — CLAW_LOG_JSON=1. Still carries the [claw] tag."""

    def format(self, record):
        payload = {
            "ts": self.formatTime(record, "%Y-%m-%dT%H:%M:%S"),
            "level": record.levelname,
            "logger": record.name,
            "tag": "claw",
            "msg": redact(record.getMessage()),
        }
        if record.exc_info:
            payload["exc"] = redact(self.formatException(record.exc_info))
        return json.dumps(payload, default=str)


# --------------------------------------------------------------------------
# Wiring
# --------------------------------------------------------------------------
def _level():
    """CLAW_LOG_LEVEL wins over config `log_level`; default INFO."""
    raw = os.environ.get("CLAW_LOG_LEVEL")
    if not raw:
        try:
            from . import config
            raw = config.get("log_level")
        except Exception:
            raw = None
    name = str(raw or "INFO").upper()
    return getattr(logging, name, logging.INFO) if name.isalpha() else logging.INFO


def configure(force=False):
    """Idempotent. Attaches ONE handler to the `claw` logger; never touches root."""
    global _CONFIGURED
    if _CONFIGURED and not force:
        return logging.getLogger("claw")

    logger = logging.getLogger("claw")
    for h in list(logger.handlers):
        logger.removeHandler(h)

    handler = logging.StreamHandler(sys.stdout)   # stdout: same place prints went
    handler.setFormatter(
        JsonFormatter() if os.environ.get("CLAW_LOG_JSON") else ClawFormatter())
    handler.addFilter(RedactingFilter())          # belt: on the handler
    logger.addFilter(RedactingFilter())           # braces: on the logger
    logger.addHandler(handler)

    # A DURABLE log file the user can actually open. stdout goes wherever the
    # launcher points it — the Electron console, a login-item's void, a terminal —
    # so "what actually happened?" had no answer on a packaged build. This file is
    # owned by the core itself, so it exists no matter who started it. Same redaction
    # (a leak in a file is a real one) and rotation so it can't grow without bound.
    try:
        logdir = os.path.expanduser(os.environ.get("CLAW_LOG_DIR", "~/.claw/logs"))
        os.makedirs(logdir, exist_ok=True)
        fh = RotatingFileHandler(os.path.join(logdir, "core.log"),
                                 maxBytes=2_000_000, backupCount=3, encoding="utf-8")
        fh.setFormatter(
            JsonFormatter() if os.environ.get("CLAW_LOG_JSON") else ClawFormatter())
        fh.addFilter(RedactingFilter())
        logger.addHandler(fh)
    except Exception:
        pass   # file logging is best-effort — never break the core over a log path

    logger.setLevel(_level())
    logger.propagate = False                      # no duplicate lines via root
    _CONFIGURED = True
    return logger


def get_logger(name=None):
    """
    The one entry point.

        from .log import get_logger
        log = get_logger(__name__)      # -> logger "claw.router"
    """
    configure()
    if not name or name in ("core", "claw"):
        return logging.getLogger("claw")
    short = name.split(".")[-1]                   # "core.router" -> "router"
    return logging.getLogger(f"claw.{short}")
