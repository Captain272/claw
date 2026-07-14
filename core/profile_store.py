"""
The STRUCTURED profile — Claw's typed, keyed facts about its user.

WHY THIS IS NOT THE OTHER MEMORY. `core/memory.py` (vault notes) and
`core/context.py` hold PROSE: things Claw recalls and paraphrases. Paraphrase is
fine for "what did I decide about the lease". It is catastrophic for a form: a
memory that returns something *similar* to your phone number types the WRONG
PHONE NUMBER into a real job application, and you cannot un-submit an
application. So the facts that get TYPED live here instead, under three rules:

  1. KEYED, NOT SEARCHED.  `get("phone")` -> one value, or None. There is no
     "closest match", no embedding, no difflib, no fallback. The only thing done
     to a key is CANONICALIZATION ("Full Name" -> full_name), which is a rename,
     not a guess.
  2. MISSING NEVER DEGRADES INTO PLAUSIBLE.  An absent key returns None and the
     caller must stop and say "I don't have your PAN". Nothing in this module can
     ever synthesize a value.
  3. SENSITIVE VALUES NEVER REACH THE MODEL.  Claw speaks out loud, writes vault
     notes, and logs. A secret in a prompt leaks into all three. So the model is
     only ever shown the PLACEHOLDER `{{profile.pan}}`; `render()` swaps in the
     real value at type time, inside the process, on its way to the keyboard.
     See core/autofill.py — the model literally never receives the digits.

Store: ~/.claw/profile.yaml (0600), the same home as config.yaml/agents/skills.

    version: 1
    fields:
      full_name: Ada Lovelace
      email: ada@example.com
      pan: ABCDE1234F
    sensitive:            # keys forced sensitive on top of SENSITIVE_BY_DEFAULT
      - pan
    updated:
      email: 2026-07-13T10:02:11

Fail soft: a missing/corrupt store degrades to empty (Claw says it doesn't know),
never to an exception in a voice turn.
"""
import datetime
import os
import pathlib
import re
import threading

try:
    import yaml
except ImportError:  # pragma: no cover
    yaml = None

from . import config
from .log import get_logger

log = get_logger(__name__)

_LOCK = threading.Lock()

VERSION = 1

# The placeholder the MODEL is allowed to emit and see. The real value is
# substituted by render(), in-process, after the model is done.
PLACEHOLDER_RE = re.compile(r"\{\{\s*profile\.([a-z0-9_]+)\s*\}\}", re.IGNORECASE)


def path():
    """~/.claw/profile.yaml — resolved at call time so HOME overrides work (tests)."""
    p = config.get("profile_path") or "~/.claw/profile.yaml"
    return pathlib.Path(os.path.expanduser(str(p)))


# ── keys ──────────────────────────────────────────────────────────────────────

def canon(key):
    """
    Canonical form of a KEY — 'Full Name', 'full-name', ' FULL_NAME ' are all the
    same key. This is a rename, not a match: it cannot turn one key into a
    *different* key, so it can never hand back the wrong fact.
    """
    k = re.sub(r"[^a-z0-9]+", "_", str(key or "").strip().lower())
    return k.strip("_")


# Keys treated as sensitive unless the store says otherwise. Substring match on the
# canonical key, so `bank_account_number` and `current_salary` are both caught.
# Deliberately broad: over-hiding costs the model nothing (it works from
# placeholders anyway); under-hiding leaks a national ID into a TTS buffer.
SENSITIVE_BY_DEFAULT = (
    "pan", "aadhaar", "aadhar", "passport", "ssn", "social_security",
    "national_id", "tax_id", "dob", "date_of_birth", "birth", "address",
    "bank", "account_number", "ifsc", "routing", "iban", "card",
    "salary", "compensation", "ctc", "license", "licence", "visa",
    "password", "secret", "token", "otp", "pin",
)

# Keys Claw knows how to ask for and fill. Not a whitelist — any key can be
# stored — just the seed vocabulary the label mapper chooses from.
KNOWN_KEYS = (
    "full_name", "first_name", "last_name", "email", "phone",
    "linkedin", "github", "portfolio", "website",
    "current_company", "current_role", "years_experience",
    "notice_period", "expected_salary", "current_salary",
    "location", "city", "country", "postal_code", "address",
    "resume_path", "cover_letter", "work_authorization", "visa_status",
    "pan", "dob", "passport", "gender", "pronouns",
)


# ── load / save ───────────────────────────────────────────────────────────────

def _blank():
    return {"version": VERSION, "fields": {}, "sensitive": [], "updated": {}}


def duplicate_keys(text):
    """
    Keys listed more than once under `fields:`.

    YAML silently keeps the LAST duplicate. This file is hand-edited, and the
    values in it get TYPED INTO FORMS — so a `email:` accidentally listed twice
    means Claw confidently types the wrong address and never says a word. (That
    is not hypothetical: seeding this profile, a blank `github: ""` further down
    the file silently overrode the real URL above it.)

    A duplicated key is AMBIGUOUS, and this module does not guess. load() drops
    it, so Claw says "I don't have that" — loud and recoverable — instead of
    typing whichever one YAML happened to keep.
    """
    # NB: this module defines a public `set(key, value)`, which shadows the
    # builtin — hence plain dicts here rather than sets.
    counts, in_fields = {}, False
    for line in (text or "").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        if not line[:1].isspace():                 # a top-level block starts
            in_fields = stripped.startswith("fields:")
            continue
        if not in_fields or ":" not in stripped:
            continue
        # only direct children of `fields:` (two-space indent), not nested values
        if len(line) - len(line.lstrip()) > 2:
            continue
        key = canon(stripped.split(":", 1)[0])
        if key:
            counts[key] = counts.get(key, 0) + 1
    return sorted(k for k, n in counts.items() if n > 1)


def load():
    """The whole store. Never raises — a missing or corrupt file reads as empty."""
    if yaml is None:
        return _blank()
    p = path()
    try:
        if not p.exists():
            return _blank()
        text = p.read_text()
        data = yaml.safe_load(text) or {}
        if not isinstance(data, dict):
            return _blank()
    except Exception:
        return _blank()
    out = _blank()
    # An ambiguous key is not a fact. Drop it rather than let YAML's
    # last-one-wins pick a value to type into a form (see duplicate_keys).
    ambiguous = duplicate_keys(text)      # a list — `set` is shadowed in this module
    if ambiguous:
        # KEY NAMES only — never the values. That is why this logs `ambiguous` (a
        # list of key names) and the path, and nothing out of `fields`.
        log.warning("profile: %s listed more than once in %s — ignoring (ambiguous). "
                    "Fix the file: keep ONE line per key.",
                    ", ".join(sorted(ambiguous)), p)
    fields = data.get("fields") or {}
    if isinstance(fields, dict):
        for k, v in fields.items():
            if v is None:
                continue
            key = canon(k)
            if key in ambiguous:
                continue
            out["fields"][key] = str(v)
    sens = data.get("sensitive") or []
    if isinstance(sens, list):
        out["sensitive"] = [canon(k) for k in sens if canon(k)]
    upd = data.get("updated") or {}
    if isinstance(upd, dict):
        out["updated"] = {canon(k): str(v) for k, v in upd.items()}
    return out


def _save(store):
    """Atomic write, 0600 — this file holds a passport number."""
    if yaml is None:
        raise RuntimeError("PyYAML is required: pip install pyyaml")
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    tmp.write_text(yaml.safe_dump(store, sort_keys=False, allow_unicode=True))
    os.chmod(tmp, 0o600)
    tmp.replace(p)
    try:
        os.chmod(p, 0o600)
    except Exception:
        pass
    return p


# ── the exact lookup ──────────────────────────────────────────────────────────

def _present(value):
    """
    A key is KNOWN only if it holds a real value.

    An empty (or whitespace-only) field is NOT a value — it is a blank the user
    left for later, and it must read as absent everywhere. Without this, `has()`
    said True for a blank LinkedIn and `missing()` reported nothing missing, so
    autofill would have believed it knew the answer and typed an EMPTY STRING
    into the form — a silent wrong-fill, which is the very failure this module
    exists to prevent. Missing must never degrade into plausible, and a confident
    blank is the quietest kind of plausible.
    """
    if value is None:
        return False
    if isinstance(value, str) and not value.strip():
        return False
    return True


def get(key):
    """
    THE lookup. Returns the ONE value stored under `key`, or None.

    There is no second-best answer here and there never will be one. If you are
    tempted to add a fuzzy fallback, re-read the top of this file: the failure
    mode is a real phone number typed into a real application form.
    """
    k = canon(key)
    if not k:
        return None
    value = load()["fields"].get(k)
    return value if _present(value) else None


def has(key):
    return get(key) is not None


def keys():
    """Every KNOWN key, sorted. Blanks are omitted — they are placeholders, not
    facts. Values are NOT included, so this is safe to log."""
    return sorted(k for k, v in load()["fields"].items() if _present(v))


def declared_keys():
    """
    Every key the store DECLARES, including the ones left blank.

    keys() deliberately hides blanks (they aren't facts). But the label mapper needs
    them: a form asking "Certifications" should map to the `certifications` key and
    then report "I don't have your certifications" — a specific, actionable refusal.
    Without this it maps to nothing and Claw says the vaguer, less useful "I wasn't
    sure what that field wants". Same refusal either way — but one of them tells him
    exactly which fact to give me.
    """
    return sorted(load()["fields"].keys())


def missing(wanted):
    """The subset of `wanted` that the store does not KNOW — absent keys AND
    keys present but blank (see _present)."""
    have = load()["fields"]
    return [k for k in (canon(w) for w in wanted)
            if k and not _present(have.get(k))]


def _marks(key, marker):
    """
    Does `marker` match `key` on WORD boundaries?

    Matching on raw substrings was wrong in both directions, and it bit us: the
    marker "pan" matched `current_com·pan·y`, so Claw classified his EMPLOYER as a
    national ID. Over-hiding looks harmless — but sensitive keys are barred from the
    label mapper (an untrusted page must not steer a secret), so "Company" silently
    became unmappable. A security rule that misfires this easily stops being a
    security rule and starts being a bug.

    So: compare TOKENS. `pan` matches `pan` and `pan_number`, never `company`.
    Multi-word markers ("date_of_birth", "account_number") match as a contiguous
    run of tokens.
    """
    ktok = [t for t in canon(key).split("_") if t]
    mtok = [t for t in canon(marker).split("_") if t]
    if not mtok or len(mtok) > len(ktok):
        return False
    return any(ktok[i:i + len(mtok)] == mtok
               for i in range(len(ktok) - len(mtok) + 1))


def is_sensitive(key, store=None):
    """
    True when this key's value must never enter a prompt, a TTS buffer or a log.
    Explicit `sensitive:` list first, then the built-in defaults, then any extra
    markers from config (`profile_sensitive_extra`). Matched per-word — see _marks.
    """
    k = canon(key)
    store = store or load()
    if k in store["sensitive"]:
        return True
    extra = tuple(str(s).lower() for s in (config.get("profile_sensitive_extra") or []))
    return any(_marks(k, m) for m in SENSITIVE_BY_DEFAULT + extra)


def set(key, value, sensitive=None):  # noqa: A001 - the verb is right here
    """Store one fact. `sensitive=True` pins it sensitive even if the name doesn't say so."""
    k = canon(key)
    if not k:
        raise ValueError("empty key")
    with _LOCK:
        store = load()
        store["fields"][k] = str(value)
        store["updated"][k] = datetime.datetime.now().isoformat(timespec="seconds")
        if sensitive and k not in store["sensitive"]:
            store["sensitive"].append(k)
        if sensitive is False and k in store["sensitive"]:
            store["sensitive"].remove(k)
        _save(store)
    return k


def unset(key):
    k = canon(key)
    with _LOCK:
        store = load()
        gone = store["fields"].pop(k, None) is not None
        store["updated"].pop(k, None)
        _save(store)
    return gone


# ── the model-facing view (this is the security boundary) ─────────────────────

def mask(value):
    """A value rendered unreadable but recognizable — for the USER's eyes (and the
    on-screen plan), never a substitute for the real thing."""
    v = str(value or "")
    if len(v) <= 4:
        return "•" * len(v)
    return v[:2] + "•" * (len(v) - 4) + v[-2:]


def placeholder(key):
    return "{{profile." + canon(key) + "}}"


def model_value(key, store=None):
    """
    What the MODEL is allowed to be told this key is.
      * non-sensitive -> the real value (a name or a github handle is not a secret)
      * sensitive     -> the PLACEHOLDER only. The digits stay in this process.
      * absent        -> None (and the caller must say so out loud, not invent it)
    """
    k = canon(key)
    store = store or load()
    v = store["fields"].get(k)
    if not _present(v):          # a blank is MISSING, not a known-empty value
        return None
    return placeholder(k) if is_sensitive(k, store) else v


def model_block(only=None):
    """
    The profile block that may be pasted into a prompt. Sensitive keys appear by
    NAME with their placeholder — enough for the model to plan a fill, useless to
    anything that leaks. Callers can hand this to an LLM without thinking.
    """
    store = load()
    ks = [canon(k) for k in only] if only else sorted(store["fields"])
    lines = []
    for k in ks:
        v = model_value(k, store)
        if v is None:
            continue
        lines.append(f"{k}: {v}")
    return "\n".join(lines)


class MissingKey(KeyError):
    """A template referenced a key the store does not have. Never guess — ask."""

    def __init__(self, key):
        self.key = canon(key)
        super().__init__(self.key)


def render(template):
    """
    Substitute `{{profile.x}}` -> the REAL value. This is the ONLY place a
    sensitive value is materialized, and it happens on the way to the keyboard,
    after every model call is over.

    Raises MissingKey when the template names a key we don't have — because the
    alternative (leaving the placeholder in, or filling in something plausible)
    means typing garbage into a form the user is about to submit.
    """
    store = load()
    out, last = [], 0
    for m in PLACEHOLDER_RE.finditer(str(template)):
        k = canon(m.group(1))
        v = store["fields"].get(k)
        # A BLANK IS MISSING — the same rule get()/has()/missing() enforce, applied
        # at the one place it can actually do damage. `notice_period: ""` used to
        # render to "" and get TYPED, so Claw would silently answer a form question
        # with an empty string instead of admitting it doesn't know. A confident
        # blank is the quietest kind of fabrication; it must raise, like an absent
        # key, and let the caller say "I don't have that".
        if not _present(v):
            raise MissingKey(k)
        out.append(template[last:m.start()])
        out.append(v)
        last = m.end()
    out.append(str(template)[last:])
    return "".join(out)


def redact(text):
    """
    Belt-and-braces: strip any sensitive VALUE that made it into a string bound
    for a prompt, a log or the TTS. render() is the boundary; this is the net
    under it, for the day someone forgets.
    """
    store = load()
    s = str(text or "")
    for k, v in store["fields"].items():
        if v and len(str(v)) >= 4 and is_sensitive(k, store):
            s = s.replace(str(v), placeholder(k))
    return s


def summary():
    """Human-readable inventory: what Claw knows, without printing the secrets."""
    store = load()
    if not store["fields"]:
        return "Your profile is empty — nothing for me to fill forms with yet."
    lines = []
    for k in sorted(store["fields"]):
        v = store["fields"][k]
        lines.append(f"  {k}: {mask(v) if is_sensitive(k, store) else v}")
    return "\n".join(lines)


if __name__ == "__main__":
    # quick check:  .venv/bin/python -m core.profile_store
    print("store:", path())
    print(summary())
    print("\nkeys:", keys())
    print("\nMODEL-FACING BLOCK (this is what an LLM would receive):")
    print(model_block() or "  (empty)")
