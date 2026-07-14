"""
Tier 0 memory — the always-on profile.

THE PROBLEM THIS SOLVES (in the user's words): "Every time I start a Claude console
I have to introduce myself, my profile, my ideas, my priorities, my details, project
status."

That is not a retrieval problem. His identity, priorities and active projects are
SMALL (1-3KB) and STABLE. You do not run a vector query to remember your own name.
So they are not searched for — they are simply THERE, in the system prompt, on every
turn of every lane, unconditionally. `core/context.py` injects this block before it
injects anything else, and it is the last thing to be trimmed.

WHERE IT LIVES — <vault>/USER.md (config `user_profile_path`).

  The vault, not ~/.claw/, and not ~/.openclaw/workspace/:
  * The vault is already the canonical memory (AGENTS.md rule 4) and is the one
    place he actually opens, reads and edits (Obsidian). A profile he can't see is
    a profile he won't correct, and an uncorrected profile rots.
  * ~/.claw/ is dotfile territory — invisible, un-greppable in his editor.
  * ~/.openclaw/workspace/USER.md is OPENCLAW's file, not Claw's. Claw already got
    burned seeding identity from that directory: IDENTITY.md called Claw "the lobster
    in the shell" and the emoji leaked into replies (see config.yaml). Claw must own
    its own profile. That file is now a SOURCE we seeded from, once — not a home.

ONE FACT, ONE HOME. Facts in two files diverge, and then nobody knows which one Claw
actually used. Two homes already disagreed before this module existed: OpenClaw's
USER.md claims AWS SAA-C03 as earned; CANDIDATE_PROFILE.md says it was only a practice
exam. That is exactly the failure mode. So:
  * this file is the ONLY home for identity/priorities/projects/style/preferences;
  * memory.search() EXCLUDES it and its old mirrors from retrieval (core/memory.py),
    so a profile fact can never come back a second time as a "note" and disagree
    with itself;
  * episodic, dated things ("the demo is Friday") are NOT profile — they are Tier 1
    fact notes under <vault>/claw/, with provenance and supersession.

HONESTY. The block ends with a hard rule: if a fact about him is not in the profile
and not in his notes, Claw says it doesn't know. Missing must never degrade into
plausible — the fast lane already fabricated a recruiter's name, company and job
title for a message it had never seen, and memory must not repeat that failure with
his life.
"""
import datetime
import pathlib
import re

from . import config

# Sections are trimmed from the BOTTOM when over budget, never mid-sentence, and
# Identity is never dropped — a half-delivered identity is worse than a long one.
_SECTION_RE = re.compile(r"^##\s+", re.MULTILINE)

_CACHE = {"path": None, "mtime": None, "text": ""}


def path():
    """
    The profile's single home. `user_profile_path`, else <vault>/USER.md.

    NOT `profile_path` — that key belongs to core/profile_store.py, which is a
    different thing on purpose: it holds TYPED, KEYED facts (phone, full_name) that
    get typed into real forms, where a paraphrase is catastrophic. This module holds
    the PROSE Claw reasons with. They are complementary, and they must not fight over
    a config key: YAML is last-key-wins, so a collision here would silently point one
    of them at the other's file — which is exactly what it did before this rename.
    """
    c = config.load()
    p = c.get("user_profile_path")
    if p:
        return pathlib.Path(p).expanduser()
    return pathlib.Path(c["vault_path"]).expanduser() / "USER.md"


def exists():
    return path().exists()


def read():
    """The raw profile text ("" when there isn't one). mtime-cached.

    The cache keys on mtime, NOT on a module-level "loaded once" flag. The old
    context._SEED_CACHE never invalidated, so editing your own profile did nothing
    until you restarted Claw — which is a good way to teach someone their profile
    is fake. Edit USER.md in Obsidian, and the next reply uses it.
    """
    p = path()
    try:
        mtime = p.stat().st_mtime
    except OSError:
        _CACHE.update({"path": None, "mtime": None, "text": ""})
        return ""
    if _CACHE["path"] == str(p) and _CACHE["mtime"] == mtime:
        return _CACHE["text"]
    try:
        text = p.read_text(errors="ignore")
    except OSError:
        text = ""
    _CACHE.update({"path": str(p), "mtime": mtime, "text": text})
    return text


def _strip_frontmatter(text):
    return re.sub(r"^---\n.*?\n---\n", "", text, count=1, flags=re.DOTALL).strip()


# Sections that must survive any budget. Matched on the heading, case-insensitively.
#
# WHY THESE TWO. Trimming drops trailing sections, and "Disputed" sits LAST in USER.md
# — so the first thing an over-budget profile would silently delete is the section that
# says "his AWS cert is disputed, do not state it as fact". The profile is currently
# 2852 chars against a 3000 cap: the moment he fills in his three ⬜ priorities, it goes
# over, and Claw starts confidently claiming a certification he may never have earned.
# A budget rule that quietly removes the anti-fabrication rules is a fabrication bug
# with a delay fuse. Identity is protected for the same reason skills.py never trims an
# always_on skill: a half-delivered identity is worse than a long one.
_PROTECTED = ("identity", "disputed")


def _protected(section):
    head = section.lstrip("# ").strip().lower()
    return any(head.startswith(p) for p in _PROTECTED)


def _budgeted(text, cap):
    """
    Trim to `cap` chars by dropping WHOLE sections, never by cutting a sentence in
    half. A truncated bullet ("Don't ask for confirm") reads as an instruction and
    gets obeyed as one, so the block only ever shrinks in units the model can still
    parse.

    Protected sections (_PROTECTED) are emitted whatever the budget says; the ones
    that get dropped are the merely-useful ones in the middle. Over budget, Claw would
    rather forget his working style than forget what he must not claim.
    """
    if len(text) <= cap:
        return text
    parts = _SECTION_RE.split(text)
    if len(parts) <= 1:
        return text[:cap].rsplit("\n", 1)[0]
    head, sections = parts[0], ["## " + s for s in parts[1:]]

    keep = [s for s in sections if _protected(s)]
    used = len(head) + sum(len(s) for s in keep)

    out, dropped = [head], False
    for s in sections:
        if _protected(s):
            out.append(s)
            continue
        if used + len(s) > cap:
            dropped = True
            continue                      # skip it — but keep scanning for protected
        out.append(s)
        used += len(s)
    if dropped:
        out.append(f"\n[profile over {cap} chars — some sections dropped. Trim USER.md.]\n")
    return "".join(out)


# PRECEDENCE. The profile is the AUTHORITY on him; everything else in the prompt is
# supplementary. This has to be said out loud, because position works against it.
#
# MEASURED, not guessed: for "what am I currently working on?", the profile sits at
# char 1148 of a 6771-char prompt (16% in), while the retrieved vault notes land at
# 6303 — the very last thing before the question — and the live screen block is
# appended after even that. The model reached for the tail: it answered "you're in
# Cursor on the Claw repo, and Obsidia is in launch phase" (both true, both from the
# notes/screen) and never mentioned Hamhey, which is in the profile and nowhere else.
# It passed on some runs and failed on others, purely on which context won.
#
# A memory that is right SOMETIMES is worse than one that is never right, because you
# learn to trust it. Retrieved notes are EPISODIC and PARTIAL — they are what he
# happened to say once, not the standing truth about his life. They must never quietly
# outrank the profile on a question the profile answers.
_PRECEDENCE = (
    "\nThis profile is the AUTHORITATIVE source for who he is, what he is working on, "
    "his priorities, and how he wants to be treated. Notes retrieved from his vault and "
    "anything visible on his screen are supplementary and PARTIAL — they show a slice of "
    "one moment, not the standing truth. When the question is about HIM — his identity, "
    "his projects, his priorities, his preferences — answer from THIS profile, and use a "
    "note or the screen only to ADD detail to it, never to replace or contradict it. "
    "If the profile lists several projects, name them all; do not narrow to whichever "
    "one a note or his current window happens to mention."
)

# The one rule that outranks everything else in the block.
_HONESTY = (
    "\nIf a fact about him is NOT in this profile and NOT in his notes below, you "
    "do not know it — say so plainly. Never guess a name, a date, a company, a "
    "number or a status about his life. Missing must never become plausible."
)


def block():
    """
    The Tier 0 system-prompt section, budgeted to `user_profile_max_chars` (3000).
    "" when there is no profile — callers concatenate unconditionally.
    """
    text = _strip_frontmatter(read())
    if not text:
        return ""
    cap = int(config.get("user_profile_max_chars", 3000))
    return (
        "=== WHO YOU ARE TALKING TO (always true — this is not a search result) ===\n"
        + _budgeted(text, cap)
        + "\n"
        + _PRECEDENCE
        + _HONESTY
    )


def reminder():
    """
    A one-line restatement of the profile's authority, emitted AFTER the retrieved notes
    (core/context.py).

    Position is the whole reason this exists. The profile is early in the prompt and the
    notes and screen are last, and last is what the model reaches for. Saying "the
    profile wins" only inside the profile is saying it in the place least likely to be
    read at answer time. So it is said again, at the bottom, where the competition is.
    """
    return (
        "Reminder: the profile at the top is the authority on who he is, what he is "
        "working on, and what he prefers. The notes and screen above are partial "
        "snapshots — they add detail, they never override it."
    )


# ---------------------------------------------------------------------------
# Seeding
#
# Seeded ONCE, from facts that are genuinely in this repo (~/.openclaw/workspace/
# USER.md, CANDIDATE_PROFILE.md, the vault, config.yaml). Nothing here is invented.
# Where the sources DISAGREE or are simply unknown, the line is left as an explicit
# ⬜ blank for him to fill — an honest gap beats a confident guess, which is the
# whole point of this feature.
# ---------------------------------------------------------------------------

_SEED = """---
type: claw-profile
updated: {today}
---

# USER.md — who Abhijeeth is

> **Claw's Tier 0 memory.** This file is injected into EVERY reply, on every lane,
> unconditionally — no search, no embeddings. It is the SINGLE home for these facts:
> if something here is also true somewhere else, delete it there.
> Keep it under ~3000 characters. Episodic things ("the demo is Friday") do NOT go
> here — say "remember that ..." and Claw files them under `claw/` with a date.
> **⬜ = unknown or disputed. Fill these in — Claw will not guess them.**

## Identity
- Lopinti Abhijeeth Baba — goes by **Abhijeeth** (he/him)
- Andhra Pradesh, India; relocating to HSR Layout, Bangalore
- Timezone: Asia/Kolkata (IST, UTC+5:30)
- Machine: Mac mini, Apple Silicon, macOS
- Email: support@hamhey.com (work) · GitHub: captain272 · X: @CaptainAbhijee1
- B.Tech CSE, RGUKT (2019–2023)

## Active projects
- **Hamhey** — relocation platform. He is founding engineer & CTO. React + FastAPI
  + Postgres. Shipped MVP in 8 weeks; $100k funding; 500+ MAU.
- **Obsidia** — real-time Solana trading intelligence; his commercial product.
  Built on a backtested SOL-PERP system + AI analyst layer.
- **Claw** — this voice copilot. Python core + Electron app. The repo directory is
  called `job-radar` for historical reasons; the product is Claw.
- **Trading systems** — multi-signal confluence, backtesting, risk, market
  microstructure.

## Priorities, in order
1. ⬜
2. ⬜
3. ⬜
_(Claw injects these on every turn. Order them and it will act on that order.)_

## Working style
- Terse and direct. No filler, no hedging, no repeated warnings, no lecturing.
- Lay options out as a short table with tradeoffs, then recommend one. He picks fast.
- Low friction tolerance: if a task has three steps and step 3 is inferable, do all
  three. Don't stop to ask.
- Senior full-stack with founding-engineer reach. Never explain basics.
- He thinks in products, not features: "what does the user see?"

## Preferences
- **Keyless, and this is not negotiable.** Claw drives the local `claude` CLI on his
  own subscription. NEVER add an API key or an external LLM provider — he has
  forcefully rejected that.
- Trading: prefers vol-scaled position sizing over fixed lots. _(said 2026-06-15)_
- ⬜

## Don't
- Don't end with "let me know if you'd like me to…" — propose the next step, or stop.
- Don't ask for confirmation on local, reversible actions.
- Don't repeat a safety warning he has already acknowledged.

## Disputed — do not state these as fact until resolved
- ⬜ **AWS SAA-C03**: his OpenClaw profile claims it as earned; CANDIDATE_PROFILE.md
  says it was only a practice exam / "expected Dec 2024". Claw will not claim it
  either way. Delete the wrong one.
- ⬜ **Current job-search status**: CANDIDATE_PROFILE.md targets remote/India-eligible
  roles at a $60K+ floor, but he is also CTO at Hamhey. Say which is live.
"""


def ensure():
    """
    Create the profile at its home if it isn't there. Never overwrites — an existing
    USER.md is HIS file, and silently rewriting a user's profile is unforgivable.
    Returns (path, created: bool).
    """
    p = path()
    if p.exists():
        return p, False
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(_SEED.format(today=datetime.date.today().isoformat()))
    return p, True


def blanks():
    """The ⬜ lines still unfilled — what Claw admits it does not know about him."""
    return [ln.strip() for ln in read().splitlines() if "⬜" in ln]
