# HeyClicky parity — gap list (from product screenshots, 2026-07-11)

Reference shots the user shared: onboarding cards, notch pill, permission flow,
Skills Library, integration prompt, notch status states. This is the punch list of
what they have that Claw doesn't. Brand stays **Claw**; the puppy stays.

Legend: `[x]` done · `[~]` in progress · `[ ]` todo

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

## Gap 2 — Permission flow polish
- [ ] Accessibility step: floating **drag-me-into-the-list** card with the app icon,
      shown over the System Settings pane (their single slickest touch)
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

## Gap 5 — Speak while generating (user's own words: "speaking after the response
is generated is idiotic")
- [~] Sentence-streamed TTS exists in code — but the acceptance test is auditory:
      the FIRST sentence must be heard while the model is still writing, on both
      `/listen stream=true` and `/ask`. Being proven out loud in the voice work.
- [~] Natural voice (kokoro-mlx neural, local/keyless) replacing `say` +
      browser `speechSynthesis` — in progress.

## Gap 6 — "Ours feels dumb next to Claude Code" (user's own words)
Root causes already diagnosed; fixes partly shipped:
- [x] Think lane (tools + iteration) exists — B3
- [x] Memory index repaired (was silently returning nothing) — B2
- [x] Honest quota errors (was speaking the error text as an answer) — B1
- [ ] Escalation: let the FAST lane self-promote to think mode when it needs tools,
      instead of answering thin from a single `claude -p` call
- [ ] Richer context: OS screen grounding (in progress) + active skills + more memory
      snippets, so replies aren't starved
