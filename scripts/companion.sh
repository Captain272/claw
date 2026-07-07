#!/usr/bin/env bash
# Companion mode — start once, then just talk. Needs Claw Core running (./scripts/claw.sh).
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
exec "$HERE/.venv/bin/python" -m core.companion
