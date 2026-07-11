#!/usr/bin/env bash
# Smoke-test the packaged Claw.app bundled core (REVAMP A3).
#
#   ./scripts/test-packaged-app.sh [path/to/Claw.app]
#
# Boots Resources/core-dist/claw-core/claw-core on a spare port with an isolated
# HOME (same harness as build-core.sh --test-only). Does NOT launch the GUI —
# use this in CI or after `npx electron-builder --mac dir`.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
APP="${1:-$HERE/voice-app/release/mac-arm64/Claw.app}"
BIN="$APP/Contents/Resources/core-dist/claw-core/claw-core"

[ -x "$BIN" ] || {
  echo "[test-packaged] no bundled core at $BIN" >&2
  echo "[test-packaged] build first: ./scripts/build-core.sh && cd voice-app && npx electron-builder --mac dir" >&2
  exit 1
}

REAL_HOME="${HOME}"
HF_CACHE="${HF_HOME:-${REAL_HOME}/.cache/huggingface}"
PORT="${CLAW_TEST_PORT:-8898}"
FAKE_HOME="$(mktemp -d /tmp/claw-packaged-boottest.XXXXXX)"
LOG="$FAKE_HOME/boot.log"

echo "[test-packaged] boot $BIN on :$PORT (HOME=$FAKE_HOME, HF_HOME=$HF_CACHE) ..."
HOME="$FAKE_HOME" HF_HOME="$HF_CACHE" "$BIN" --port "$PORT" >"$LOG" 2>&1 &
PID=$!
ok=""
for _ in $(seq 1 120); do
  if curl -sf --max-time 2 "http://127.0.0.1:$PORT/health" | grep -q '"ok":true'; then
    ok=1; break
  fi
  kill -0 "$PID" 2>/dev/null || break
  sleep 1
done
if [ -n "$ok" ]; then
  echo "[test-packaged] PASSED: /health ok on :$PORT"
  grep -m1 -E "STT|Uvicorn running|Application startup" "$LOG" || true
else
  echo "[test-packaged] FAILED — log tail:" >&2
  tail -25 "$LOG" >&2
fi
kill "$PID" 2>/dev/null || true
wait "$PID" 2>/dev/null || true
rm -rf "$FAKE_HOME"
[ -n "$ok" ] || exit 1
