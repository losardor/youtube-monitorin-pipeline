#!/usr/bin/env bash
# ytmon healthcheck, 12:46 Europe/Rome. Alerts via the vendored notify.py
# (Gmail SMTP, ~/.taiwa_notify_secrets), one thread per Pacific day.
#
# Alerts when any of these holds:
#   - the expected run day (today after 12:00 Rome, else yesterday) is missing
#     a run_log row for any of the four stages -- a crashed stage writes none
#   - a stage that day started with due > 0 and produced 0 output
#   - no run_log row finished in the last 36 hours
#   - the last run spent 0 units (sweep_comments rows never count as the run)
#   - sweep.expected is true and no sweep_comments row finished in 36 hours
#   - harvest_comments logged 0 items while discover_uploads logged > 0 new videos
#   - free space on the data mount (YTMON_DATA_MOUNT, default /data) under 10 GB
#   - NAS usage under ytmon/ grew more than 25% in a day (runaway backfill)
set -euo pipefail

. "$(dirname "${BASH_SOURCE[0]}")/paths.sh"
unset YOUTUBE_API_KEY          # the healthcheck makes no API call
cd "$ROOT"
exec .venv/bin/python deploy/healthcheck.py "$@"
