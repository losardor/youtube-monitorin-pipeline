#!/usr/bin/env bash
# End-of-day quota sweep: `daily.py run --sweep`, tier 0 comments, oldest
# first, on whatever the Pacific day has left of sweep.budget. Host paths come
# from deploy/paths.sh (.env, gdelt-server defaults).
#
# The crontab fires it at 06:30 and 07:30 Europe/Rome. 22:30 Pacific is 07:30
# Rome most of the year and 06:30 Rome in the weeks when only one of the two
# zones is on summer time; daily.py refuses a start outside
# sweep.start_window_pacific (22:15-22:59), so exactly one line runs a day.
#
# Same lock as run_daily.sh: flock -n exits 1 without starting Python if the
# daily run or a backfill holds it. `timeout 95m` is a backstop for a hang
# only: the governor's stop rule ends the sweep 15 minutes before the reset
# through the normal budget path, which writes the run_log row, and 95 minutes
# from the earliest start (22:15) is 23:50 Pacific, 08:50 Rome, still ahead of
# the 09:18 daily run.
#
# stdout (one JSON line: the report, or the outside-window skip) goes to
# logs/sweep.jsonl, kept apart from the daily run's logs/run.jsonl.
set -euo pipefail

. "$(dirname "${BASH_SOURCE[0]}")/paths.sh"
cd "$ROOT"

if [ ! -f ./.env ]; then
  echo "$(date -u +%FT%TZ) FATAL: $ROOT/.env missing; refusing to run" >&2
  exit 78          # EX_CONFIG
fi

if [ -z "${YOUTUBE_API_KEY:-}" ]; then
  echo "$(date -u +%FT%TZ) FATAL: YOUTUBE_API_KEY unset in .env" >&2
  exit 78
fi

mkdir -p logs "$(dirname "$YTMON_LOCK")"
exec flock -n "$YTMON_LOCK" \
  timeout 95m .venv/bin/python daily.py run --sweep --config config/config_daily.yaml \
  >> logs/sweep.jsonl 2>> logs/pipeline.log
