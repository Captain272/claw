#!/usr/bin/env bash
# Claw launcher: OpenClaw gateway -> Claw Core (background) -> supermemory (background).
# Idempotent — anything already listening is left alone. Fully keyless.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

# single source of truth: ports in config.yaml
GATEWAY_PORT="$(awk '/^gateway_port:/ {print $2}' config.yaml)"
GATEWAY_PORT="${GATEWAY_PORT:-18789}"
CORE_PORT="$(awk '/^port:/ {print $2}' config.yaml)"
CORE_PORT="${CORE_PORT:-8848}"
MEMORY_PORT="${SUPERMEMORY_PORT:-8787}"

listening() { lsof -nP -iTCP:"$1" -sTCP:LISTEN >/dev/null 2>&1; }

# 1) OpenClaw gateway (the brain)
if ! listening "${GATEWAY_PORT}"; then
  echo "[claw] starting OpenClaw gateway on :${GATEWAY_PORT} (log: /tmp/claw-gateway.log) ..."
  nohup openclaw gateway --force --port "${GATEWAY_PORT}" > /tmp/claw-gateway.log 2>&1 &
  until listening "${GATEWAY_PORT}"; do sleep 1; done
fi
echo "[claw] gateway up on :${GATEWAY_PORT}."

# 2) Claw Core (voice/brain/memory shell + /v1 claude-CLI bridge), background
if curl -sf --max-time 3 "http://127.0.0.1:${CORE_PORT}/health" >/dev/null 2>&1; then
  echo "[claw] core already up on :${CORE_PORT}."
else
  echo "[claw] starting Claw Core on :${CORE_PORT} (log: /tmp/claw-core.log) ..."
  nohup "$HERE/.venv/bin/python" -m core.server > /tmp/claw-core.log 2>&1 &
  # STT warm-up runs before the port binds (~25s) — give it time.
  for _ in $(seq 1 90); do
    curl -sf --max-time 2 "http://127.0.0.1:${CORE_PORT}/health" >/dev/null 2>&1 && break
    sleep 1
  done
  if ! curl -sf --max-time 2 "http://127.0.0.1:${CORE_PORT}/health" >/dev/null 2>&1; then
    echo "[claw] core failed to start — see /tmp/claw-core.log" >&2
    exit 1
  fi
  echo "[claw] core up."
fi

# 3) supermemory (semantic memory index; keyless via the core's /v1 bridge), background
if listening "${MEMORY_PORT}"; then
  echo "[claw] supermemory already up on :${MEMORY_PORT}."
else
  echo "[claw] starting supermemory on :${MEMORY_PORT} (log: .supermemory/server.log) ..."
  mkdir -p "$HERE/.supermemory"
  nohup "$HERE/scripts/memory.sh" > "$HERE/.supermemory/server.log" 2>&1 &
  for _ in $(seq 1 60); do
    listening "${MEMORY_PORT}" && break
    sleep 1
  done
  if listening "${MEMORY_PORT}"; then
    echo "[claw] supermemory up."
  else
    echo "[claw] WARNING: supermemory did not come up — see .supermemory/server.log" >&2
    echo "[claw] (Claw still works: memory falls back to the vault keyword scan.)" >&2
  fi
fi

echo
echo "[claw] ready."
echo "  gateway      http://127.0.0.1:${GATEWAY_PORT}   (log: /tmp/claw-gateway.log)"
echo "  core         http://127.0.0.1:${CORE_PORT}    (log: /tmp/claw-core.log)"
echo "  supermemory  http://127.0.0.1:${MEMORY_PORT}    (log: .supermemory/server.log)"
