# Claw — Complete Product Task List

Goal: a Clicky-class cursor buddy — persistent animated companion, always-on voice,
real-time screen vision, tutor overlays, background agents — with supermemory-grade
memory. Reference spec: HeyClicky product prompt (2026-07-07). Brand stays **Claw**;
wake words are configurable.

Legend: `[x]` done · `[~]` in progress · `[ ]` todo

---

## M0 — Foundation & hygiene
- [x] Git repo + baseline commit (was fully untracked)
- [x] Fix router save-gate bug (`or True` made every research query write a note)
- [x] Harden `/listen` + `/ask` (graceful error JSON instead of 500s)
- [x] Fix temp audio/screenshot file leak per request
- [x] README: missing `numpy`/`pynput` deps; stale OpenRouter-key claim
- [x] `claw.sh` reads `gateway_port` from config.yaml (single source of truth)
- [ ] `requirements.txt` with pinned deps
- [ ] Remove dead code: `openclaw.openrouter_key()`, unused `companion.ts` spawn path
- [ ] config.yaml honesty: `stt.engine`/`tts.engine` keys are never read — fix or implement

## M1 — voice-app teardown & rebrand (finish old ROADMAP phases 1/6/7)
- [ ] Remove dead quota subsystem (IPC, QuotaInfo, preload, sessionManager)
- [ ] Remove dead auth subsystem (auth:token IPC, `unmute://auth/callback` deep link,
      sign-out flow, isDevVerified gate, 5-min fetchServerConfig refresh loop)
- [ ] Strip vestigial provider unions (supabase/cloudflare/sarvam/cartesia/cerebras)
- [ ] Finish unmute→Claw rebrand (~127 hits: protocol scheme, localStorage keys,
      unmute-logo.png, comments)
- [ ] Fix Onboarding contradiction ("no cloud key needed" on the Groq-key step)
- [ ] LICENSE owner ("Arpit Patel" → Hamhey) + consistent copyright
- [ ] Reconcile packaging: electron-builder.yml vs package.json build block
      (yml wins today and is missing entitlements/extraResources)
- [ ] Disable or configure autoUpdater (no `publish` feed exists → dead code today)
- [ ] Surface brain liveness in UI (wire the unused `clawHealthy()`)

## M2 — Buddy: persistent visual presence
- [ ] Transparent, click-through, always-on-top buddy window that follows the cursor
- [ ] Expressive animated states: idle / listening / thinking / speaking /
      celebrating / error (CSS/JS animation, no heavy assets)
- [ ] State feed over IPC from companion + dictation pipelines
- [ ] Speech bubble: live transcript + short answer next to the buddy
- [ ] Tray + settings toggle, remember position offset, multi-display sanity

## M3 — Always-on voice + wake word
- [ ] Always-on listening loop with wake-word gate — "hey claw" / "claw agent"
      (configurable in config.yaml)
- [ ] Cheap gate: energy VAD → local parakeet STT → prefix match (no cloud, low CPU)
- [ ] Barge-in: stop speaking when user starts talking; stop phrases
- [ ] Companion auto-start (login item / launchd) so Claw is just *there*
- [ ] Mic-privacy indicator via buddy state (listening vs idle)

## M4 — Screen vision, tutor mode & overlays
- [ ] Guide/tutor lane: "teach me / walk me through / how do I use…" triggers
- [ ] Step-by-step guidance: vision model plans steps against the live screenshot
- [ ] Visual overlays: highlight ring / arrow / caption at [POINT:x,y] targets
      (reuse pointer.py localization; draw instead of click)
- [ ] Overlay renderer window (transparent, full-screen, click-through)
- [ ] Rolling screen context while a conversation is active (not just one-shot)
- [ ] Drag & drop a file onto the buddy → chat about it (PDF/text/image first)

## M5 — Agent mode
- [ ] "claw agent …" → immediate spoken ack, OpenClaw agent runs in background
- [ ] Job registry: id, status, result; "what are my agents doing?" recall
- [ ] Completion: macOS notification + spoken summary + vault note
- [ ] Buddy celebrates on completion

## M6 — Memory: supermemory
- [ ] Memory backend abstraction: `vault` (today) | `supermemory`
- [ ] supermemory adapter (self-hosted or api.supermemory.ai, key via .env):
      add on every note/capture, semantic query for recall + context grounding
- [ ] Index existing vault notes into supermemory (one-shot backfill + on-save)
- [ ] Replace O(vault) keyword rglob search as the default retrieval path
- [ ] Obsidian stays the human-readable canonical store; supermemory is the index
- [ ] Periodic OpenClaw↔vault re-sync (today: one-shot at startup only)

## M7 — Integrations & productivity
- [ ] Gmail / Google Calendar / Notion / Linear through OpenClaw tools (agent lane)
- [ ] "Summarize this PDF and email it to my team" end-to-end flow
- [ ] Daily brief automation (Phase C: scheduled agent → spoken + notified)

## M8 — Distribution & showcase
- [ ] Codesign + notarize, DMG that works on a clean Mac
- [ ] Onboarding: permissions walkthrough (mic, accessibility, screen recording)
- [ ] Product showcase page (buddy, voice waveform, overlay highlights, agent spawn)
- [ ] Demo script + recording
