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

1. **Fast conversational path.** Replies must be ~1–3s. The slow agent lane
   (`core/brain.py`, the Claude Agent SDK — 20–300s) runs only as a background job
   (`core/jobs.py`), never on voice Q&A.
2. **Fail soft everywhere.** Providers, search, memory, vision all degrade down a
   fallback chain and return a spoken error — an outage must never crash the assistant.
3. **Speech-first output.** LLM prompts request concise text, no markdown headers,
   with a `SUMMARY:` line for TTS extraction.
4. **Obsidian vault is canonical memory**; supermemory is only a retrieval index with
   vault fallback.

## Verify before done

**Run the tests.** `make test` (or `./scripts/test.sh`). Everything below is also
what CI runs (`.github/workflows/ci.yml`), so a green local run is a green PR.

- Core: `make test` — pytest, ~180 tests, ~1.5s, fully offline.
- voice-app: `make typecheck && make build`, or inside `voice-app/`:
  `npx tsc --noEmit -p tsconfig.node.json`, `-p tsconfig.web.json`, `npm run build`.
- Manual smoke (still useful for a real voice turn): start with `./scripts/claw.sh`,
  then `curl -s localhost:8848/ask -H 'content-type: application/json' -d '{"text":"..."}'`.

## Testing

The suite lives in `tests/`. First-time setup: `make install-dev`.

| command | what it does |
| --- | --- |
| `make test` | the default suite — fast, offline, deterministic |
| `make test-live` | **burns Claude subscription quota** — only when you mean it |
| `make check` | test + both typechecks + build (what CI runs) |
| `./scripts/test.sh -k router` | any pytest args pass straight through |

**A test run must cost ZERO tokens.** The user's Claude subscription quota is scarce.
So the default run:

- **never calls the `claude` CLI** and **never touches the network** — `tests/conftest.py`
  installs autouse guards that raise if anything tries. A test that needs the real CLI
  must be marked `@pytest.mark.live`, which `pytest.ini` deselects by default (CI asserts
  that deselection is still in place).
- **never touches the real vault or `~/.claw/`** — `HOME` is rehomed to a temp dir before
  `core` is imported.
- **never plays audio** — TTS is stubbed.

Marks: `live` (real CLI/network — deselected by default), `macos` (Accessibility /
NSWorkspace / `say` — skipped automatically on the Linux CI runner).

What's covered, and why each part exists:

- `test_router_classify.py` — `classify()` is pure and is where the sharpest bugs have
  lived. Table-driven over the **real** trigger lists in `config.yaml`, plus explicit
  regression tests for bugs that shipped (the bare `click home` verb; deictic
  "summarize that" falling into the screen-blind fast lane and fabricating a recruiter).
- `test_router_lanes.py` — every lane returns `{route, answer, speak, note_path}`, plus
  lane extras (`targets`/`point`, `job_id`). Includes the `want_save` operator-precedence
  regression.
- `test_http_contract.py` — the same contract asserted at the **HTTP layer** via FastAPI's
  `TestClient`. These survive refactors: if `/ask` still returns the contract, the renderer
  still works, whatever moved underneath.
- `test_failsoft.py` — the repo's #1 rule, proven: dead LLM, dry quota, no screenshot, no
  Accessibility permission, malformed skill file, hung subprocess, unreadable vault. Every
  one must degrade to a spoken sentence, never raise into a voice turn.
- `test_memory_backend.py` — read-only. Pins the `containerTag` (singular, for
  `/v3/documents`) vs `containerTags` (plural array, for `/v3/search`) asymmetry that
  silently returned zero results for weeks.
- `test_log.py` — proves `core/log.py` never leaks a secret.

**Known-broken behaviour is pinned with `@pytest.mark.xfail(strict=True)`**, never deleted
and never weakened. Each xfail's `reason` names the file, the cause and the fix. A strict
xfail flips the build red the moment someone fixes the bug — that's the signal to delete
the marker, not the test.

## Logging

Use `core/log.py`, not `print()`:

```python
from .log import get_logger
log = get_logger(__name__)
log.info("skills: %d active of %d", n_active, n_total)   # -> [claw] skills: 3 active of 5
```

The `[claw] ` prefix is preserved on every line (people grep for it). Level comes from
`log_level` in config, overridden by `CLAW_LOG_LEVEL`; `CLAW_LOG_JSON=1` switches to
one JSON object per line.

**Never log secrets.** No API keys, nothing from `.env`, and nothing from the structured
profile store (PAN / DOB / bank / passport). `core/log.py` redacts on the *composed* log
line — so `log.info("dob: %s", dob)` is scrubbed even though neither the format string nor
the argument is a secret on its own — but the filter is the safety net, not the plan: use
`log.safe(obj)` for dicts and `log.mask(v)` for a value you know is sensitive.

## Working style

Minimal, scoped diffs; read files and `config.yaml` comments before editing; keep
`README.md`/`SETUP.md`/`docs/TASKS.md` in sync with behavior changes; pin new Python
deps in `requirements.txt`; commit messages use scope prefixes (`Core:`, `voice-app:`,
`docs:`). Never touch `node_modules/`, `dist/`, `build/`, `release/`, `.venv/`.
