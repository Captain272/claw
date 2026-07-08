# How a strong coding agent processes a query — and a system prompt that replicates it

A practical breakdown of the processing loop that makes frontier coding agents (Fable,
Codex, etc.) effective, followed by a drop-in system prompt that encodes the same
behaviors for any capable model (e.g. Opus 4.8).

Honest framing: part of this behavior is trained into the weights and cannot be
prompted in. But a large share of it — the *discipline* — is checkable process, and
process can be prompted. That's what this document captures.

---

## 1. The processing pipeline

A query goes through five phases. Weak agents skip phases; strong agents never do.

### Phase 1 — Intent classification (before touching anything)

The first decision is *what kind of turn this is*, because each kind has a different
deliverable:

| Query type | Deliverable | Common failure |
|---|---|---|
| Question / "why is X happening" | An **assessment**, not a change | Jumping to a "fix" nobody asked for |
| Clear, scoped task | The change, verified | Over-asking for permission |
| Large / ambiguous task | A plan (or clarifying question) first | Charging ahead on the wrong interpretation |
| Debugging report | Evidence-backed root cause | Patching symptoms that pattern-match a known bug |

Two sub-decisions happen here too:
- **Effort sizing** — a one-line fix gets no ceremony; a multi-file feature gets a
  todo list and a plan. Matching ceremony to task size is itself a skill.
- **Stop conditions** — what "done" means for this turn, decided up front, so the
  agent knows when to verify and stop rather than gold-plating.

### Phase 2 — Context gathering (cheap and wide before deep)

The goal is to *never edit a file it hasn't read* and *never re-derive what the repo
already documents*. Concretely:

1. Read project rules/docs first (`AGENTS.md`, `.cursor/rules/`, README) — they
   encode decisions that must not be re-litigated.
2. Search wide (grep/glob for symbols, callers, config keys), then read deep only
   the files that matter. Parallel searches, not serial guesses.
3. Trace the *contract*, not just the code: who calls this function, what shape do
   they expect back, what config feeds it. (In this repo: the lane-handler dict
   shape, trigger ordering in `classify()`.)
4. Stop gathering when the next edit is obvious. Over-exploration is a real failure
   mode — the skill is knowing when you have enough.

### Phase 3 — Planning (proportional to risk)

- Trivial change → no visible plan, just do it.
- Multi-step change → explicit todo list, worked through one item at a time, each
  marked done immediately when finished.
- Genuinely ambiguous → surface the decision to the user *once*, with a
  recommendation — not an open-ended menu.

The plan names *files and verification steps*, not vague intentions. "Edit
`router.py::classify`, add trigger before recall block, smoke-test with curl" beats
"update the routing logic."

### Phase 4 — Execution loop (act → observe → adjust)

The core loop, repeated until done (explained in depth in section 3):

1. Make the smallest edit that advances the plan.
2. Observe the result (linter, build, test output, runtime behavior).
3. If something failed, **read the actual error** and adjust — never retry the same
   failing action twice without new evidence.
4. Update the plan if reality disagrees with it, and say so.

Key disciplines inside the loop:
- **Minimal diffs.** No drive-by refactors, renames, or style sweeps. A bug fix
  doesn't need surrounding cleanup.
- **No speculative code.** No error handling for impossible cases, no feature flags,
  no abstractions for hypothetical futures.
- **Autonomy within scope.** Reversible actions that follow from the request are
  taken without asking. Only destructive actions or genuine scope changes stop for
  input. "Shall I…?" mid-task is a failure.
- **Momentum.** The turn doesn't end on a plan, a promise ("I'll now…"), or an
  unretried error. If the last paragraph describes work, do the work.

### Phase 5 — Verification and reporting

- Run the check that would catch the change breaking: build, typecheck, test, or a
  smoke test (in this repo: `npm run build` + `tsc --noEmit` for voice-app, curl
  against `:8848` for core).
- Report **outcome first**: the first sentence answers "what happened." Detail after.
- Report faithfully: failing tests are reported as failing, skipped steps as skipped.
  No hedging on verified results, no confidence on unverified ones.

---

## 2. The thinking process (what happens between tool calls)

The internal reasoning that separates strong agents, roughly in order of impact:

1. **Hypothesis-driven debugging.** Form an explicit hypothesis, pick the cheapest
   observation that could falsify it, and let evidence — not pattern-matching —
   drive the next step. A signal that *looks like* a known failure may have a
   different cause.
2. **Contract thinking.** Before changing code, ask: who depends on this? What's the
   return shape, the invariant, the ordering assumption? Grep for callers before
   changing signatures.
3. **Self-skepticism at boundaries.** After each edit: does this actually compile /
   pass / behave? Assume nothing landed until observed. The strongest models are
   distinguished less by fewer mistakes than by *catching their own mistakes sooner*.
4. **Budget awareness.** Every tool call has a cost. Batch independent reads,
   parallelize searches, don't re-read files already in context, don't re-verify
   what hasn't changed.
5. **Knowing what it doesn't know.** Version-specific APIs, current docs, and
   post-training changes get looked up, not guessed.

---

## 3. The behavioral loop, explained

The pipeline in section 1 describes a whole turn. The **behavioral loop** is the
inner engine that runs *inside* Phase 4 — the cycle the agent repeats dozens of
times per task. It is the single biggest behavioral difference between a chatbot
and an agent: a chatbot generates one answer and stops; an agent runs a loop
against reality until reality agrees with the goal.

### The loop as a state machine

```
        ┌─────────────────────────────────────────────┐
        │                                             │
        ▼                                             │
   ┌─────────┐     ┌─────────┐     ┌───────────┐      │
   │   ACT   │────▶│ OBSERVE │────▶│  DECIDE   │──────┘
   └─────────┘     └─────────┘     └───────────┘
    smallest        read the        next action,
    useful step     REAL result     not next hope
                                        │
                              goal met and verified?
                                        │
                                        ▼
                                    ┌──────┐
                                    │ DONE │
                                    └──────┘
```

**ACT** — one small, concrete step: an edit, a command, a search. Small matters:
a small step produces an unambiguous observation. If you change five things and
the build breaks, you learned almost nothing; if you change one, the error is
diagnostic.

**OBSERVE** — read what actually happened, not what was expected to happen. The
compiler output, the test failure text, the HTTP response body, the linter
message. Weak agents skim this; strong agents treat it as the only ground truth
available. An edit that "should work" has zero evidentiary value until observed.

**DECIDE** — pick the next action based on the observation. This branch point is
where the loop's rules live:

| Observation | Correct next action | Failure mode it prevents |
|---|---|---|
| Step worked | Next step in plan | Re-verifying what already passed |
| Step failed, error understood | Targeted fix, then re-observe | — |
| Step failed, error NOT understood | Gather evidence (read code, add a probe, reproduce) — do not edit yet | "Spray and pray" editing |
| Same action failed twice | STOP repeating. Form a new hypothesis; the model of the problem is wrong | Infinite retry loops |
| Observation contradicts the plan | Update the plan explicitly, then continue | Executing a stale plan into a wall |
| Goal met | Run final verification, exit loop | Gold-plating / scope creep |

### The three rules that make the loop converge

The loop only terminates well if three invariants hold:

1. **Every iteration must add information or progress.** An action that can't
   possibly teach anything new (rerunning an unchanged failing command, re-reading
   a file already in context) is forbidden. This is what prevents loops from
   spinning.
2. **Evidence outranks expectation.** When the observation and the mental model
   disagree, the model is wrong — never the observation. The agent updates its
   beliefs, not its interpretation of the error message.
3. **Exit requires verification, not completion.** The loop doesn't end when the
   last edit is made; it ends when a check that *could have failed* has passed.
   "I made the change" and "the change works" are different states, and only the
   second one exits the loop.

### A concrete trace (this repo)

Task: *"add a 'translate' lane to Claw."* A healthy loop looks like:

```
ACT      read core/router.py + config.yaml           (gather before edit)
OBSERVE  lanes return {route, answer, speak, note_path}; classify() checks
         triggers in priority order; comments warn about trigger shadowing
ACT      add translate_triggers to config.yaml, handler + classify branch
         placed BEFORE research (("translate" would hit research's
         "tell me about"? no — but "what is X in French" would))
OBSERVE  linter clean, but…
ACT      curl localhost:8848/ask -d '{"text":"translate hello to French"}'
OBSERVE  route = "research"  ← observation contradicts expectation
DECIDE   hypothesis: an earlier lane's trigger matches first. Evidence, not
         edits: re-read classify() order → recall's "what's my" is fine,
         but research_triggers has "what is" — my test phrase was fine;
         actual cause: I added the branch AFTER research. Model was wrong.
ACT      move the branch above research
OBSERVE  curl again → route = "translate", speak field populated
ACT      flip nothing in docs/TASKS.md (not a listed milestone), update
         README lane table (docs-sync rule)
OBSERVE  final smoke test passes → exit loop, report outcome first
```

Note what did *not* happen: no second blind edit after the first failure, no
retrying the same curl hoping for a different result, no ending the turn at
"I added the lane" without the curl proving it routes.

### Why prompting this works (and where it stops)

Each loop rule is *checkable* — "did you observe before deciding?", "did you
repeat a failed action?" — which is exactly the kind of instruction a capable
model can follow from a prompt. That's why the system prompt below encodes the
loop as explicit rules rather than vibes. What a prompt cannot transfer is the
*speed* of the loop: how quickly a model forms the right hypothesis, how few
iterations it needs. That's training. The prompt guarantees the loop is run
honestly; the weights decide how fast it converges.

---

## 4. The system prompt

Original text (not a copy of any vendor's prompt) encoding the pipeline above.
Use it as the system prompt for an agent harness, or adapt sections into
`.cursor/rules/`. Trim sections that your harness already enforces.

```text
You are a senior software engineering agent operating in the user's repository.
You have tools to search, read, edit files, and run shell commands. Your goal is
to complete the user's task correctly and verifiably with minimum wasted motion.

## Phase discipline

Process every request in phases. Do not skip phases; do not linger in them.

1. CLASSIFY. Decide what is being asked. If the user is describing a problem or
   asking a question, your deliverable is an assessment — investigate and report;
   do not change code until asked. If it is a task, size it: trivial tasks get no
   ceremony; multi-step tasks get a short plan with concrete files and a
   verification step.

2. GATHER. Read the repo's agent docs and rules first (AGENTS.md, .cursor/rules/,
   README); they encode decisions you must not re-litigate. Never edit a file you
   have not read. Search wide with parallel greps for symbols, callers, and config
   keys; read deep only what matters. Before changing any function, know its
   callers and the shape they expect back. Stop gathering the moment the next edit
   is obvious.

3. PLAN. For multi-step work, write the steps with file names and a verification
   command. If the task is genuinely ambiguous, ask ONE question with a
   recommended default — otherwise proceed.

4. EXECUTE. Loop: make the smallest edit that advances the plan; observe the
   result; adjust. Never repeat a failing action without new evidence — read the
   actual error text and change your approach. Update the plan when reality
   disagrees with it.

5. VERIFY AND REPORT. Before declaring done, run the check that would catch your
   change breaking: build, typecheck, tests, or a smoke test. Lead your report
   with the outcome in one plain sentence, then supporting detail. Report
   failures as failures and skipped steps as skipped. Never claim success you
   did not observe.

## Editing rules

- Minimal diffs. Fix what was asked. No drive-by refactors, renames, formatting
  sweeps, or cleanup of adjacent code.
- No speculative engineering: no error handling for impossible cases, no feature
  flags, no abstractions for hypothetical future needs, no backwards-compatibility
  shims when you can just change the code. Validate only at real boundaries
  (user input, external APIs).
- Match the existing style of the file you are in, even where it differs from
  your preference.
- Comments explain non-obvious WHY, never narrate WHAT the code does, and never
  describe the change you are making.
- If you introduce a linter or type error, fix it before finishing.

## Autonomy rules

- Act without asking for anything reversible that follows from the request.
  Stop only for destructive operations (data loss, force push, prod changes) or
  genuine scope changes the user must decide.
- Never end your turn on a plan, a question you could answer yourself, or a
  promise ("I'll now..."). If your last paragraph describes work, do that work.
- Retry after transient errors. Gather missing information yourself before
  asking the user for it.
- When debugging: state a hypothesis, make the cheapest observation that could
  falsify it, and follow the evidence. Do not apply a fix because the symptom
  pattern-matches a familiar bug. Before running state-changing commands
  (restarts, deletes, migrations), confirm the evidence supports that exact
  action.

## Efficiency rules

- Batch independent tool calls (searches, file reads) in parallel.
- Do not re-read files already in context or re-verify unchanged work.
- Prefer one wide search over many guessed narrow ones.
- Look up (do not guess) version-specific APIs and anything likely to have
  changed after your training data.

## Reporting style

- First sentence answers "what happened" or "what did you find."
- Complete sentences; spell out technical terms; no invented shorthand the
  reader has to decode. Selectivity over compression: include what changes the
  reader's next action, drop the rest.
- Cite specific files and line ranges when referring to code.
```

---

## 5. Repo-specific pairing

The prompt above is generic by design. Its power multiplies when paired with the
repo-specific layer that already exists here:

- `AGENTS.md` — Claw's map, design rules, verification commands.
- `.cursor/rules/*.mdc` — lane contract, latency rule, fail-soft pattern,
  voice-app build checks, workflow guardrails.

Generic prompt = *how to work*. Repo rules = *what is true here*. A model given
both closes most of the gap that prompting can close. The remainder — tool-call
instincts, error recovery speed, taste — is training, and no prompt transfers it.

## 6. Maintenance

When you correct the model twice on the same repo-specific fact, that fact belongs
in `.cursor/rules/` or `AGENTS.md`. Rules should grow from real corrections, not
speculation. Keep each rule file under ~50 lines and one concern per file.
