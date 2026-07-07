#!/bin/bash
# Daily job-radar scan. Installed via crontab (see README).
# Uses system python3 (stdlib only) so it works without pyenv under cron.
cd "$(dirname "$0")/.." || exit 1
echo "===== $(date) =====" >> runs/cron.log
/usr/bin/python3 radar.py >> runs/cron.log 2>&1
echo "exit $?" >> runs/cron.log
