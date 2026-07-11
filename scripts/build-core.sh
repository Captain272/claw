#!/usr/bin/env bash
# Build the packaged Claw Core binary (PyInstaller one-folder, REVAMP Phase A3).
#
#   ./scripts/build-core.sh             -> core-dist/claw-core/  (+ claw-core binary)
#   ./scripts/build-core.sh --test      -> also boot the build on a spare port with
#                                          a throwaway HOME and verify /health
#   ./scripts/build-core.sh --test-only -> boot-test an existing build (no rebuild)
#
# The output folder is what electron-builder ships into Claw.app/Contents/
# Resources/core-dist (see voice-app/electron-builder.yml extraResources).
# Run this BEFORE `npx electron-builder --mac` or packaging fails on the
# missing extraResources folder.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
cd "$HERE"

PY="$HERE/.venv/bin/python"
BIN="$HERE/core-dist/claw-core/claw-core"

boot_test() {
  # Boot on a spare port with an ISOLATED HOME so the user's real ~/.claw is
  # never created/touched. HF_HOME must point at the real hub cache — the STT
  # model is ~2.5GB and /tmp often lacks space for a fresh download.
  local REAL_HOME="${HOME}"
  local HF_CACHE="${HF_HOME:-${REAL_HOME}/.cache/huggingface}"
  local PORT="${CLAW_TEST_PORT:-8899}"
  local FAKE_HOME LOG PID ok
  FAKE_HOME="$(mktemp -d /tmp/claw-core-boottest.XXXXXX)"
  LOG="$FAKE_HOME/boot.log"
  echo "[build-core] boot test on :$PORT (HOME=$FAKE_HOME, HF_HOME=$HF_CACHE) ..."
  HOME="$FAKE_HOME" HF_HOME="$HF_CACHE" \
    "$BIN" --port "$PORT" >"$LOG" 2>&1 &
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
    echo "[build-core] boot test PASSED: /health ok on :$PORT"
    grep -m1 -E "STT|Uvicorn running|Application startup" "$LOG" || true
  else
    echo "[build-core] boot test FAILED — log tail:" >&2
    tail -25 "$LOG" >&2
  fi
  kill "$PID" 2>/dev/null || true
  wait "$PID" 2>/dev/null || true
  rm -rf "$FAKE_HOME"
  [ -n "$ok" ] || exit 1
}

case "${1:-}" in
  --test-only)
    [ -x "$BIN" ] || { echo "[build-core] no build at $BIN — run without --test-only first" >&2; exit 1; }
    boot_test
    exit 0
    ;;
esac

[ -x "$PY" ] || { echo "[build-core] no .venv — create it and pip install -r requirements.txt" >&2; exit 1; }
"$PY" -c "import PyInstaller" 2>/dev/null || {
  echo "[build-core] PyInstaller missing — .venv/bin/pip install -r requirements.txt" >&2; exit 1; }

echo "[build-core] building core-dist/claw-core (one-folder) ..."
rm -rf "$HERE/core-dist" "$HERE/build/pyinstaller"
"$PY" -m PyInstaller scripts/claw-core.spec \
  --distpath "$HERE/core-dist" \
  --workpath "$HERE/build/pyinstaller" \
  --noconfirm --log-level WARN

[ -x "$BIN" ] || { echo "[build-core] FAILED: $BIN not produced" >&2; exit 1; }
echo "[build-core] built: $BIN ($(du -sh "$HERE/core-dist/claw-core" | cut -f1))"

if [ "${1:-}" = "--test" ]; then
  boot_test
fi
