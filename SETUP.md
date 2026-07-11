# Claw — setup & daily use

## One-time

### Dev checkout (this repo)

0. **Python deps** (once). kokoro-mlx must be installed with `--no-deps`: its
   `misaki[en]` extra pulls `spacy-curated-transformers` → **torch (~1GB)**, which is
   only needed for spaCy's *transformer* pipeline. Claw's voice uses the small
   `en_core_web_sm` pipeline, so torch is never imported at runtime.
   ```bash
   .venv/bin/pip install -r requirements.txt   # honors the --no-deps note in the file
   .venv/bin/pip install --no-deps kokoro-mlx
   ```
   The Kokoro-82M weights (~330MB) and `en_core_web_sm` (~13MB) download on first speech.

1. **Start the brain + core**
   ```bash
   ./scripts/claw.sh        # starts OpenClaw gateway + Claw Core (loopback :8848)
   ```
   First boot warms the STT model (~22s) and the neural voice (~3s). Health:
   `curl localhost:8848/health`.

2. **Grant macOS permissions** (System Settings → Privacy & Security) to the app you
   run the trigger from (Terminal / iTerm / the Electron app):
   - **Microphone** — to record your voice (required)
   - **Accessibility** — for the global hotkey (required for hold-to-talk)
   - **Screen Recording** — only for the "look at my screen" lane (optional)

3. **Pick your mic** — list devices, set `mic_index` in `config.yaml`:
   ```bash
   ffmpeg -f avfoundation -list_devices true -i ""
   ```
   (You currently have `[0] Camo Microphone`, `[1] ULT WEAR`.)

### Packaged app (unsigned dev build)

1. **Build the bundled core** (once per core change, ~5 min):
   ```bash
   ./scripts/build-core.sh          # → core-dist/claw-core/ (~427MB)
   ./scripts/build-core.sh --test-only   # boot /health on :8899 (reuses existing build)
   ```

2. **Build the Electron app** (from `voice-app/`):
   ```bash
   npm run build
   npx electron-builder --mac dir   # unsigned folder build → voice-app/release/mac-arm64/
   npx electron-builder --mac dmg   # optional: unsigned dmg → release/Claw-<ver>-arm64.dmg (~326MB)
   ./scripts/test-packaged-app.sh   # boot bundled core from Claw.app on :8898
   ```
   Open `release/mac-arm64/Claw.app`. The app spawns `Resources/core-dist/claw-core/claw-core`
   on launch; STT weights download to `~/.claw/models` on first use (~2.5GB).

3. **Brain requirements** — keyless mode needs the [`claude` CLI](https://docs.anthropic.com/en/docs/claude-code/quickstart)
   on PATH (Claude subscription). Onboarding warns if it's missing; bundled `llama-server` is
   disclosed as a fallback when present. Add API keys in Settings or `~/.claw/config.yaml`
   (`llm_chain`) as an alternative.

4. **Codesign + notarize** — requires an Apple Developer account ($99/yr). When ready:
   ```bash
   # In voice-app/electron-builder.yml:
   #   mac.identity: "Developer ID Application: Your Name (TEAMID)"
   #   mac.notarize: true
   export CSC_LINK=/path/to/DeveloperIDApplication.p12
   export CSC_KEY_PASSWORD=...
   export APPLE_ID=you@example.com
   export APPLE_APP_SPECIFIC_PASSWORD=...
   export APPLE_TEAM_ID=TEAMID
   npx electron-builder --mac dmg
   ```
   Until then, share the unsigned `.app` ad-hoc; recipients may need right-click → Open.

Config for packaged installs lives at `~/.claw/config.yaml` (seeded from the bundled
`default_config.yaml` on first run). Dev checkouts keep using `<repo>/config.yaml`.

## Daily use

```bash
./scripts/talk.sh          # hold Right Option, speak, release → Claw answers aloud
./scripts/wake.sh          # always-on: say "hey claw …" / "claw agent …" hands-free
```

- "What's a good vol-scaled position size?" → quick spoken answer (fast lane)
- "Research the latest Solana news and save it" → web research → note in Obsidian → spoken summary
- "Claw agent, schedule a daily 9am market brief" → background OpenClaw job →
  notification + spoken summary + vault note when done ("what are my agents doing?" for status)
- "Teach me this Figma panel" → step-by-step plan + highlight on the first target
- "Explain what's on my screen" → screenshot → vision answer (needs Screen Recording perm)

Research notes land in `~/Documents/Winterfell/claw/`, auto-linked into your graph,
with a daily log under `claw/daily/`.

## Quick test without a mic
```bash
.venv/bin/python -m core.trigger --test 3      # records 3s now and sends
curl -s localhost:8848/ask -H 'content-type: application/json' \
  -d '{"text":"research the latest on MLX and save it"}'
```

## Test the voice
```bash
# speak something (fire-and-forget; you should HEAR the neural voice)
curl -s -X POST localhost:8848/speak -H 'content-type: application/json' \
  -d '{"text":"Hey, I am Claw. Does this sound natural to you?"}'
curl -s localhost:8848/speak/status        # {"speaking": true|false}
curl -s -X POST localhost:8848/speak/stop  # barge-in: shut up immediately
```
Silent? Check `/tmp/claw-core.log` for `kokoro unavailable` — Claw falls back to
macOS `say` rather than going mute, so a robotic voice means kokoro failed to load.

## Front-ends
- **`core/trigger.py`** (active): lightweight global hotkey client — system-wide, verified.
- **`voice-app/`** (optional upgrade): the Electron menubar app (npm installed). Polished
  UX; point its STT/destination at `http://127.0.0.1:8848/listen` to use Claw Core.
