# Claw — Complete Product Task List

Goal: a Clicky-class cursor buddy — persistent animated companion, always-on voice,
real-time screen vision, tutor overlays, background agents — with supermemory-grade
memory. Reference spec: HeyClicky product prompt (2026-07-07). Brand stays **Claw**;
wake words are configurable.

> **Revamp (2026-07-09):** the remaining open items below (M3 auto-start, M4 rolling
> context, M6 re-sync, all of M7/M8) are absorbed into the phased revamp plan —
> see **[docs/REVAMP.md](REVAMP.md)** for the design spec and execution order
> (phases B1/B2/A1/A2/B3/A3/A4). New work tracks there; this file stays the
> historical milestone record.

Legend: `[x]` done · `[~]` in progress · `[ ]` todo

---

## M0 — Foundation & hygiene
- [x] Git repo + baseline commit (was fully untracked)
- [x] Fix router save-gate bug (`or True` made every research query write a note)
- [x] Harden `/listen` + `/ask` (graceful error JSON instead of 500s)
- [x] Fix temp audio/screenshot file leak per request
- [x] README: missing `numpy`/`pynput` deps; stale OpenRouter-key claim
- [x] `claw.sh` reads `gateway_port` from config.yaml (single source of truth)
- [x] `requirements.txt` with pinned deps
- [x] Remove dead code: `openclaw.openrouter_key()`, `companion.ts` spawn path
- [x] config.yaml honesty: `stt.engine`/`tts.engine` marked informational-only

## M1 — voice-app teardown & rebrand (finish old ROADMAP phases 1/6/7)
- [x] Remove dead quota subsystem (IPC, QuotaInfo, preload, sessionManager)
- [x] Remove dead auth subsystem (auth:token IPC, deep link → `claw`, sign-out flow,
      isDevVerified gate, 5-min fetchServerConfig refresh loop)
- [x] Strip vestigial provider unions (supabase/cloudflare/sarvam/cartesia/cerebras)
- [x] unmute→Claw rebrand (strings, tray, protocol, onboarding key migrated,
      claw.db rename migration; `.unmute-pill` CSS internals + docs/index.html left)
- [x] Fix Onboarding contradiction (Groq key = optional cloud fallback, skippable)
- [x] LICENSE owner → Hamhey
- [x] Reconcile packaging into electron-builder.yml (entitlements, extraResources,
      dmg layout, claw protocol; win target dropped)
- [x] autoUpdater gated behind CLAW_AUTOUPDATE until a publish feed exists
- [x] Brain liveness: clawHealthy() poll → `claw:health` IPC → offline pill in UI
- [x] Delete forked docs/index.html landing page (old project's GitHub Pages)

## M2 — Buddy: persistent visual presence
- [x] Transparent, click-through, always-on-top buddy window that follows the cursor
      (electron/buddy.ts, ~30fps eased follow, display-clamped)
- [x] Expressive animated states: idle / listening / thinking / speaking /
      celebrating / offline (renderer/buddy/Buddy.tsx — pure SVG/CSS)
- [x] State feed over IPC (`buddy:state`) from Companion + dictation pipelines
- [x] Speech bubble with answer text (truncated, auto-hide 6s)
- [x] Tray "Show buddy" toggle, persisted preference, multi-display clamping

## M3 — Always-on voice + wake word
- [x] Always-on listening loop with wake-word gate — `wake_words` / `agent_wake_words`
      in config.yaml; `scripts/wake.sh`; non-wake utterances dropped silently
- [x] Cheap gate: energy VAD → local parakeet STT → tolerant prefix match
- [x] Barge-in: `tts.stop()` on VAD trip while speaking; stop phrases kept
- [x] Companion auto-start (login item) — Settings toggle + `app.setLoginItemSettings` on macOS (REVAMP A3)
- [x] Mic-privacy indicator via buddy state (listening vs idle)

## M4 — Screen vision, tutor mode & overlays
- [x] Guide/tutor lane: `guide_triggers` → screenshot-grounded 3-6 step plan,
      first target located → `point {x,y}` in the response
- [x] Step-by-step guidance: vision model plans steps against the live screenshot
- [x] Visual overlays: highlight ring + caption at the returned point
      (electron/overlay.ts + renderer/overlay/Overlay.tsx, auto-hide 8s)
- [ ] Overlay renderer window (transparent, full-screen, click-through)
- [ ] Rolling screen context while a conversation is active (not just one-shot)
- [ ] Drag & drop a file onto the buddy → chat about it (PDF/text/image first)

## M5 — Agent mode
- [x] "claw agent …" → immediate spoken ack, OpenClaw agent runs in background
- [x] Job registry (core/jobs.py): id/status/result; `agent_status_triggers` lane;
      GET /jobs + /jobs/{id}
- [x] Completion: macOS notification + spoken summary + vault note
- [x] Buddy celebrates on completion (Companion polls /jobs while pending)

## M6 — Memory: supermemory
- [x] Memory backend abstraction (core/memory_backend.py): `vault` | `supermemory`
- [x] supermemory adapter (v3 documents/search, 5s timeouts, graceful fallback);
      indexes on save_note/capture, queries for recall + context grounding
- [x] Backfill script: `python -m core.backfill_memory`
- [x] ~~Get a SUPERMEMORY_API_KEY~~ superseded: local supermemory server runs
      KEYLESS (scripts/memory.sh + core's /v1 claude-CLI bridge);
      `memory_backend: supermemory` flipped; backfill has hash-state dedupe
- [x] Obsidian stays the human-readable canonical store; supermemory is the index
- [x] Periodic OpenClaw↔vault re-sync — 30-min daemon thread in core/server.py
- [x] Index self-heal for failed docs (REVAMP phase B2, 2026-07-09): a note is
      recorded as done only after supermemory confirms ingest; failed docs are
      deleted + re-indexed on every backfill/re-sync pass

## M7 — Integrations & productivity
- [ ] Gmail / Google Calendar / Notion / Linear through OpenClaw tools (agent lane)
- [ ] "Summarize this PDF and email it to my team" end-to-end flow
- [ ] Daily brief automation (Phase C: scheduled agent → spoken + notified)

## M8 — Distribution & showcase
- [ ] Codesign + notarize, DMG that works on a clean Mac
- [x] PyInstaller core build + electron `extraResources` wiring (`scripts/build-core.sh`, unsigned `--dir` smoke test — REVAMP A3)
- [x] Onboarding: permissions walkthrough (mic, accessibility, screen recording) — REVAMP A1: 5-step live-verified flow in `Onboarding.tsx` + `electron/permissions.ts`, brain check, buddy participates
- [ ] Product showcase page (buddy, voice waveform, overlay highlights, agent spawn)
- [ ] Demo script + recording
