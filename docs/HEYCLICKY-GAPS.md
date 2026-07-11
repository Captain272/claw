# HeyClicky parity — gap list (from product screenshots, 2026-07-11)

Reference shots the user shared: onboarding cards, notch pill, permission flow,
Skills Library, integration prompt, notch status states. This is the punch list of
what they have that Claw doesn't. Brand stays **Claw**; the puppy stays.

Legend: `[x]` done · `[~]` in progress · `[ ]` todo

**Status (2026-07-11, end of day):** Gap 2 and Gap 5 are **shipped**. Gaps 1, 3, 4
and 6 are in progress — one agent each. See the per-gap sections below.

Landed today: `c5fed19` voice (kokoro-mlx neural TTS + speak-while-generating),
`3461747` screen (OS-grounded awareness + real Accessibility boxes), `88018e3`
permission card, `6f7d3bd` Companion layout.

---

## Already ours (no work)
- [x] Cursor buddy (they have no character — this is our edge; it's a memorial, keep it)
- [x] Permission onboarding with live verification + skip (A1)
- [x] Capability chips + first-success toasts (A2)
- [x] Status surface — but ours is a menu-bar *text* pill, not a notch island (see below)
- [x] Background agents, screenshot vision, click/type actuation, memory

## Gap 1 — The notch island (their whole presence layer)
Theirs expands out of the notch and IS the app: status, permissions, prompts.
- [ ] Notch-anchored pill window (transparent, always-on-top, expands/collapses)
- [ ] Live states: **Speaking** (waveform bars), **Thinking** (gradient + dots), Listening
- [ ] Hosts the integration prompts + first-run steps (not just status text)
- [ ] Settings toggle: notch pill / menu-bar pill / buddy-only (some users hide the puppy)
- Note: keep the buddy. Notch = ambient status; buddy = character. They complement.

## Gap 2 — Permission flow polish — **SHIPPED** (`88018e3`)
- [x] Accessibility step: floating **drag-me-into-the-list** card with the app icon,
      shown over the System Settings pane (their single slickest touch)
      → `voice-app/electron/permissionHelper.ts` + `renderer/permission-helper/`.
      `permissions.ts` also pokes `desktopCapturer` so Screen Recording lists the app.
- [ ] Per-step framing copy in the notch ("This lets me hear you. Only while you're
      holding the shortcut.") — one permission, one reason, one button
- [ ] (Optional, growth) attribution card on finish — "How'd you find this?"

## Gap 3 — Skills Library (productized A4)
They ship `.md` skill packs as a browsable gallery; we have the primitive only.
- [ ] `~/.claw/skills/*.md` with front-matter (name, author, category, triggers,
      description, "inside this skill" bullets)
- [ ] Settings gallery: category filters (Design/Coding/Writing/Video), detail pane,
      **Activate Skill** toggle, "N people used this" if we ever sync
- [ ] Active skills inject into `core/context.py` system prompt AND ride into agent jobs
- [ ] "Create a skill" flow (write a new .md from a guided prompt)
- [ ] Ship 3-5 first-party skills so the gallery isn't empty
- [ ] Move the Claw persona out of OpenClaw's workspace into a Claw-owned skill file
      (this is also what kills the lobster-emoji leak at its source)

## Gap 4 — Integrations pitched, not configured (M7)
- [ ] "Connect Gmail to Claw" prompt: **Yes / Not now / No** + value chips
      ("Draft a reply for approval", "Summarize a long thread", "Find urgent")
- [ ] Same pattern for Calendar / Notion / Linear, routed through OpenClaw tools
- [ ] Trigger the prompt contextually (e.g. first time a mail-ish request is heard)

## Gap 5 — Speak while generating — **SHIPPED** (`c5fed19`)
- [x] Sentence-streamed TTS, proven by ear on both `/listen stream=true` and `/ask`.
      **Speech starts 1.89s before generation completes.** Barge-in cuts it in 128ms.
- [x] Natural voice: **kokoro-mlx** (Kokoro-82M on the Apple GPU) — local, keyless,
      offline after the first weights pull. `say` remains the never-go-mute fallback.
      Every `window.speechSynthesis` call is gone; the whole app shares one voice.
- Non-obvious root cause worth remembering: playback was spawning `afplay` PER
  SENTENCE and each spawn cost ~1.1s of audio-device setup. That, not the model,
  was the choppiness. Fixed with synth-ahead over ONE persistent audio stream.
- Residual latency is the `claude` CLI's time-to-first-token (5-35s, variable).
  That is a BRAIN problem, not a voice problem → see Gap 6 escalation.

## Gap 6 — "Ours feels dumb next to Claude Code" (user's own words)
Root causes already diagnosed; fixes partly shipped:
- [x] Think lane (tools + iteration) exists — B3
- [x] Memory index repaired (was silently returning nothing) — B2
- [x] Honest quota errors (was speaking the error text as an answer) — B1
- [~] Escalation: let the FAST lane self-promote to think mode when it needs tools,
      instead of answering thin from a single `claude -p` call — IN PROGRESS
- [x] Richer context — OS screen grounding **shipped** (`3461747`): `core/screen.py`
      reads NSWorkspace + the Accessibility API + the browser URL, so Claw *knows*
      it's on github.com in Chrome instead of guessing from pixels. Point/guide now
      return real AX bounding boxes and usually never take a screenshot at all.
      Caveat: Electron apps (Cursor, VS Code, Slack) expose an EMPTY AX tree — the
      vision fallback stays for those.
- [~] Richer context, remainder: active skills (Gap 3) + more memory snippets.
