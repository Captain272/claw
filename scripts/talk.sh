#!/usr/bin/env bash
# Hold-to-talk client. Make sure Claw Core is running (./scripts/claw.sh) first.
set -euo pipefail
HERE="$(cd "$(dirname "$0")/.." && pwd)"
exec "$HERE/.venv/bin/python" -m core.trigger "$@"
