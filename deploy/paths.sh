#!/usr/bin/env bash
# Host paths for the ytmon wrappers. Sourced by run_daily.sh, backup.sh and
# healthcheck.sh; never executed.
#
# Every path is read from the environment, which this file fills from
# $ROOT/.env when that file exists. The defaults are the gdelt-server layout of
# the 2026-09-16 deployment, so a host whose .env names no YTMON_* variable
# behaves exactly as before. A second host (makerfaire-nuc) sets them in its
# own .env; see .env.template.
#
# ROOT is the checkout this file lives in unless YTMON_ROOT says otherwise:
# .env is found next to the code, so the code location cannot itself come
# from .env. Under the gdelt-server crontab this resolves to
# /data/home/infosphere/youtube_monitoring, the former hard-coded value.

_ytmon_here=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)

if [ -f "$_ytmon_here/.env" ]; then
  set -a; . "$_ytmon_here/.env"; set +a
fi

ROOT=${YTMON_ROOT:-$_ytmon_here}
unset _ytmon_here

export YTMON_ROOT=$ROOT
# Config file for daily.py and healthcheck.py, relative to $ROOT. A host that
# runs its own collection (the tier 1-2 project, 2026-12-01) points this at an
# untracked config/local.yaml so `git pull` never conflicts with it.
export YTMON_CONFIG=${YTMON_CONFIG:-config/config_daily.yaml}
export YTMON_DB=${YTMON_DB:-/data/ytmon/youtube_monitoring.db}
# flock(1) target of run_daily.sh. It must be a different file from lock.path
# in config_daily.yaml: daily.py takes its own fcntl lock on that one, and a
# process cannot take a second flock on a file its wrapper already holds.
export YTMON_LOCK=${YTMON_LOCK:-/data/ytmon/.ytmon.lock}
export YTMON_BACKUP_DIR=${YTMON_BACKUP_DIR:-/data/ytmon/backups}
export YTMON_NAS_DIR=${YTMON_NAS_DIR:-/data/nas_penpen/infosphere/ytmon/backups}
# Directory whose size is recorded as 'data_ytmon' in storage_ledger.
export YTMON_DATA_DIR=${YTMON_DATA_DIR:-$(dirname "$YTMON_DB")}
# Archived API responses, tarred on Sundays.
export YTMON_RAW_DIR=${YTMON_RAW_DIR:-$ROOT/data/raw}
export YTMON_BACKUP_LOG=${YTMON_BACKUP_LOG:-$ROOT/logs/backup.log}
# Free space required on the NAS before a copy, in GB. 0 disables the guard.
export YTMON_NAS_MIN_FREE_GB=${YTMON_NAS_MIN_FREE_GB:-0}
