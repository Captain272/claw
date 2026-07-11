# Claw Revamp — Design & Execution Plan

Status: approved direction (2026-07-09). Two tracks run in parallel:

- **Track A — Product**: a polished, shareable app. A stranger installs a `.dmg`,
  survives onboarding, and understands what Claw can do without reading anything.
- **Track B — Intelligence**: Claw stops feeling dumb. Right model, honest errors,
  working memory, and a middle "think mode" between instant chat and background agents.

Reference bar: HeyClicky (notch pill, permission onboarding, capability chips,
skills library). Brand stays **Claw**; the puppy stays.

This doc is the single source of truth for the revamp. `docs/TASKS.md` milestones
M3/M4/M6/M8 open items are absorbed into the phases below (cross-referenced).

---

## 1. Where we are (audit, 2026-07-09)

**Working and verified**

- Fast voice loop: mic → VAD → parakeet STT → lane router → claude CLI → OS TTS.
- Streaming speech: `/listen stream=true` NDJSON; the companion speaks each
  completed sentence while the reply generates (`core/fast.py chat_stream`,
  `core/router.py answer_stream`, `renderer/app/Companion.tsx`).
- Buddy: cursor-following puppy, six animated states, offline nap (redesigned).
- Lanes: fast / screen / guide / point (real mouse+keyboard actuation) / capture /
  recall / research / agent (OpenClaw background jobs) / status.
- Self-booting: the Electron app spawns `core.server` itself (`electron/backend.ts`).
- Keyless stack: claude CLI subscription + local supermemory via the
  `/v1/chat/completions` bridge; `.venv` Python; local embeddings.

**Broken or weak (found in this thread)**

| Problem | Evidence | Fixed in phase |
|---|---|---|
| Quota outage returns error text as the "answer" | "You're out of extra usage…" spoken as a reply | B1 |
| No model pin — CLI default tier answers voice queries | `fast.claude_cli` runs bare `claude -p` | B1 |
| Supermemory index poisoned: 19 vault notes `status: failed`, no self-heal | backfill state file marks queued-not-ingested notes as done | B2 |
| Persona emoji leaks into speech (the lobster) | `~/.openclaw/workspace/IDENTITY.md` `Emoji: 🦞` seeded into every prompt | B1 |
| STT mishears ("Vot is 2 plus 2") with no correction loop | live test | B3 |
| Keyword-trigger lane routing is brittle | `classify()` in `core/router.py` | B3 |
| No onboarding for mic/screen/accessibility permissions | `Onboarding.tsx` only covers a legacy Groq key | A1 |
| Users can't discover what Claw can do | no capability surfacing anywhere | A2 |
| Not installable by anyone else | `.venv`, repo path, claude CLI, vault path all assumed; `companion.ts` hardcodes a fallback repo path | A3 |

---

## 2. Product design (Track A)

### 2.1 Design principles

1. **Speech-first** — every reply must sound right before it reads right.
   No markdown, no emojis in spoken text, `SUMMARY:` for long lanes.
2. **Invisible until needed** — buddy + menu-bar pill are the only persistent UI.
3. **Fail soft, say so** — degraded ≠ silent. If a subsystem is down, Claw says
   what it can't do right now in one honest sentence.
4. **Teach in context** — capability chips and hints appear when relevant,
   never as a manual.

Visual language stays the existing token set (`renderer/styles.css`): cream
(`#F0EDE4`) surfaces, ink (`#1A1714`) text, red accent (`#E03030`), Tailwind 4.
The dark HUD/notch surfaces use the existing `#0E0E10` bubble treatment.

### 2.2 Onboarding flow (HeyClicky-grade)

Replace the legacy key screen in `voice-app/renderer/app/Onboarding.tsx` with a
5-step guided flow. One permission per screen, one-line reason, live verification
before advancing (poll the permission state; the Continue button activates only
when granted — no "did it work?" doubt).

| Step | Screen copy (title / sub) | Mechanic |
|---|---|---|
| 0 Welcome | "Hey. I'm Claw." / "Your voice copilot. Let's get set up — takes a minute." | puppy waves (celebrating state) |
| 1 Microphone | "Let me hear you." / "Only while you hold the hotkey or after your wake word." | `systemPreferences.askForMediaAccess('microphone')`, poll `getMediaAccessStatus` |
| 2 Screen Recording | "Let me see your screen." / "Only when you ask about it. Nothing is recorded." | open Settings pane deep-link, poll `getMediaAccessStatus('screen')` |
| 3 Accessibility | "Let me click and type for you." / "This is how 'click the submit button' works." | `systemPreferences.isTrustedAccessibilityClient(true)`, poll until trusted |
| 4 Brain check | "Warming up my brain…" / claude CLI detected → "Ready."; missing → guided install or "run on the local small model" fallback | `backendHealthy()` + CLI probe |

Each permission screen shows a **skip** ("later — some things won't work") so a
user is never trapped. Final screen teaches the two interactions: hold-to-talk
hotkey and "hey claw".

### 2.3 Capability discovery

- **Chips in the Companion window** (`renderer/app/Companion.tsx`): 4–6 tappable
  example prompts above the mic bar, rotated by context — "What's on my screen?",
  "Click the compose button", "Remember that…", "Claw agent, research…".
  Tapping a chip speaks the flow: it types the prompt into the transcript and runs it.
- **First-success toasts**: the first time each lane fires, the buddy bubble
  explains it ("I can also do this from your voice — try 'walk me through…'").
  Stored in the same settings.json as other preferences.

### 2.4 Menu-bar status pill

A lightweight always-visible sibling of the buddy (some users hide the puppy):
tray title text cycling `Listening / Thinking / Speaking / Offline` with a dot
glyph, driven by the existing `buddy:state` feed in `electron/tray.ts`.
No new windows; ~30 lines in the tray module.

### 2.5 Skills = persona packs (later, A4)

Claw already has the primitive: persona + context seeds in `config.yaml`
(`context seeds` list) injected by `core/context.py`. Formalize a
`~/.claw/skills/*.md` folder, each file front-mattered (name, triggers,
description), listed in Settings with on/off toggles. No marketplace — local
files first. This also fixes the lobster: the persona moves from OpenClaw's
workspace into a Claw-owned skill file with speech-safe rules.

---

## 3. Intelligence design (Track B)

### 3.1 Three-tier brain

```mermaid
flowchart LR
    voice[Voice query] --> router{Router}
    router -->|"instant (1-3s)"| fastLane[Fast lane: one CLI call, streamed]
    router -->|"think mode (10-30s)"| thinkLane[Think lane: CLI + tools, narrated]
    router -->|"background (1-5min)"| agentLane[Agent lane: OpenClaw job, async ack]
    fastLane --> tts[Sentence-streamed TTS]
    thinkLane --> tts
    agentLane --> notify[Notification + vault note]
```

The missing middle is **think mode**: triggered by phrases like "think about",
"look into", "figure out", or by the fast lane self-escalating when the model
says it needs tools. Implementation: one `claude -p` call with
`--allowedTools Read,WebSearch` (still the subscription, still keyless),
15–30s budget, buddy in thinking state, opening ack spoken immediately
("Let me look into that…"). Lives as a new `think` lane in `core/router.py` +
`think_triggers` in `config.yaml`.

### 3.2 Honest failures + model pin (B1 quick wins)

- `fast.claude_cli`: pin the model (`claude -p --model <config: cli_model>`,
  default `sonnet`) — config-driven, never hardcoded.
- Detect quota/limit replies (match on the CLI's known "out of usage" strings and
  nonzero exit) → raise, so the chain degrades and the spoken reply becomes
  "I'm out of Claude quota until 2am — running on the fallback" instead of
  reading the error as an answer.
- Strip emojis + `SUMMARY:` markers in `core/tts.py` before speech (safety net),
  and add "no emojis" to the base prompt in `core/context.py`.

### 3.3 Memory repair + self-heal (B2)

- `core/backfill_memory.py`: record a note's hash only after supermemory reports
  a non-failed document status (poll `GET /v3/documents/{id}` or re-check on the
  next 30-min re-sync pass); failed docs are retried automatically.
- One-time repair: delete `<vault>/claw/.claw-index-state.json`, re-run
  `python -m core.backfill_memory`, verify with a `/v3/search` smoke test.
- Recall grounding: raise seeded snippets from 3 to 5 and include note dates so
  the model can reason about recency.

### 3.4 Routing + input robustness (B3)

- Keep keyword triggers as the fast path; add a tie-breaker: when no trigger
  matches and the query is >6 words, a one-token classification call to the local
  `llama-server` (already bundled) picks the lane. Zero cloud cost, ~100ms.
- STT correction loop: when the fast lane's reply starts with a confusion signal
  or transcript confidence is low, the reply opens with the transcript readback
  ("You asked: … right?") — config-gated, off by default.

---

## 4. Packaging design (Track A3 — the .dmg)

Target: Apple Silicon `.dmg`, signed + notarized, that works on a clean Mac.

```mermaid
flowchart TD
    dmg[Claw.dmg] --> electronApp[Claw.app - electron-builder]
    electronApp --> resBin["resources/bin: whisper, llama-server, ffmpeg, mouse-controller, key-poster, globe-listener"]
    electronApp --> pyCore["resources/core: PyInstaller onefolder build of core.server"]
    electronApp --> firstRun[First-run setup writes ~/.claw/config.yaml]
    firstRun --> vaultPick[Vault folder picker - default ~/Documents/ClawNotes]
    firstRun --> cliProbe{claude CLI found?}
    cliProbe -->|yes| subBrain[Subscription brain]
    cliProbe -->|no| localBrain[Bundled llama-server fallback + guided install hint]
```

Decisions (made now so implementation is mechanical):

1. **Python bundling: PyInstaller one-folder** build of `core.server`, shipped in
   `extraResources`. MLX + parakeet weights make it big (~1.5GB with models);
   ship STT models via first-run download to `~/.claw/models` to keep the dmg <300MB.
2. **Config**: `core/config.py` gains a search order — `~/.claw/config.yaml`
   first, repo `config.yaml` second (dev). First-run writes the user copy.
   `companion.ts` drops the hardcoded repo fallback; packaged builds resolve the
   bundled core from `process.resourcesPath`.
3. **LLM**: claude CLI when present (probe `$PATH` + `~/.claude/local`), else the
   bundled `llama-server` model with an honest "small local brain" disclosure.
   OpenClaw and supermemory ship **off** by default — power-user toggles in Settings.
4. **Signing**: Developer ID + notarytool via `electron-builder.yml`
   (`notarize: true`, hardened runtime; mic/screen entitlements already reconciled
   in M1). Requires an Apple Developer account — the only external dependency.

---

## 5. Execution roadmap

Phases are ordered so each ships something usable. A- and B-phases alternate
(parallel tracks); within a phase, tasks are ordered.

### Phase B1 — Honest brain (small, do first) — shipped 2026-07-09
- [x] Pin CLI model via `cli_model` in `config.yaml`; thread through `fast.claude_cli` / `claude_cli_stream` / `claude_cli_vision` (shared `_cli_cmd` helper)
- [x] Quota/limit detection → raise `ClaudeQuotaError` → degrade chain → honest spoken error (reset time included when captured; `CLAW_FAKE_QUOTA=1` test hook)
- [x] Emoji + `SUMMARY:` strip in `core/tts.py` (`clean_for_speech`); "Never use emojis." in base prompt
- [x] Verify: curl `/ask` under simulated quota failure; hear honest error
- Exit: no error text is ever spoken as an answer

### Phase B2 — Memory that works — shipped 2026-07-09
- [x] Backfill state honesty (hash recorded only on confirmed ingest — pending entries polled via GET /v3/documents/{id} by backfill + the 30-min re-sync; failed docs deleted and retried)
- [x] One-time repair: cleared state file, purged the failed docs, re-backfilled the vault, `/v3/search` smoke test
- [x] Recall grounding: 5 snippets + dates (`core/context.py` + `core/memory.py context_block`)
- [x] Closes M6 "periodic re-sync" + supersedes M6 key task (keyless local server)
- Exit: "what do you remember about X" answers from semantically-related notes

### Phase A1 — Onboarding (the HeyClicky moment)
- [x] Rebuild `Onboarding.tsx`: 5-step flow per §2.2 (welcome, mic, screen, accessibility, brain check) + final screen teaching ⌘D hold-to-talk and "hey claw"
- [x] Main-process permission helpers + poll IPC (new `electron/permissions.ts`: `permissions:status` snapshot + `permissions:request`; renderer polls at 1s)
- [x] Buddy participates (waves on welcome, celebrates on finish — puppy artwork extracted to `PuppyFigure.tsx` so onboarding embeds the real character)
- [x] Closes M8 "Onboarding: permissions walkthrough"
- Exit: fresh macOS user account reaches a working first conversation unaided (still to be run on a fresh account; flow is live-verified per-permission)

### Phase A2 — Discovery & presence
- [x] Capability chips in Companion (context-rotated, tap-to-run via `POST /ask {speak:false}` + OS-voice TTS)
- [x] First-success lane toasts via buddy bubble + in-window toast (seen lanes persist in `claw_seen_lanes` localStorage)
- [x] Menu-bar status pill in `tray.ts` (`● Listening / ◌ Thinking / ◍ Speaking / ○ Offline`, empty when idle; rides the `buddy:set-state` relay + claw:health)
- Exit: a new user triggers 3+ lanes in their first session without instructions

### Phase B3 — Think mode + routing — shipped 2026-07-10
- [x] `think` lane: CLI with Read/WebSearch tools (`think_model`, `think_timeout` in config); ack spoken immediately (server-side on blocking paths, first stream delta on `/listen stream=true`)
- [x] `core/think.py` agent-playbook discipline + streaming through `/listen stream=true`
- [x] `llama-server` tie-breaker for triggerless >6-word queries (`lane_classifier_url`, empty=off, 1s timeout, silent skip when down — works with any local OpenAI-compatible server)
- [x] Transcript readback guard (`stt_readback: false` config gate; prepends "You asked: …" on confusion-signal replies)
- [x] Exit verified: "figure out why my supermemory index was returning zero results" → route=think, tool-grounded multi-point answer + SUMMARY speech line

### Phase A3 — Single-app packaging
- [x] PyInstaller one-folder core build (`scripts/build-core.sh` + `claw-core.spec`) + `extraResources` wiring; `companion.ts` drops hardcoded machine path
- [x] Config search order (`~/.claw/config.yaml`) + first-run writer from `core/default_config.yaml` + vault folder picker (onboarding + Settings)
- [x] STT model first-run download to `~/.claw/models` (`HF_HOME` in packaged spawn + boot test)
- [x] claude CLI probe + `brain:info` IPC + onboarding disclosure (install Claude Code / add API keys)
- [x] Unsigned build verified 2026-07-11: `Claw-1.3.6-arm64.dmg` (326MB, core in Resources); packaged .app boots with an isolated HOME — spawns the bundled core, seeds `~/.claw/config.yaml` + `~/.claw/models`
- [ ] Sign + notarize; test on a clean Mac / new user account — **blocked on the Apple Developer account** (exact steps in SETUP.md + electron-builder.yml comments)
- [x] Closes M3 auto-start (login item toggle in Settings); M8 codesign still open
- Exit: a friend installs the dmg and has a conversation in <5 minutes

### Voice — natural speech (kokoro) — shipped 2026-07-11
- [x] **kokoro-mlx** (Kokoro-82M on Apple MLX) is the real TTS engine — `tts.engine: kokoro`
  is now a live switch, not a comment. Local, keyless, offline after the first model pull.
  Installed with `--no-deps`: `misaki[en]` drags in torch (~1GB) only for spaCy's transformer
  pipeline, which misaki's English G2P doesn't use (`en_core_web_sm` instead).
- [x] `core/tts.py` rewritten as engine dispatch (`kokoro` | `macos_say`) behind the SAME public
  API (`speak/stop/is_speaking/clean_for_speech`) — no caller changed. Auto-degrades to `say`
  (logged once) if kokoro can't load or synth raises; `tts.voice`/`tts.rate` now configure that
  fallback. `tts.warm()` runs at server + companion startup alongside STT.
- [x] **Speak while generating** (the actual complaint: "it speaks AFTER the response is
  generated"). `tts.SentenceSpeaker` queues each sentence the moment the model finishes it, so
  speech starts on the FIRST sentence — measured **1.9s before generation completed** on a
  4-sentence `/ask`. Wired into `/ask`, `/listen` (both stream and non-stream) and `core/companion.py`.
- [x] Two-stage pipeline (synth thread runs a sentence AHEAD of the play thread) through ONE
  persistent audio stream. Per-sentence `afplay` cost ~1.1s of device setup — that gap *was* the
  choppiness. Barge-in preserved: `stop()` bumps a generation counter, drains both queues and
  aborts the stream (**128ms** to silence).
- [x] Killed `window.speechSynthesis` in `voice-app/renderer/app/Companion.tsx` (the worst-sounding
  path — the in-window buddy had its own browser voice). New `POST /speak`, `POST /speak/stop`,
  `GET /speak/status`; the renderer now drives the core voice per streamed sentence, chaining the
  POSTs so sentences can't land out of order.
- Exit verified: heard it. `/ask`, `/speak`, `/listen stream=true`, barge-in, and the forced-failure
  fallback to `say` all speak aloud; `npm run build` + both tsconfigs clean.

### Phase C1 — OS-grounded screen awareness (shipped)

The gap: Claw had **zero** active-app/window/URL awareness. It took one screenshot, asked a
vision model for a single `[POINT:x,y]`, and drew one pulsing ring — pixel-guessing. It could
not say "you're on github.com", and its "target" had no size.

Now it reads the OS (`core/screen.py`, new):

- [x] **`active_app()`** via NSWorkspace frontmostApplication; **`active_window()`** via the
  Accessibility API (`AXFocusedWindow` → `AXTitle`/`AXPosition`/`AXSize`), with a CGWindowList
  fallback; **`browser_url()`** via AppleScript for Safari/Chrome/Brave/Arc/Edge/Vivaldi/Opera.
- [x] **`ui_elements()`** — a bounded BFS of the AX tree (depth, node-budget and wall-clock caps,
  plus `AXUIElementSetMessagingTimeout`) returning actionable roles with **real frames** in screen
  points. Measured on this machine: **54-60 elements in ~0.35s** on Brave/Finder.
- [x] **`context_line()`** — e.g. `Active: Brave Browser — "Kadane's Algorithm - TUF+" — https://takeuforward.org/…`
  Prepended (with a compact element list) to the screen/guide/point prompts via `context.screen_block()`.
- [x] **`pointer.locate_targets()` is AX-first**: the user's phrase is fuzzy-matched against element
  labels/roles ("click the export button" → the `AXButton` labelled "Export"), giving an exact centre
  **and a real bounding box**, with no model call and no screenshot. Vision is now the *fallback* —
  for canvas UIs, images, and Electron apps with a poor AX tree (Cursor exposed **0** usable elements
  during testing; that is precisely why vision stays).
- [x] **Response contract extended**: lanes return `targets: [{x, y, w?, h?, label?, kind?, step?}]`
  in screen points — `w`/`h` present only for a real AX frame. `point` stays populated for back-compat.
  The guide lane returns **one target per step**, ordered.
- [x] **Overlay upgraded** (`electron/overlay.ts`, `renderer/overlay/Overlay.tsx`): multiple targets at
  once; a tight animated **box** when `w`/`h` are known, the pulsing **ring** when only a point is;
  numbered badges for a step sequence; captions; still transparent, click-through, auto-hiding, and
  now `prefers-reduced-motion`-aware. The single-point IPC call still works.
- Config: the `screen_*` keys (`config.yaml` + `core/default_config.yaml`). Permissions: Accessibility
  (elements/window) and Automation (browser URL) — both **fail soft**, and a denied URL probe goes into
  a cooldown rather than a permanent block, so granting it later just starts working.
- Verified: `screen.context_line()` printed the real app/title/URL; `/ask "what app am I looking at
  right now?"` answered **"Cursor, with a file … in the job-radar project"** (route `screen`, no
  screenshot sent); `/ask "point to the minimise button"` returned a target with **`kind: "ax"`,
  `w: 16, h: 16`**; a 3-step guide plan resolved to 3 ordered AX-framed targets. `npm run build` +
  both tsconfigs clean.

### Phase A4 — Skills & showcase (stretch)
- [ ] `~/.claw/skills/*.md` persona packs + Settings toggles; migrate the Claw persona out of OpenClaw's workspace
- [ ] Rolling screen context while a conversation is active (M4 open item)
- [ ] Product showcase page + demo recording (M8)

---

## 6. Verification discipline

Every phase lands with its checks run, per repo rules:

- Core: `curl -s localhost:8848/ask …` smoke tests (+ the new failure-mode tests in B1)
- voice-app: `npm run build`, `npx tsc --noEmit -p tsconfig.node.json`, `-p tsconfig.web.json`
- Packaging (A3): install test on a machine (or fresh user account) with no dev tooling
- Docs: `README.md` / `SETUP.md` / `docs/TASKS.md` updated in the same change

## 7. Risks

| Risk | Mitigation |
|---|---|
| PyInstaller x MLX incompatibility | **resolved 2026-07-11: did not materialize.** One-folder build with `collect_all` on mlx/parakeet_mlx/librosa (Metal shaders ride as package data) boots, warms parakeet STT, and serves /health — no relocatable-venv fallback needed (kept documented in case an mlx upgrade breaks freezing) |
| Apple Developer account needed for notarization | everything else in A3 proceeds; unsigned build shared ad-hoc for testing |
| claude CLI quota volatility | B1 honest errors + llama fallback make it survivable |
| Think-mode latency feels bad | spoken ack first; hard 30s budget; falls back to fast lane answer |
| Scope creep (this doc) | phases ship independently; nothing starts before the prior phase's exit test passes |
