#!/usr/bin/env bash
# Always-on wake-word mode — say "hey claw …" (or "claw agent …" for background
# agents). Utterances without a wake word are transcribed locally and dropped.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
exec "$HERE/.venv/bin/python" -m core.companion --wake
