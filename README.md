# Claw

**A system-wide voice copilot for macOS.** Press a hotkey on any screen, talk, and
Claw answers out loud — grounded in your Obsidian vault, aware of what’s on screen,
and able to click, research, and run background agents. Not a chatbot in a tab.
It belongs to the machine.

```
  hold Right Option · speak · release
              │
              ▼
     ┌────────────────┐     local STT (parakeet-mlx)
     │   voice-app    │──── transcript + optional screenshot
     │   (Electron)   │
     └───────┬────────┘
             │  POST /ask  or  /listen
             ▼
     ┌────────────────┐
     │   Claw Core    │  FastAPI · loopback :8848
     │   core/router  │──► classify → lane → {answer, speak, …}
     └───────┬────────┘
             │
     ┌───────┼────────┬──────────┬────────────┐
     ▼       ▼        ▼          ▼            ▼
  Obsidian  Brave   Claude    Accessibility  kokoro-mlx
  vault     search  Agent SDK  + pointer     (neural TTS)
```

> Rewritten from the old `job-radar` project. The job scanner lives in `RETIRED/`
> and is frozen — never modify it.

---

## Why it feels different

Four rules drive every design choice:

1. **Fast conversational path.** Voice Q&A must answer in ~1–3s. The slow agent
   (Claude Agent SDK, 20–300s) runs only as a **background job** — never on the
   hot path that made earlier builds “feel like ChatGPT.”
2. **Fail soft everywhere.** Dead providers, dry quota, missing permissions,
   hung subprocesses — all degrade to a spoken sentence. An outage must never
   crash the assistant.
3. **Speech-first.** Replies are concise, no markdown headers, with a `SUMMARY:`
   line for TTS. Speech streams sentence-by-sentence as the model generates.
4. **Vault is truth.** Obsidian markdown is the canonical memory. supermemory is
   only a retrieval index with vault fallback — every fact Claw “knows” is a
   file you can open and correct.

---

## Quick start

```bash
# one-time
brew install ffmpeg
pyenv local 3.12.3 && python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pip install --no-deps kokoro-mlx   # see SETUP.md — avoids pulling torch

# start Core + supermemory
./scripts/claw.sh

# smoke test (no mic)
curl -s localhost:8848/health
curl -s localhost:8848/ask -H 'content-type: application/json' \
  -d '{"text":"what is 2 plus 2"}'
```

Daily use: `./scripts/talk.sh` (hold-to-talk) or `./scripts/wake.sh` (always-on
“hey claw …”). Full setup, permissions, and packaging → **[SETUP.md](SETUP.md)**.

---

## Lanes

Classification is **keyword matching** in `core/router.py` — zero model calls on
the common path. Triggers live in `config.yaml`; order matters (point before
status before capture before recall …).

| Lane | When you say… | What runs | Speed |
|---|---|---|---|
| **point** | “click home”, “type X into …” | Accessibility locate → mouse | ~0.5–5s |
| **status** | “what are my agents doing?” | job registry | instant |
| **capture** | “remember that …” | direct vault write | instant |
| **recall** | “what did I decide about …” | vault + supermemory | ~1–3s |
| **screen** | “summarize that”, “what’s this” | OS context + vision | ~1–4s |
| **guide** | “teach me / walk me through …” | plan + boxed UI targets | ~3–8s |
| **think** | “think through / figure out why …” | deeper CLI pass (opus) | ~10–30s |
| **agent** | “schedule / send / claw agent …” | Claude Agent SDK as `/jobs` | async ack |
| **research** | “research / look up / latest …” | Brave + chain → optional note | ~3–8s |
| **fast** | everything else | provider chain / `claude` CLI | ~1–3s |

Always-on wake: say **“hey claw …”** (chat) or **“claw agent …”** (background
job); everything else is dropped locally. Barge-in stops speech the moment you
start talking.

---

## Code walkthrough

Claw is two processes that talk over loopback HTTP.

### 1. The request path (end-to-end)

```
mic / hotkey
    → voice-app records audio (or you POST text)
    → Core: POST /listen  (STT)  or  POST /ask
    → router.classify(text)           # pure, trigger-based
    → router.answer(_stream)          # lane handler
    → { route, answer, speak, note_path, …extras }
    → TTS speaks `speak` (streaming deltas when the lane supports it)
    → Electron draws buddy state / overlay targets / job celebration
```

**Contract every lane returns** (Electron depends on these keys):

```json
{
  "route": "fast",
  "answer": "full text for the UI / vault",
  "speak": "short speech-friendly summary",
  "note_path": null,
  "targets": [{ "x": 120, "y": 340, "w": 80, "h": 24, "label": "…" }],
  "job_id": "…"
}
```

`targets` drive the overlay: a tight **box** when Accessibility gave `w`/`h`, a
pulsing **ring** when only vision returned a point. `point` is kept for back-compat.

---

### 2. `core/` — Claw Core (Python 3.12 / FastAPI)

| File | Role |
|---|---|
| **`server.py`** | Loopback HTTP. `/health`, `/ask`, `/listen`, `/speak`, `/jobs`, `/skills`, OpenAI-compatible `/v1/chat/completions` bridge onto the local `claude` CLI. Streams TTS via `SentenceSpeaker` as deltas arrive. |
| **`router.py`** | The orchestrator. `classify()` picks a lane; `answer` / `answer_stream` run it, persist, return the contract. Docstrings here are the design bible — read them before changing routing. |
| **`config.py`** | Loads `config.yaml` (dev) or `~/.claw/config.yaml` (packaged). **Never hardcode** ports, models, paths, or triggers. |
| **`fast.py`** | Fast lane: `claude -p` (keyless subscription) or the `llm_chain` of OpenAI-compatible providers. Self-escalates to **think** when the model replies with the `NEED_TOOLS` sentinel. |
| **`think.py`** | Synchronous deeper pass with CLI tools (`Read`, `WebSearch`). Spoken ack fires immediately so you’re not left in silence. |
| **`brain.py`** | Agent lane — thin wrapper over the **Claude Agent SDK**. In-process, no gateway daemon. Auth = local `claude` CLI OAuth (subscription). Tool fence is `agent_tools` in config (`allowed_tools` only auto-approves). |
| **`jobs.py`** | Background job registry. Agent turns ack immediately with `job_id`; completion → notification + speech + vault note. Buddy celebrates when Companion polls `/jobs`. |
| **`agents.py`** | Saved, schedulable agents (`~/.claw/agents/*.md`). Same job machinery as one-shot “claw agent …”. Honest about laptop constraints: nothing fires while Claw is quit or the Mac is asleep. |
| **`context.py`** | Assembles the system prompt: Tier‑0 profile + skills + relevant vault notes (+ OS screen block for on-screen lanes). |
| **`profile.py`** | Tier 0 — who you are. Reads `<vault>/USER.md` into **every** lane, unconditionally. One fact, one home. |
| **`profile_store.py`** + **`autofill.py`** | Typed autofill facts (`~/.claw/profile.yaml`). Lookup returns one value or nothing — never a fuzzy guess for a PAN/phone. Sensitive values never enter prompts; substituted only at type time. |
| **`memory.py`** | Obsidian vault: notes with `[[wikilinks]]`, daily log, keyword retrieval, auto-capture (from **your** utterance only — never the model’s answer), supersession of stale facts by `fact_key`. |
| **`memory_backend.py`** | `vault` \| `supermemory` retrieval. Vault stays canonical; supermemory fails soft. |
| **`screen.py`** | OS-grounded context: NSWorkspace (frontmost app), Accessibility (window + real control frames), AppleScript (browser URL). |
| **`pointer.py`** | Resolves click targets against AX elements **before** vision fallback; drives mouse-controller. |
| **`skills.py`** | Skills Library (`~/.claw/skills/*.md`). Active skill bodies inject into the system prompt — toggling one in Settings changes real replies. |
| **`integrations.py`** | “Connect Gmail / Calendar / …” pitches + MCP registry (`~/.claw/mcp.json`). |
| **`stt.py`** / **`tts.py`** | Local parakeet-mlx STT; kokoro-mlx neural TTS with macOS `say` fallback. Streaming sentence playback + barge-in. |
| **`log.py`** | Structured logging with `[claw]` prefix; redacts secrets on the composed line. |

Entry: `python -m core.server` (what `./scripts/claw.sh` starts).

---

### 3. `voice-app/` — Electron front-end

electron-vite · React 19 · Tailwind 4. Main process owns OS integration; renderers
are sandboxed and talk only through `preload.ts` IPC.

| Area | What it does |
|---|---|
| **`electron/main.ts`** | App lifecycle, global hotkey, settings, wires buddy / overlay / notch / tray. |
| **`electron/clawCore.ts`** | Talks to Core at `127.0.0.1:8848`; health poll → offline pill / buddy `offline`. |
| **`electron/backend.ts`** | Spawns Core (repo `.venv` in dev; bundled PyInstaller binary when packaged). |
| **`electron/buddy.ts`** | Transparent, click-through, always-on-top companion that follows the cursor. |
| **`electron/overlay.ts`** | Full-screen highlight boxes/rings for `targets` from guide/point. |
| **`electron/keyboard.ts`** | Global hold-to-talk (Accessibility permission). |
| **`renderer/buddy/`** | SVG buddy states: idle / listening / thinking / speaking / celebrating / offline. |
| **`renderer/overlay/`** | Draws the highlight + caption. |
| **`renderer/app/`** | Settings, Skills gallery, Agents, Onboarding, History, Companion chat. |

Packaged installs seed config at `~/.claw/config.yaml` and ship Core inside the
`.app` bundle (`./scripts/build-core.sh`).

---

### 4. Memory model (three tiers)

```
Tier 0  profile.py     USER.md          always injected · small · stable
Tier 1  memory.py      vault/claw/      episodic facts · retrieved on relevance
        + autosupercession by fact_key · never stores model hallucinations
Index   memory_backend supermemory      semantic search · vault fallback
```

Auto-capture runs on a background thread after a turn: a free local first-person
regex, then a model gate that must agree the fact is durable. It reads **only
what you said**.

---

### 5. Screen awareness (not pixel guessing)

On-screen lanes (`screen` / `guide` / `point`) prepend `context.screen_block()`:

- **NSWorkspace** → frontmost app  
- **Accessibility API** → focused window title/bounds + real frames of controls  
- **AppleScript** → browser active-tab URL  
- **Screenshot** still rides along — AX knows names/frames; vision reads canvases  

Missing Accessibility or Automation permission fails soft to pixels-only behavior.
Knobs: the `screen_*` keys in `config.yaml`.

---

### 6. Config & secrets

| | |
|---|---|
| **Source of truth** | `config.yaml` (dev) / `~/.claw/config.yaml` (packaged) |
| **Secrets** | `.env` (gitignored) via `core/creds.py` — never committed, never logged |
| **Keys** | Any one live key in `llm_chain` is enough; `prefer_claude_cli: true` runs keyless on the Claude subscription |
| **Voice** | `tts.engine: kokoro` (default) or `macos_say`; STT under `stt.model` |
| **App prefs** | `~/Library/Application Support/claw/settings.json` — Electron-side, e.g. `presenceMode`, `backgroundApp`, `hotkey` |

Comments in `config.yaml` explain most design decisions — treat them as docs.

**The global hotkey** defaults to `⌃⌥D` (Control+Option+D) and toggles the hands-free
companion. It is registered with `globalShortcut`, which is **system-wide** — the chord
stops reaching every other app on the Mac — so the default deliberately avoids the ones
real apps use (it was `⌘D` once, which ate select-next-occurrence in VS Code and
bookmark-page in Chrome). Change it with `hotkey` in `settings.json` (or `CLAW_HOTKEY`),
and set it to `"none"` to rely on Fn / Caps Lock / Right-Option and the wake word instead.
Claw's window is raised but never focused, so the hotkey cannot move your caret.

---

## Layout

```
core/                 FastAPI backend (this is the brain)
voice-app/            Electron front-end
  electron/             main process (hotkey, buddy, overlay, Core spawn)
  renderer/             React UI (buddy, overlay, settings, skills, agents)
config.yaml           vault, models, triggers, ports — single source of truth
scripts/
  claw.sh               start Core + supermemory
  talk.sh / wake.sh     hold-to-talk / always-on wake word
  test.sh               pytest wrapper (make test)
  build-core.sh         PyInstaller → core-dist/
docs/TASKS.md         milestone tracker (M0–M8)
docs/REVAMP.md        phased revamp plan
bench/                ClawBench — scored benchmark for the brain (make bench)
tests/                ~180 offline pytest tests (make test)
RETIRED/              frozen old job-radar scanner
```

---

## Develop & verify

```bash
make install-dev          # pytest + fixtures
make test                 # default suite — fast, offline, ZERO claude CLI calls
make test-live            # burns subscription quota — only when you mean it
make typecheck && make build   # voice-app
make check                # what CI runs (.github/workflows/ci.yml)
```

`make bench` is the other half: `bench/` scores the brain itself across six
dimensions and prints one number, so a change to the prompt, the tools, or
`brain_mode` can be shown to be an improvement instead of asserted to be one.
`make bench-compare` runs router vs agentic on identical scenarios. Unlike `make
test`, it **burns quota** — one scenario is one real turn — so `make bench-inventory`
prints the bill first. See [bench/README.md](bench/README.md).
`make bench-reliability` runs three trials and then prints the agentic metrics (pass^k,
trajectory match, prompt-injection attack rate, latency); `make bench-agentic` re-prints
them for the newest run, free. The benchmark's core runs in `dry_act`, so the agent's
clicks and key presses are traced but never reach your machine.

A test run must cost **zero tokens**. `tests/conftest.py` installs autouse guards
that raise if anything tries the network or the real `claude` CLI. `@pytest.mark.live`
is deselected by default. `HOME` is rehomed to a temp dir so tests never touch
your real vault or `~/.claw/`.

Manual smoke after Core is up:

```bash
curl -s localhost:8848/ask -H 'content-type: application/json' \
  -d '{"text":"research the latest on MLX and save it"}'
```

---

## Packaging

```bash
./scripts/build-core.sh              # PyInstaller → core-dist/ (~427MB)
cd voice-app && npm run build && npx electron-builder --mac dir
./scripts/test-packaged-app.sh       # boot bundled Core from Claw.app
```

Codesign / notarize env vars → **[SETUP.md](SETUP.md)**.

---

## Roadmap

Milestone history: **[docs/TASKS.md](docs/TASKS.md)**.  
Active revamp (buddy polish, rolling screen context, auto-start, …):
**[docs/REVAMP.md](docs/REVAMP.md)**.

Agent conventions for contributors and coding agents: **[AGENTS.md](AGENTS.md)**.
