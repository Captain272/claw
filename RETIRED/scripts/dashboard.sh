#!/bin/bash
# Launch the Job Radar dashboard, then open it in the browser.
cd "$(dirname "$0")/.." || exit 1
PORT=8765
( sleep 1; open "http://localhost:$PORT" ) &   # macOS: open browser once server is up
exec python3 web/serve.py
