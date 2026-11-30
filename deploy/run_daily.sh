#!/usr/bin/env bash
# Daily ytmon run, invoked from the crontab at 09:18 Europe/Rome (quota resets
# at midnight US/Pacific, which is 09:00 Rome under both DST regimes).
# Host paths come from deploy/paths.sh (.env, gdelt-server defaults).
#
# flock -n makes a run that collides with a backfill exit immediately with
# status 1 rather than queue behind a multi-hour job; healthcheck.sh reports it.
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
  .venv/bin/python daily.py run --config config/config_daily.yaml \
  >> logs/run.jsonl 2>> logs/pipeline.log
