#!/usr/bin/env bash
# Relaunch Claw the ONLY way that works for the locally re-signed build.
#
# The self-signed Claw.app trips macOS's launch constraint when started via `open` /
# double-click ("Launch Constraint Violation — Code Signature Invalid" → instant SIGKILL).
# launchd starts it in a context that bypasses that check — and it's also what lets Claw
# hold the Screen-Recording / Accessibility grants by its own identity. So: always launch
# through here, never by double-clicking the app.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
APP="$HERE/voice-app/release/mac-arm64/Claw.app"
BIN="$APP/Contents/MacOS/Claw"
LABEL="com.hamhey.claw"

[ -x "$BIN" ] || { echo "[relaunch] no built app at $BIN — build it first." >&2; exit 1; }

echo "[relaunch] stopping any running Claw …"
launchctl remove "$LABEL" 2>/dev/null || true
osascript -e 'quit app "Claw"' 2>/dev/null || true
sleep 1
pkill -9 -f "Claw.app" 2>/dev/null || true
pkill -9 -f "core-dist/claw-core/claw-core" 2>/dev/null || true
sleep 1

echo "[relaunch] launching via launchd …"
launchctl submit -l "$LABEL" -- "$BIN"

CORE_PORT="$(awk '/^port:/ {print $2}' "$HERE/config.yaml" 2>/dev/null)"; CORE_PORT="${CORE_PORT:-8848}"
echo "[relaunch] waiting for core on :$CORE_PORT (STT warmup ~25s) …"
for _ in $(seq 1 45); do
  if curl -sf --max-time 2 "http://127.0.0.1:${CORE_PORT}/health" >/dev/null 2>&1; then
    echo "[relaunch] Claw is up ✓"
    exit 0
  fi
  sleep 2
done
echo "[relaunch] app launched, but core /health didn't answer yet — it may still be warming." >&2
