#!/usr/bin/env bash
#
# The one-liner: ./scripts/test.sh
#
# Runs the DEFAULT suite — fast, offline, deterministic, and it never invokes the
# `claude` CLI. That last part is not a nicety: the user's subscription quota is
# scarce, so `live` tests are deselected by default (pytest.ini) and the suite hard-
# blocks the network and the CLI at runtime (tests/conftest.py). A test run must
# cost zero tokens.
#
#   ./scripts/test.sh              # the default suite
#   ./scripts/test.sh -k router    # pass any pytest args straight through
#   ./scripts/test.sh --live       # ALSO run @pytest.mark.live (BURNS QUOTA)
#
set -euo pipefail
cd "$(dirname "$0")/.."

PY=".venv/bin/python"
[ -x "$PY" ] || PY="$(command -v python3)"

if ! "$PY" -c "import pytest" 2>/dev/null; then
  echo "[claw] pytest is missing — installing test deps into the venv"
  "$PY" -m pip install -q -r requirements-dev.txt
fi

if [ "${1:-}" = "--live" ]; then
  shift
  echo "[claw] WARNING: running LIVE tests — these call the real \`claude\` CLI and"
  echo "[claw] WARNING: burn subscription quota. Ctrl-C now if that wasn't intended."
  exec "$PY" -m pytest -m live "$@"
fi

exec "$PY" -m pytest "$@"
