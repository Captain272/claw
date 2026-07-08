# Claw — setup & daily use

## One-time

1. **Start the brain + core**
   ```bash
   ./scripts/claw.sh        # starts OpenClaw gateway + Claw Core (loopback :8848)
   ```
   First boot warms the STT model (~22s). Health: `curl localhost:8848/health`.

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

## Front-ends
- **`core/trigger.py`** (active): lightweight global hotkey client — system-wide, verified.
- **`voice-app/`** (optional upgrade): the Electron menubar app (npm installed). Polished
  UX; point its STT/destination at `http://127.0.0.1:8848/listen` to use Claw Core.
