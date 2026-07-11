# Claw — personal voice copilot

A system-wide voice assistant for Abhijeeth's Mac mini. Press a hotkey on **any**
screen, talk, and Claw answers out loud — grounded in everything it knows about you,
with research and decisions saved into your Obsidian vault as a living graph.

Not a chatbot in a tab. It belongs to the machine.

> Rewritten from the old `job-radar` project. The job scanner lives in `RETIRED/`.

## What it is

```
 hotkey on any screen
        │  speak
        ▼
 ┌─────────────┐   local STT (parakeet-mlx, M4-native)
 │  voice-app  │──────────────┐
 │  (Electron) │   screenshot │  transcript + screen context
 └─────────────┘              ▼
                       ┌───────────────┐   fast: OpenRouter chat (~1-3s)
                       │   Claw Core   │   research: web-grounded model -> note in Obsidian
                       │   (FastAPI)   │   agent: OpenClaw tools / automations / schedules
                       └───────┬───────┘
            ┌──────────────────┼───────────────────┐
            ▼                  ▼                   ▼
     Obsidian vault      OpenClaw brain        kokoro-mlx
     (Winterfell)        (tools, schedules)    (neural voice, local)
```

Lanes, fastest-capable-first (see `config.yaml` triggers):

| Lane | When | Engine | Speed |
|---|---|---|---|
| **fast** | quick chat / reasoning | provider chain / claude-cli | ~1-3s |
| **research** | "research / find / what is …" | Brave + chain (saves a note on save-intent) | ~3-8s |
| **recall** | "what did I / my notes on …" | vault + supermemory retrieval | ~1-3s |
| **capture** | "remember that …" | direct vault write | instant |
| **screen** | "what's this / what am I looking at" | OS context (app + window + URL) + vision | ~1-4s |
| **guide** | "teach me / walk me through …" | OS-grounded plan + a boxed `targets` list (one per step) | ~3-8s |
| **point** | "click on / type in …" | Accessibility locate (real element box) → vision fallback + mouse-controller | ~0.5-5s |
| **agent** | "schedule / send / run / claw agent …" | OpenClaw agent as a background job (`/jobs`) | async ack, notify on done |
| **status** | "what are my agents doing?" | job registry | instant |

Always-on wake mode: `./scripts/wake.sh` — say "hey claw …" (chat) or
"claw agent …" (background agent); everything else is dropped locally. Barge-in
supported: start talking and Claw stops speaking.

The slow `claude-cli` OpenClaw backend is deliberately kept *off* the conversational
path — that's what made the bare assistant "feel like ChatGPT."

### Screen awareness (OS-grounded)

The on-screen lanes don't guess from pixels. `core/screen.py` reads macOS directly:
**NSWorkspace** for the frontmost app, the **Accessibility API** for the focused
window's title/bounds and the real frames of its interactive controls, and
**AppleScript** for a browser's active-tab URL. That context is prepended to the
screen/guide/point prompts (so Claw *knows* it's on github.com in Chrome), and
`core/pointer.py` resolves click targets against those AX elements **before**
falling back to the vision model — an exact centre plus a true bounding box.

Lanes return `targets: [{x, y, w?, h?, label?, kind?, step?}]` in screen points
(`point` is still populated for back-compat). The Electron overlay draws a tight
**box** when `w`/`h` are known (a real Accessibility frame) and the old pulsing
**ring** when only a vision point is. Needs Accessibility permission (already in
onboarding) plus Automation for the URL; both fail soft to the old behavior.
Knobs: the `screen_*` keys in `config.yaml`.

## Layout

```
core/
  server.py    FastAPI on loopback — /ask, /listen, /health
  router.py    lane selection (fast | research | agent) + persistence
  fast.py      direct OpenRouter (chat + web-grounded research)
  openclaw.py  bridge to the OpenClaw brain + reads the OpenRouter key
  context.py   personal context (USER.md + relevant vault notes)
  memory.py    Obsidian vault: notes, [[links]], daily log, retrieval
  stt.py       local speech-to-text (parakeet-mlx)
  tts.py       local neural speech (kokoro-mlx) + macOS `say` fallback
config.yaml    vault path, models, voice, triggers
voice-app/     Electron front-end (refactored from unmute-dictation) — hotkey + screen
scripts/claw.sh  launcher: starts the OpenClaw gateway, then Claw Core
RETIRED/       the old job-radar scanner
```

## Run

```bash
# one-time
brew install ffmpeg
pyenv local 3.12.3 && python -m venv .venv
.venv/bin/pip install parakeet-mlx mlx fastapi "uvicorn[standard]" pyyaml \
                      pyobjc-framework-Cocoa python-multipart soundfile requests \
                      numpy pynput

# start core (also brings up the OpenClaw gateway)
./scripts/claw.sh
```

Then talk to it:

```bash
# text path
curl -s localhost:8848/ask -H 'content-type: application/json' \
  -d '{"text":"research the latest Solana news and save it"}'

# voice path (front-end posts a clip)
curl -s localhost:8848/listen -F audio=@clip.wav
```

A research request lands as a linked markdown note under `~/Documents/Winterfell/claw/`.

## Config

- **Vault**: `vault_path` in `config.yaml` (default `~/Documents/Winterfell`).
- **Provider keys**: read from the environment or `.env` in this directory
  (`core/creds.py`) — `OPENROUTER_API_KEY`, `NOVITA_API_KEY`, … per the `llm_chain`
  in `config.yaml`, plus `BRAVE_API_KEY` for research. Any one live key in the chain
  is enough; `prefer_claude_cli: true` runs keyless on the local Claude subscription.
- **CLI model**: `cli_model` (default `sonnet`) pins the model tier for every
  `claude` CLI call, so voice replies never ride the CLI's default. When the
  subscription hits its usage limit, Claw degrades down the provider chain and —
  only if everything is dry — speaks one honest "out of Claude quota" sentence
  instead of reading the limit notice aloud.
- **Voice (TTS)**: `tts.engine` — `kokoro` (default) or `macos_say`.
  `kokoro` is [kokoro-mlx](https://pypi.org/project/kokoro-mlx/): a real neural
  voice (Kokoro-82M) running locally on the Apple GPU — keyless, offline after the
  first model pull, and the reason Claw no longer sounds robotic. Tune it with
  `tts.kokoro_voice` (default `af_heart`; `af_*`/`am_*` US, `bf_*`/`bm_*` UK) and
  `tts.kokoro_speed`.
  `tts.voice` / `tts.rate` now configure the **`say` fallback**, used when
  `engine: macos_say` or whenever kokoro can't load or synthesize (Claw never goes
  mute). The stock `say` voices are the old formant synth — install a premium voice
  (System Settings → Accessibility → Spoken Content → Manage Voices) and name it in
  `tts.voice` to make that fallback bearable. STT model under `stt.model`.
- **Speech is streamed.** Claw speaks each sentence the moment the model finishes
  writing it, so it starts talking *while* it is still generating instead of
  reciting the whole reply at the end. Synthesis runs a sentence ahead of playback
  through one persistent audio stream, so the sentences play back-to-back with no
  gaps — and barge-in (talking over Claw) still cuts it off instantly.

## Packaging (single `.app`)

Packaged installs use `~/.claw/config.yaml` (seeded on first run) and ship Claw Core
inside the app bundle:

```bash
./scripts/build-core.sh              # PyInstaller → core-dist/ (~427MB)
cd voice-app && npm run build && npx electron-builder --mac dir
./scripts/test-packaged-app.sh       # boot bundled core from Claw.app
```

See `SETUP.md` for codesign/notarize env vars when you have an Apple Developer account.

## Roadmap

The full milestone task list lives in `docs/TASKS.md` (Clicky-class cursor buddy:
persistent animated companion, always-on voice, tutor overlays, background agents,
supermemory-backed recall).
