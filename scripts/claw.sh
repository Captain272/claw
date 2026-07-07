#!/usr/bin/env bash
# Claw Core launcher: ensures the OpenClaw gateway is up, then starts Claw Core.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

# single source of truth: gateway_port in config.yaml (fallback 18789)
GATEWAY_PORT="$(awk '/^gateway_port:/ {print $2}' config.yaml)"
GATEWAY_PORT="${GATEWAY_PORT:-18789}"

# 1) OpenClaw gateway (the brain) — start if not already listening
if ! lsof -nP -iTCP:${GATEWAY_PORT} -sTCP:LISTEN >/dev/null 2>&1; then
  echo "[claw] starting OpenClaw gateway on :${GATEWAY_PORT} ..."
  nohup openclaw gateway --force --port ${GATEWAY_PORT} > /tmp/claw-gateway.log 2>&1 &
  until lsof -nP -iTCP:${GATEWAY_PORT} -sTCP:LISTEN >/dev/null 2>&1; do sleep 1; done
fi
echo "[claw] gateway up."

# 2) Claw Core (voice/brain/memory shell)
echo "[claw] starting Claw Core ..."
exec "$HERE/.venv/bin/python" -m core.server
