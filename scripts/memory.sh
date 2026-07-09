#!/usr/bin/env bash
# Supermemory local server launcher — Claw's semantic memory index, fully KEYLESS.
#
# No external LLM providers: the memory agent's LLM calls are routed to Claw
# Core's OpenAI-compatible bridge (POST /v1/chat/completions), which runs on the
# local `claude` CLI (Claude subscription auth). Embeddings are fully local
# (Xenova/bge-base-en-v1.5, cached in .supermemory/models). On localhost the
# server auto-authenticates requests — no SUPERMEMORY_API_KEY needed either.
#
# Data lives in <repo>/.supermemory/ (gitignored). Port: 8787 (SUPERMEMORY_PORT).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

CORE_PORT="$(awk '/^port:/ {print $2}' config.yaml)"
CORE_PORT="${CORE_PORT:-8848}"

# The memory agent needs the /v1 bridge, which lives inside Claw Core.
if ! curl -sf --max-time 3 "http://127.0.0.1:${CORE_PORT}/health" >/dev/null 2>&1; then
  echo "[memory] Claw Core is NOT running on :${CORE_PORT} — supermemory's memory agent"
  echo "[memory] needs its /v1/chat/completions bridge (keyless claude CLI)."
  echo "[memory] Start it first:  ./scripts/claw.sh"
  exit 1
fi

export OPENAI_API_KEY="claw-local-keyless"          # dummy — only passes the boot check
export OPENAI_BASE_URL="http://127.0.0.1:${CORE_PORT}/v1"
export OPENAI_MODEL="${OPENAI_MODEL:-claude-local}"
export OPENAI_FAST_MODEL="${OPENAI_FAST_MODEL:-claude-local}"
export OPENAI_TEXT_MODEL="${OPENAI_TEXT_MODEL:-claude-local}"
export SUPERMEMORY_PORT="${SUPERMEMORY_PORT:-8787}"

exec "$HOME/.local/bin/supermemory-server"
