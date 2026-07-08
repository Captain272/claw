# Agent guide — Claw

This repo (dir name `job-radar` is historical) is **Claw**, a personal voice copilot
for macOS: a Python FastAPI core (`core/`, loopback :8848) + an Electron front-end
(`voice-app/`). Detailed rules live in `.cursor/rules/` — this file is the summary.

## Map

- `core/` — FastAPI backend. Lane routing in `core/router.py`; every lane returns
  `{route, answer, speak, note_path}`. All config comes from `config.yaml` via
  `core/config.py` — never hardcode ports, paths, models, or triggers.
- `voice-app/` — electron-vite + React 19 + Tailwind 4. Main process in `electron/`,
  UI in `renderer/`, IPC only through `preload.ts`.
- `docs/TASKS.md` — milestone tracker; flip checkboxes when you complete listed work.
- `RETIRED/` is the frozen old project — never modify it. Secrets are in `.env` —
  never commit or print them.

## Core design rules

1. **Fast conversational path.** Replies must be ~1–3s. The slow OpenClaw/claude-cli
   agent (60–300s) runs only as a background job (`core/jobs.py`), never on voice Q&A.
2. **Fail soft everywhere.** Providers, search, memory, vision all degrade down a
   fallback chain and return a spoken error — an outage must never crash the assistant.
3. **Speech-first output.** LLM prompts request concise text, no markdown headers,
   with a `SUMMARY:` line for TTS extraction.
4. **Obsidian vault is canonical memory**; supermemory is only a retrieval index with
   vault fallback.

## Verify before done

- Core: use `.venv/bin/python`; start with `./scripts/claw.sh`; smoke test with
  `curl -s localhost:8848/ask -H 'content-type: application/json' -d '{"text":"..."}'`.
  No test suite exists — the curl checks are the verification.
- voice-app: `npm run build`, then `npx tsc --noEmit -p tsconfig.node.json` and
  `-p tsconfig.web.json` (run inside `voice-app/`).

## Working style

Minimal, scoped diffs; read files and `config.yaml` comments before editing; keep
`README.md`/`SETUP.md`/`docs/TASKS.md` in sync with behavior changes; pin new Python
deps in `requirements.txt`; commit messages use scope prefixes (`Core:`, `voice-app:`,
`docs:`). Never touch `node_modules/`, `dist/`, `build/`, `release/`, `.venv/`.
