"""
Obsidian vault as Claw's second brain.

Writes structured markdown notes (frontmatter + body + [[wikilinks]]) into the
Winterfell vault, appends to a daily log, and does lightweight keyword/graph
retrieval over existing notes so answers stay grounded in what Claw already knows.

No heavyweight deps — plain markdown so Obsidian's own graph/backlinks just work.
Retrieval stays TRANSPARENT on purpose: every fact Claw "knows" is a file he can
open, grep, and correct. That auditability is a product feature. The supermemory
backend once returned ZERO results for weeks and nobody noticed, because nobody
could see what it held.

--------------------------------------------------------------------------------
TIER 1 — the facts Claw writes for itself
--------------------------------------------------------------------------------
Tier 0 (core/profile.py) is who he IS: small, stable, always injected. Tier 1 is
what he SAYS as he goes: episodic, dated, and retrieved on relevance. Three rules
make Tier 1 trustworthy rather than a pile of stale claims:

1. PROVENANCE. Every fact note carries `value`, `source` (said / corrected / screen)
   and a DATE in its frontmatter. A fact with no provenance is a rumour.

2. SUPERSESSION — the thing plain files (and vector stores) get wrong. Ask a vector
   store "what are his priorities" and it hands back the 2024 answer and the 2026
   answer with equal confidence, and the model cannot tell which one is dead. So a
   new fact does not sit BESIDE the old one, it KILLS it: notes carry a `fact_key`
   (a stable topic slug), and a new note with the same key marks every older note
   with that key `status: superseded` + `superseded_by:`. Superseded notes are
   EXCLUDED from retrieval but stay on disk, greppable and reversible — stale facts
   are made visible (see `stale()`), never silently returned.

   Supersession fires only on an EXACT fact_key match. No fuzzy matching, no
   similarity threshold: killing a live fact by accident is worse than keeping a
   duplicate, and a rule the user can predict is a rule he can trust.

3. AUTO-CAPTURE READS ONLY WHAT HE SAID — never what the model answered. `observe()`
   extracts durable facts from HIS utterance. It is never given the reply. This is
   deliberate: the fast lane once fabricated a recruiter's name, company and job
   title out of nothing, and had auto-capture been reading answers, Claw would have
   filed that invention as a permanent fact about his life and repeated it back to
   him forever. A model's output is not evidence.
"""
import datetime
import pathlib
import re
import threading

from . import config

_SLUG_RE = re.compile(r"[^a-z0-9]+")
_WIKILINK_RE = re.compile(r"\[\[([^\]|]+)(?:\|[^\]]+)?\]\]")

# Noise words that add no retrieval signal (esp. recall phrasing like "according to my notes").
_STOPWORDS = {
    "the", "and", "for", "are", "was", "were", "what", "whats", "which", "who", "whom",
    "when", "where", "why", "how", "did", "does", "do", "you", "your", "yours", "our",
    "my", "mine", "me", "i", "we", "us", "about", "according", "notes", "note", "most",
    "more", "some", "any", "that", "this", "these", "those", "with", "from", "into",
    "have", "has", "had", "been", "being", "is", "of", "to", "in", "on", "at", "as",
    "it", "its", "be", "or", "an", "a", "tell", "know", "say", "said", "recall",
    "remember", "remind", "prefer", "preferred", "things", "stuff",
}


def _terms(query):
    return [t for t in _SLUG_RE.split(query.lower())
            if len(t) > 2 and t not in _STOPWORDS]


def _cfg():
    c = config.load()
    vault = pathlib.Path(c["vault_path"]).expanduser()
    notes = vault / c.get("notes_subdir", "claw")
    daily = vault / c.get("daily_subdir", "claw/daily")
    return vault, notes, daily


def _slug(title):
    return _SLUG_RE.sub("-", title.lower()).strip("-")[:80] or "note"


def _today():
    # local date; callers can override for tests
    return datetime.date.today().isoformat()


def _now():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def save_note(title, body, links=None, tags=None, source=None,
              fact_key=None, said_on=None):
    """
    Write a markdown note into the vault. Returns the file path.
    `links`    -> rendered as a Links section of [[wikilinks]] (Obsidian graph edges).
    `fact_key` -> the topic slug this note is the CURRENT truth for. Writing a note
                  with a fact_key supersedes every older note carrying the same key.
    `said_on`  -> the date the fact was stated (defaults to today).
    """
    _, notes_dir, _ = _cfg()
    notes_dir.mkdir(parents=True, exist_ok=True)
    links = links or []
    tags = tags or []
    said_on = said_on or _today()

    fm = ["---", f"title: {title}", f"created: {_now()}", "type: claw-note"]
    if tags:
        fm.append("tags: [" + ", ".join(tags) + "]")
    if source:
        fm.append(f"source: {source}")
    # PROVENANCE — a fact with no date and no source is a rumour.
    if fact_key:
        fm.append(f"fact_key: {fact_key}")
        fm.append(f"said_on: {said_on}")
        fm.append("status: active")
    fm.append("---")

    parts = ["\n".join(fm), "", f"# {title}", "", body.strip(), ""]
    if links:
        parts.append("## Related")
        parts.extend(f"- [[{l}]]" for l in links)
        parts.append("")

    path = notes_dir / f"{_slug(title)}.md"
    # avoid clobbering a different note with the same slug
    if path.exists() and title not in path.read_text():
        path = notes_dir / f"{_slug(title)}-{_now().replace(' ', '-').replace(':', '')}.md"
    path.write_text("\n".join(parts))
    if fact_key:
        supersede(fact_key, keep=path, on=said_on)
    append_daily(f"Saved note [[{title}]]" + (f" — {source}" if source else ""))
    # mirror into the configured memory index (supermemory when enabled) —
    # fire-and-forget, never blocks or breaks the save. Covers capture_fact too.
    _index_async(title, body.strip(), tags, path)
    return path


# ---------------------------------------------------------------------------
# Supersession — a 2026 fact must KILL a 2024 fact, not sit beside it.
# ---------------------------------------------------------------------------

_FM_RE = re.compile(r"^---\n(.*?)\n---", re.DOTALL)


def frontmatter(path):
    """{key: value} from a note's YAML frontmatter (flat scalars only). {} if none."""
    try:
        text = pathlib.Path(path).read_text(errors="ignore")
    except OSError:
        return {}
    m = _FM_RE.match(text)
    if not m:
        return {}
    out = {}
    for line in m.group(1).splitlines():
        if ":" in line and not line.startswith(("-", " ")):
            k, _, v = line.partition(":")
            out[k.strip()] = v.strip()
    return out


def fact_notes():
    """Every Tier 1 fact note (anything carrying a fact_key), as (path, frontmatter)."""
    _, notes_dir, _ = _cfg()
    if not notes_dir.exists():
        return []
    out = []
    for p in notes_dir.glob("*.md"):
        fm = frontmatter(p)
        if fm.get("fact_key"):
            out.append((p, fm))
    return out


def supersede(fact_key, keep, on=None):
    """
    Mark every OTHER note with this fact_key as superseded by `keep`.

    Non-destructive on purpose: the old note stays on disk with its full text and
    provenance, and gains `status: superseded` + `superseded_by` + `superseded_on`.
    It drops out of retrieval (see search()) but remains greppable and reversible —
    delete the two lines and it is live again. Returns the paths it retired.

    Only an EXACT fact_key match supersedes. Killing a live fact by mistake is worse
    than keeping a duplicate.
    """
    on = on or _today()
    keep = pathlib.Path(keep)
    retired = []
    for p, fm in fact_notes():
        if p == keep or fm.get("fact_key") != fact_key:
            continue
        if fm.get("status") == "superseded":
            continue
        try:
            text = p.read_text(errors="ignore")
            text = text.replace(
                "status: active",
                f"status: superseded\nsuperseded_by: {keep.name}\nsuperseded_on: {on}",
                1,
            )
            p.write_text(text)
            retired.append(str(p))
            _unlink_from(keep, fm.get("title", p.stem))
        except OSError:
            continue
    if retired:
        append_daily(
            f"Superseded {len(retired)} stale fact(s) about `{fact_key}` "
            f"-> [[{keep.stem}]]"
        )
    return retired


def _unlink_from(keeper, dead_title):
    """
    Cut the [[wikilink]] to a retired fact out of the note that replaced it.

    capture_fact() auto-links each new note to the notes it overlaps with (_SUGGEST),
    and a new fact overlaps most strongly with... the OLD VERSION OF ITSELF. So the
    live note was being written with "## Related — [[He uses Binance as his primary
    exchange]]" baked into its body. Retrieval then returns the LIVE note, the model
    reads "Binance" inside it, and the fact we just killed is speaking again from
    inside the mouth of the fact that killed it.

    Supersession already records the relationship in the frontmatter (superseded_by),
    which is the direction that should exist: forward, from dead to live. The backward
    link is pure contamination.
    """
    try:
        p = pathlib.Path(keeper)
        text = p.read_text(errors="ignore")
        out = "\n".join(
            ln for ln in text.splitlines()
            if f"[[{dead_title}]]" not in ln
        )
        if out != text:
            p.write_text(out)
    except OSError:
        pass


def stale():
    """
    The facts Claw has retired: [{title, fact_key, said_on, superseded_by, path}].
    Stale facts are made VISIBLE, never silently returned. This is what you grep
    when Claw tells you something you don't recognise.
    """
    out = []
    for p, fm in fact_notes():
        if fm.get("status") == "superseded":
            out.append({
                "title": fm.get("title", p.stem),
                "fact_key": fm.get("fact_key", ""),
                "said_on": fm.get("said_on", ""),
                "superseded_by": fm.get("superseded_by", ""),
                "path": str(p),
            })
    return sorted(out, key=lambda f: f.get("said_on", ""), reverse=True)


def current_facts():
    """The live Tier 1 facts, newest first — what Claw would actually tell you."""
    out = []
    for p, fm in fact_notes():
        if fm.get("status") == "superseded":
            continue
        out.append({
            "title": fm.get("title", p.stem),
            "fact_key": fm.get("fact_key", ""),
            "said_on": fm.get("said_on", ""),
            "source": fm.get("source", ""),
            "path": str(p),
        })
    return sorted(out, key=lambda f: f.get("said_on", ""), reverse=True)


def backfill():
    """
    Give a fact_key to fact notes written BEFORE supersession existed, then retire
    the duplicates.

    Without this, supersession only ever applies to facts stated from today onward:
    supersede() scans notes that HAVE a fact_key, so every pre-existing note is
    invisible to it and would outlive every correction forever — the exact "the 2024
    fact sits beside the 2026 one" failure, just grandfathered in.

    Idempotent (a note that already has a key is skipped) and non-destructive (older
    duplicates are marked superseded, not deleted). Returns (keyed, retired).
    Run once: .venv/bin/python -c "from core import memory; print(memory.backfill())"
    """
    _, notes_dir, _ = _cfg()
    if not notes_dir.exists():
        return [], []
    keyed = []
    for p in sorted(notes_dir.glob("*.md")):
        fm = frontmatter(p)
        if fm.get("fact_key") or "fact" not in fm.get("tags", ""):
            continue
        body = read_note(p, max_chars=400)
        key = _llm_key(body) or _heuristic_key(body)
        said = fm.get("said_on") or note_date(p) or _today()
        try:
            text = p.read_text(errors="ignore")
            text = text.replace(
                "\n---\n",
                f"\nfact_key: {key}\nsaid_on: {said}\nstatus: active\n---\n",
                1,
            )
            p.write_text(text)
            keyed.append({"path": str(p), "fact_key": key, "said_on": said})
        except OSError:
            continue

    # Same key, more than one live note -> newest wins, the rest are retired.
    retired, groups = [], {}
    for p, fm in fact_notes():
        if fm.get("status") != "superseded":
            groups.setdefault(fm["fact_key"], []).append((fm.get("said_on", ""), p))
    for key, notes in groups.items():
        if len(notes) < 2:
            continue
        newest = max(notes)[1]
        retired += supersede(key, keep=newest, on=_today())
    return keyed, retired


def _index_async(title, body, tags, path):
    """Best-effort index into the memory backend on a daemon thread."""
    def _do():
        try:
            from . import memory_backend
            memory_backend.get_backend().index_note(title, body, tags, str(path))
        except Exception:
            pass  # indexing must never break a save
    try:
        threading.Thread(target=_do, daemon=True).start()
    except Exception:
        pass


def capture_fact(text, tags=None, source="said", fact_key=None):
    """
    Store a durable fact stated by the user ("remember that ...") as a small note.
    Returns the file path. Title is derived from the fact's first clause.

    LATENCY: the note is written NOW with a cheap local fact_key, so the capture lane
    stays instant ("Got it, I'll remember that."). A background thread then asks the
    model for the real topic key and re-runs supersession — so "actually I use fixed
    lots now" retires "I prefer vol-scaled sizing" a second or two later, without the
    user ever waiting on a model call to be told his fact was saved.
    """
    text = text.strip()
    title = re.split(r"[.\n]", text, 1)[0].strip()
    title = (title[:70] + "…") if len(title) > 70 else title
    path = save_note(
        title=title or "Fact",
        body=f"{text}\n\n_Source: {source} · {_today()}_",
        links=_SUGGEST(text), tags=(tags or []) + ["fact"], source=source,
        fact_key=fact_key or _heuristic_key(text),
    )
    if not fact_key:
        _refine_key_async(path, text)
    return path


# ---------------------------------------------------------------------------
# fact_key derivation
#
# The key is the TOPIC a fact is about ("position-sizing", "ranger-demo"), not the
# fact itself. It is what makes supersession possible: same topic + newer date =
# the old one is dead. Two derivations:
#   * _heuristic_key  — instant, local, no model. Used so a write never blocks.
#   * _llm_key        — the real one. Runs on a background thread and corrects the
#                       heuristic, because "I use fixed lots now" and "I prefer
#                       vol-scaled sizing" share no keywords at all — a keyword key
#                       would file them as unrelated and keep BOTH, which is exactly
#                       the failure this whole mechanism exists to prevent.
# ---------------------------------------------------------------------------

_KEY_RE = re.compile(r"[^a-z0-9-]+")


def _heuristic_key(text):
    terms = sorted(_terms(text))[:3]
    return _KEY_RE.sub("-", "-".join(terms)).strip("-") or "fact"


_KEY_PROMPT = """You assign a stable TOPIC KEY to a fact about a user, so that a later
fact about the SAME TOPIC can replace it.

Reply with ONLY a short kebab-case key, 1-3 words, no punctuation, no explanation.

The key names the SUBJECT, never the value. Facts that could contradict each other
must get the SAME key:
  "I prefer vol-scaled position sizing"   -> position-sizing
  "I use fixed lots now"                  -> position-sizing
  "my demo is Friday at 3pm"              -> demo-schedule
  "the demo moved to Monday"              -> demo-schedule
  "I moved to Bangalore"                  -> location
  "I'm based in Hyderabad now"            -> location
"""


def _llm_key(text):
    """The model's topic key for a fact. None on any failure — never blocks a save."""
    try:
        from . import fast
        out = fast.chat(system=_KEY_PROMPT, user=text, timeout=30).strip().lower()
    except Exception:
        return None
    out = _KEY_RE.sub("-", out.splitlines()[0] if out else "").strip("-")
    return out[:40] or None


def _refine_key_async(path, text):
    """Replace the heuristic key with the model's, then re-run supersession."""
    def _do():
        key = _llm_key(text)
        if not key:
            return
        try:
            p = pathlib.Path(path)
            fm = frontmatter(p)
            old = fm.get("fact_key")
            if not old or old == key:
                return
            p.write_text(p.read_text(errors="ignore").replace(
                f"fact_key: {old}", f"fact_key: {key}", 1))
            supersede(key, keep=p, on=fm.get("said_on") or _today())
        except Exception:
            pass
    _spawn(_do)


def _spawn(fn):
    try:
        threading.Thread(target=fn, daemon=True).start()
    except Exception:
        pass


# ---------------------------------------------------------------------------
# TIER 1 AUTO-CAPTURE — the memories Claw writes without being asked
#
# Today Claw only remembers when told ("remember that ..."). Nobody narrates their
# own life to their assistant, so nothing gets remembered. observe() closes that.
#
# CONSERVATIVE BY CONSTRUCTION — a wrong or noisy memory is worse than none:
#   Gate 1 (free, local): the utterance must LOOK like a first-person durable
#     statement — "I prefer / I use / I've moved to / my X is". Questions, commands,
#     hypotheticals and anything about someone else are rejected without a single
#     token spent. This throws away >95% of turns for zero cost.
#   Gate 2 (background, model): the model must AGREE it is durable and worth keeping,
#     and hand back a normalised value + topic key. It is explicitly told to reject
#     the transient ("I'm tired", "that's annoying") and the momentary.
#   Both gates run on a daemon thread — auto-capture can never add latency to, or
#   break, a reply.
#
# AND IT ONLY EVER SEES HIS WORDS. observe() takes the QUERY. It is never handed the
# model's answer, because the model's answer is not evidence — see the module header.
# ---------------------------------------------------------------------------

# First-person declarative about HIMSELF.
#
# THE TWO GATES PULL IN OPPOSITE DIRECTIONS, ON PURPOSE. Gate 1 (this regex) exists to
# make auto-capture nearly free — it throws away the ~95% of turns that are obviously
# questions or commands, so we don't spend a model call on them. Gate 2 (the model) is
# what actually decides. So Gate 1 optimises for RECALL and Gate 2 for PRECISION:
# a false positive here costs one cheap call that answers SKIP; a false negative here
# is a fact silently lost forever, and nobody ever finds out.
#
# The first version of this regex had that backwards — it demanded "I switched" with no
# auxiliary between, so "I HAVE switched to ruff" matched nothing, and it allowed only
# one word between "my" and "is", so "my primary exchange is Hyperliquid" matched
# nothing either. It rejected every real fact it was shown. Hence the slack below:
# optional auxiliaries/adverbs after "I", and a multi-word subject after "my".
_DURABLE_RE = re.compile(
    # 1. Explicit present-tense preference/usage verbs: "I prefer", "I now use".
    r"\bi\s+(?:(?:have|had|has|am|now|just|recently|already|always|usually|never|also|"
    r"finally|still|only|generally|typically|mostly)\s+){0,3}"
    r"(?:prefer|like|love|hate|use|using|need|want|own|run|work|live|trade|build|"
    r"don'?t)\b"
    # 2. MORPHOLOGY, not vocabulary: any past tense / past participle after "I",
    #    "I have" or "I've". This is what catches "I have GONE back to flake8",
    #    "I've MIGRATED", "I REVERTED", "I SETTLED on" — verbs a hand-written list
    #    will never finish enumerating. The previous version listed the verbs, missed
    #    "gone", and silently dropped a fact that was meant to supersede another one.
    r"|\bi\s+(?:(?:have|had|'ve)\s+)?(?:\w+\s+){0,2}?\w+(?:ed|en|ne|wn|ung|ought|elt)\b"
    # 3. "my <thing, up to 4 words> is/are/was/…"
    r"|\bmy\s+(?:[\w-]+\s+){1,4}?(?:is|are|was|were|will be|moved|changed|becomes?)\b"
    # 4. "I'm based in …", explicit change markers.
    r"|\bi'm\s+[\w-]+"
    r"|\bfrom now on\b|\bgoing forward\b|\bno longer\b",
    re.IGNORECASE,
)

# Ephemeral ACTIONS, rejected before we spend a model call. Rule 2 above is morphological
# and therefore catches every past-tense verb, including "I ran the tests" and "I fixed
# the bug" — true first-person statements that are worth exactly nothing tomorrow. He is
# a heavy CLI user, so these are most of what he says; sending each one to Gate 2 would
# burn his Claude quota (which he ran dry once already today) to be told SKIP every time.
# Gate 2 would reject them anyway. This just stops us paying to ask.
_EPHEMERAL_RE = re.compile(
    r"\bi\s+(?:have\s+|had\s+|just\s+|'ve\s+)*"
    r"(?:ran|run|fixed|tried|created|made|deleted|removed|added|opened|closed|pushed|"
    r"pulled|committed|merged|tested|checked|restarted|killed|clicked|typed|saw|seen|"
    r"noticed|forgot|forgotten|finished|asked|said|told|read|wrote|written|copied|"
    r"pasted|renamed|refactored|debugged|looked|found|got|went)\b",
    re.IGNORECASE,
)

# Hard rejects: it OPENS as a question or an order, or it's hypothetical.
#
# NOTE WHAT IS *NOT* HERE: a trailing "?". It used to be, and it silently ate the most
# common shape of all — a fact with a question stapled to it. "I've switched to ruff
# for linting, it's way faster than flake8. Any gotchas?" is one sentence of durable
# fact and one of chit-chat, and the `\?$` rule threw away BOTH. People do not narrate
# their life in clean declaratives; they mention it on the way to asking something.
# That is the whole reason auto-capture exists instead of "remember that ...".
#
# It costs nothing to drop the rule: a PURE question ("what's my exchange?") is already
# rejected by the leading-interrogative guard below, and anything that slips past still
# has to satisfy _DURABLE_RE and then convince the model in Gate 2.
_NOT_A_FACT_RE = re.compile(
    r"^\s*(?:what|who|when|where|why|how|do|does|did|is|are|can|could|should|would|"
    r"will|remind|show|tell|find|search|look|open|run|write|make|build|fix|read|"
    r"click|type|explain|summari[sz]e)\b"
    r"|\b(?:if i|should i|would i|suppose|imagine|what if|maybe i|might)\b",
    re.IGNORECASE,
)

_SEEN = []          # recently observed utterances — a turn must not be filed twice
_SEEN_MAX = 40


def _gate(text):
    """Local, free pre-filter. True only for a plausible first-person durable fact."""
    t = (text or "").strip()
    if not (12 <= len(t) <= 400):
        return False
    if _NOT_A_FACT_RE.search(t):
        return False
    if _EPHEMERAL_RE.search(t):     # "I ran the tests" — true, and worthless tomorrow
        return False
    return bool(_DURABLE_RE.search(t))


_EXTRACT_PROMPT = """You decide whether something a user said is a DURABLE FACT about
him that an assistant should remember forever.

Reply with ONE line, exactly one of:
  SKIP
  FACT | <topic-key> | <the fact, one plain sentence, third person>

Keep it ONLY if it will still be true and still be useful in six months: a
preference, a decision, a tool or method he uses, a commitment, a status change, a
relationship, a deadline.

SKIP everything transient or momentary: moods, reactions, one-off observations,
questions, opinions about the conversation, anything about a third party rather than
him, and anything you are not sure about. When in doubt, SKIP — a wrong memory is
worse than no memory.

<topic-key> is kebab-case and names the SUBJECT, not the value, so a later
contradicting fact gets the same key (position-sizing, location, demo-schedule).

The user is usually ASKING YOU SOMETHING and mentioning the fact on the way past. Take
the durable part and ignore the question — the question is not the memory.

Examples:
  "I prefer vol-scaled position sizing over fixed lots"
    -> FACT | position-sizing | He prefers vol-scaled position sizing over fixed lots.
  "actually I've switched to fixed lots"
    -> FACT | position-sizing | He now uses fixed lots.
  "I'm so tired of this bug"                 -> SKIP
  "I've switched to ruff for linting, it's way faster. Any gotchas?"
    -> FACT | python-linter | He uses ruff for linting.
  "that's a nice colour"                     -> SKIP
  "what linter should I use?"                -> SKIP
"""


def observe(text):
    """
    Look at what the USER said this turn and, if a durable fact was learned, file it
    without being asked. Fire-and-forget: returns immediately, always. Never raises.

    Returns True if the utterance passed the local gate and an extraction was
    dispatched (NOT that a fact was written — the model still gets to say SKIP).
    """
    if not config.get("memory_autocapture", True):
        return False
    t = (text or "").strip()
    if not _gate(t):
        return False
    low = t.lower()
    if low in _SEEN:                      # one turn can build several prompts
        return False
    _SEEN.append(low)
    del _SEEN[:-_SEEN_MAX]
    _spawn(lambda: _extract(t))
    return True


def _extract(text):
    """Gate 2: ask the model whether this is really durable, then file it."""
    try:
        from . import fast
        out = fast.chat(system=_EXTRACT_PROMPT, user=text, timeout=30).strip()
    except Exception:
        return None
    line = next((l for l in out.splitlines() if l.strip()), "")
    if not line.upper().startswith("FACT"):
        return None                        # SKIP, or anything we don't understand
    parts = [p.strip() for p in line.split("|")]
    if len(parts) < 3 or not parts[1] or not parts[2]:
        return None
    key = _KEY_RE.sub("-", parts[1].lower()).strip("-")[:40]
    value = parts[2]
    if not key or len(value) < 8:
        return None
    try:
        # source="observed" — he said it in passing, Claw filed it. Distinguishable
        # from "said" (he explicitly asked for it) when he audits the vault later.
        return capture_fact(value, tags=["auto"], source="observed", fact_key=key)
    except Exception:
        return None


def note_date(path):
    """
    A note's date for recency reasoning in recall context: frontmatter
    `created:`/`date:` when present, else the file's mtime. '' when unknown —
    supermemory hits sometimes carry no path.
    """
    if not path:
        return ""
    try:
        p = pathlib.Path(path)
        head = p.read_text(errors="ignore")[:600]
        m = re.search(r"^(?:created|date):\s*(\d{4}-\d{2}-\d{2})", head, re.MULTILINE)
        if m:
            return m.group(1)
        return datetime.date.fromtimestamp(p.stat().st_mtime).isoformat()
    except Exception:
        return ""


def provenance(path):
    """
    A note's provenance for the prompt: "said 2026-06-15", "observed 2026-07-13",
    "2026-06-11" when only a date is known, "" when nothing is. This is what lets
    Claw say WHERE a fact came from and WHEN — and lets the model prefer the recent
    one when two notes disagree.
    """
    if not path:
        return ""
    fm = frontmatter(path)
    when = fm.get("said_on") or note_date(path)
    src = {"said": "said", "observed": "observed", "corrected": "corrected",
           "screen": "read from screen"}.get(fm.get("source", ""), "")
    if src and when:
        return f"{src} {when}"
    return when or ""


def read_note(path, max_chars=1200):
    """Return a note's body text (frontmatter stripped), capped."""
    try:
        text = pathlib.Path(path).read_text(errors="ignore")
    except OSError:
        return ""
    text = re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.DOTALL)
    return text.strip()[:max_chars]


def context_block(query, limit=5, per_note=900):
    """
    Build a grounded context block from the user's own notes for the recall lane.
    Returns (block_text, [titles]) — empty block if nothing relevant. Each note
    header carries its date (frontmatter or mtime) for recency reasoning.
    """
    try:
        from . import memory_backend
        hits = memory_backend.get_backend().query(query, k=limit)
    except Exception:
        hits = search(query, limit=limit)  # keep today's behavior no matter what
    if not hits:
        return "", []
    chunks, titles = [], []
    for h in hits:
        # vault hits carry a path -> read the full note; supermemory hits may
        # only carry the indexed snippet -> use that
        body = read_note(h["path"], max_chars=per_note) if h.get("path") else ""
        body = body or (h.get("snippet") or "")
        if body:
            date = note_date(h.get("path"))
            when = f" ({date})" if date else ""
            chunks.append(f"### {h['title']}{when}\n{body}")
            titles.append(h["title"])
    return "\n\n".join(chunks), titles


# late-bound to avoid import cycle with router's link suggester
def _SUGGEST(text):
    return [h["title"] for h in search(text, limit=3)]


def append_daily(line):
    """Append a timestamped bullet to today's daily log note."""
    _, _, daily_dir = _cfg()
    daily_dir.mkdir(parents=True, exist_ok=True)
    path = daily_dir / f"{_today()}.md"
    if not path.exists():
        path.write_text(f"---\ntype: daily\ndate: {_today()}\n---\n\n# {_today()}\n\n")
    with path.open("a") as fh:
        fh.write(f"- {datetime.datetime.now().strftime('%H:%M')} — {line}\n")
    return path


# Files that must NEVER come back as a retrieved "note" — ONE FACT, ONE HOME.
#
#  * the profile itself: it is already in EVERY prompt (Tier 0). Letting it also
#    surface as a search hit injects the same facts twice, and a 200-char snippet of
#    it can contradict the full block it sits next to.
#  * the OpenClaw identity mirrors: <vault>/claw/_openclaw/openclaw-USER.md and
#    -SOUL.md are copies of the file the profile was SEEDED from. They are frozen at
#    2026-04-29 and will drift the moment he edits his real profile. They are the
#    second home, and the second home is the one that lies.
#
# Note the OpenClaw *memory* mirrors (openclaw-mem-*.md) are NOT excluded — those are
# genuine project notes with no profile overlap.
_EXCLUDE_DEFAULT = ["claw/_openclaw/openclaw-USER.md", "claw/_openclaw/openclaw-SOUL.md"]


def _excluded(vault):
    out = set()
    try:
        from . import profile
        out.add(profile.path().resolve())
    except Exception:
        pass
    for rel in config.get("memory_exclude", _EXCLUDE_DEFAULT) or []:
        try:
            out.add((vault / rel).resolve())
        except Exception:
            continue
    return out


def _is_daily(path, daily_dir):
    """
    The daily log is an append-only JOURNAL OF ACTIONS, not knowledge — every line in
    it was written by append_daily() and reads "Saved note [[X]]" or "Superseded ...".

    It must never be retrieved, for two reasons. The retrieval value is zero: the real
    content lives in the notes those lines point AT. And the cost is not zero: the
    journal permanently records the TITLES of facts, including the ones later retired,
    so searching "which exchange do I trade on" pulled up a June line reading
    "Saved note [[He uses Binance as his primary exchange]]" — a fact that had been
    dead for weeks, quoted verbatim, with today's date on the file. A supersession
    mechanism that a log file can undo is not a supersession mechanism.

    The log stays on disk and stays readable. It just doesn't get to answer questions.
    """
    try:
        return daily_dir.resolve() in path.resolve().parents
    except OSError:
        return False


def search(query, limit=5, include_stale=False):
    """
    Lightweight retrieval: rank vault notes by keyword overlap with the query.
    Returns [{title, path, snippet, score}] for context injection / recall.

    SUPERSEDED FACTS ARE NOT RETURNED (unless include_stale). That is the point of
    the whole mechanism: a dead 2024 fact must not come back next to the live 2026
    one with equal confidence, leaving the model to guess. It stays on disk — see
    stale() — but it does not get to speak.
    """
    vault, _, daily_dir = _cfg()
    if not vault.exists():
        return []
    terms = _terms(query)
    if not terms:
        return []
    skip = _excluded(vault)
    hits = []
    for path in vault.rglob("*.md"):
        try:
            if path.resolve() in skip or _is_daily(path, daily_dir):
                continue
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        low = text.lower()
        if not include_stale and re.search(r"^status:\s*superseded", text, re.MULTILINE):
            continue
        if re.search(r"^type:\s*claw-profile", text, re.MULTILINE):
            continue        # a profile is Tier 0 wherever it lives — never a hit
        title = _title_of(text, path)
        title_low = title.lower()
        # body mentions + heavy boost for terms in the title or filename
        score = sum(low.count(t) for t in terms)
        score += 5 * sum(1 for t in terms if t in title_low)
        score += 3 * sum(1 for t in terms if t in path.stem.lower())
        if score:
            hits.append({
                "title": title,
                "path": str(path),
                "snippet": _snippet(text, terms),
                "score": score,
            })
    hits.sort(key=lambda h: h["score"], reverse=True)
    return hits[:limit]


def backlinks(title):
    """Find notes that [[link]] to `title` — the graph edges into a note."""
    vault, _, _ = _cfg()
    out = []
    for path in vault.rglob("*.md"):
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        for m in _WIKILINK_RE.finditer(text):
            if m.group(1).strip().lower() == title.strip().lower():
                out.append(str(path))
                break
    return out


def _title_of(text, path):
    m = re.search(r"^title:\s*(.+)$", text, re.MULTILINE)
    if m:
        return m.group(1).strip()
    m = re.search(r"^#\s+(.+)$", text, re.MULTILINE)
    return m.group(1).strip() if m else path.stem


def _snippet(text, terms, width=200):
    low = text.lower()
    for t in terms:
        i = low.find(t)
        if i >= 0:
            start = max(0, i - width // 2)
            return text[start:start + width].replace("\n", " ").strip()
    return text[:width].replace("\n", " ").strip()
