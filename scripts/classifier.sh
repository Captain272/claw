#!/usr/bin/env bash
# Local lane classifier — the free routing tie-breaker (core/router.py).
#
# WHY: for a triggerless query >6 words, core/router.py can ask a LOCAL model which
# lane to use instead of guessing "fast". That does NOT remove a Claude call (the
# fast lane runs either way) — what it removes is the DOUBLE call: a mis-routed
# query answers on the fast lane (sonnet), self-escalates on NEED_TOOLS, and re-runs
# the whole question on the think lane (OPUS). That is the expensive path.
#
# STATUS: OFF by default. Qwen2.5-0.5B was tested (2026-07-13) and is DEGENERATE for
# this prompt — it answered "think" to every query, which would route everything to
# opus and make the bill WORSE. A 3B+ instruct model is the realistic floor.
#
#   ./scripts/classifier.sh              # start with the default model
#   ./scripts/classifier.sh <hf-repo>    # start with another
#
# Then set `lane_classifier_url: "http://127.0.0.1:8080"` in ~/.claw/config.yaml —
# but VERIFY the lane spread first (see the check printed at the end).
set -euo pipefail

MODEL="${1:-Qwen/Qwen2.5-3B-Instruct-GGUF:Q4_K_M}"
PORT="${CLASSIFIER_PORT:-8080}"
LOG=/tmp/claw-classifier.log

if ! command -v llama-server >/dev/null 2>&1; then
  echo "[claw] llama-server not found — brew install llama.cpp" >&2
  exit 1
fi

if lsof -nP -iTCP:"$PORT" -sTCP:LISTEN >/dev/null 2>&1; then
  echo "[claw] classifier already listening on :${PORT}."
  exit 0
fi

echo "[claw] starting classifier on :${PORT} (model: ${MODEL}, log: ${LOG})"
echo "[claw] first run downloads the model — this can take a few minutes."
nohup llama-server -hf "$MODEL" --port "$PORT" --host 127.0.0.1 \
  -c 2048 -ngl 99 > "$LOG" 2>&1 &

for _ in $(seq 1 300); do
  curl -sf --max-time 2 "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1 && break
  sleep 2
done

if ! curl -sf --max-time 2 "http://127.0.0.1:${PORT}/v1/models" >/dev/null 2>&1; then
  echo "[claw] classifier did not come up — see ${LOG}" >&2
  exit 1
fi

cat <<EOF

[claw] classifier up on http://127.0.0.1:${PORT}

  VERIFY IT BEFORE YOU TRUST IT. A classifier that collapses to one lane is worse
  than none — if it always says "think", every ambiguous query goes to opus.

    .venv/bin/python -c "
from core import router
for q in ['go ahead and book me a table for two on friday evening',
          'what were the headlines coming out of the fed meeting today',
          'can you take a look at why the deployment keeps falling over']:
    print(router.classify(q), '<-', q)"

  You want a SPREAD (agent / research / think), not the same word three times.
  If it spreads: set lane_classifier_url: "http://127.0.0.1:${PORT}" in ~/.claw/config.yaml
EOF
