#!/usr/bin/env python3
"""
Daily monitoring run.

    python daily.py run [--stages ...] [--budget N] [--config ...]
    python daily.py run --sweep [--ignore-window] [--budget N] [--config ...]
    python daily.py status [--config ...]

`run` emits one JSON line per run on stdout (the report dict), intended for
logs/run.jsonl (logs/sweep.jsonl for --sweep). `status` prints today's quota spend per endpoint, channels by
tier and status, and the age of the last completed run.

Not to be confused with monitor_collection.py, which is the terminal progress
viewer for collect.py backfills.
"""

import argparse
import json
import logging
import os
import sys
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(REPO_ROOT))

from src import daily as stages                       # noqa: E402
from src.database import Database, ReplicaRefused     # noqa: E402
from src.lock import advisory_lock, LockUnavailable   # noqa: E402
from src.timeutil import utcnow_dt                    # noqa: E402
from src.quota import (                               # noqa: E402
    QuotaGovernor, PACIFIC, pacific_day, DAILY_FORBIDDEN_ENDPOINTS,
)
from src.youtube_client import YouTubeAPIClient       # noqa: E402

DEFAULT_CONFIG = 'config/config_daily.yaml'


def config_path(arg: str | None) -> str:
    """
    --config if given, else YTMON_CONFIG, else config/config_daily.yaml.

    YTMON_CONFIG (set in .env, exported by deploy/paths.sh) lets a host run the
    same code with its own untracked config/local.yaml, so updates arrive by
    git pull without conflicts. Added for the tier split of 2026-12-01.
    """
    return arg or os.environ.get('YTMON_CONFIG') or DEFAULT_CONFIG

logger = logging.getLogger('daily')


def load_config(path: str, require_key: bool = True) -> dict:
    """
    Read the config and attach the API key from the environment.

    require_key is False for commands that only read the database. `status`
    makes no API call, and demanding a key to print a table meant the
    documented routine check failed unless .env had been sourced first --
    which the operations doc did not say, because the requirement was
    incidental rather than intended.
    """
    with open(path) as f:
        cfg = yaml.safe_load(f)

    # The key comes from the environment, never from the config file: the
    # config is committed, the key is not.
    key = os.environ.get('YOUTUBE_API_KEY') or (cfg.get('api') or {}).get('youtube_api_key')
    if not key and require_key:
        raise SystemExit(
            "No API key. Set YOUTUBE_API_KEY in the environment "
            "(deploy/run_daily.sh sources .env)."
        )
    cfg.setdefault('api', {})['youtube_api_key'] = key

    # The database location is a property of the host, the rest of the config
    # is not: YTMON_DB (set in .env, exported by deploy/paths.sh) overrides
    # database.sqlite_path so one committed config serves every host.
    db_override = os.environ.get('YTMON_DB')
    if db_override:
        cfg.setdefault('database', {})['sqlite_path'] = db_override
    return cfg


def setup_logging(cfg: dict) -> None:
    log_path = cfg.get('logging', {}).get('file', 'logs/pipeline.log')
    Path(log_path).parent.mkdir(parents=True, exist_ok=True)

    # Under cron, run_daily.sh redirects stderr into this same file, so adding
    # a StreamHandler as well wrote every line twice. Attach it only when
    # stderr is a terminal -- interactively it is the useful half, and under
    # cron stderr still carries anything Python itself did not log, such as an
    # uncaught traceback.
    handlers = [logging.FileHandler(log_path)]
    try:
        if sys.stderr.isatty():
            handlers.append(logging.StreamHandler(sys.stderr))
    except (AttributeError, ValueError):
        pass

    logging.basicConfig(
        level=getattr(logging, cfg.get('logging', {}).get('level', 'INFO')),
        format='%(asctime)s [%(levelname)s] %(name)s: %(message)s',
        handlers=handlers,
    )


def _now_pacific():
    """Pacific wall clock for the sweep window and stop rule; patched in tests."""
    from datetime import datetime
    return datetime.now(PACIFIC)


def open_db(cfg: dict, allow_replica: bool = False) -> Database:
    return Database(db_path=cfg['database']['sqlite_path'],
                    allow_replica=allow_replica)


def cmd_run(args) -> int:
    cfg = load_config(config_path(args.config))
    setup_logging(cfg)

    sweep = None
    if args.sweep:
        sweep = cfg.get('sweep')
        if not sweep:
            raise SystemExit("--sweep needs a sweep: block in the config.")
        now = _now_pacific()
        if not args.ignore_window and not stages.in_sweep_window(sweep, now):
            # Outside the window: one line, no lock, no database, no call. Two
            # cron lines (06:30 and 07:30 Rome) fire every day so that one of
            # them lands near 22:30 Pacific; the other ends here.
            start, end = sweep['start_window_pacific']
            record = {'sweep': 'skipped', 'reason': 'outside_window',
                      'pacific_time': now.astimezone(PACIFIC).strftime('%Y-%m-%d %H:%M'),
                      'window': f"{start}-{end}"}
            logger.info(f"sweep skipped: {json.dumps(record)}")
            print(json.dumps(record))
            return 0

    if args.budget is not None:
        budget = args.budget
    elif sweep is not None:
        budget = sweep['budget']
    else:
        budget = cfg['quota']['daily_budget']
    if args.max_tier is not None:
        cfg.setdefault('limits', {})['max_tier'] = args.max_tier
    lock_path = cfg.get('lock', {}).get('path', 'data/.ytmon.lock')

    try:
        # Non-blocking: a run that collides with a backfill exits rather than
        # queueing behind it for hours. The cron healthcheck reports it.
        with advisory_lock(lock_path, blocking=False):
            db = open_db(cfg, allow_replica=args.i_know_this_is_a_replica)
            stop_kw = {}
            if sweep is not None:
                stop_kw = dict(
                    stop_before_reset_minutes=sweep['stop_before_reset_minutes'],
                    clock=_now_pacific)
            governor = QuotaGovernor(
                db.conn, budget,
                forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS,
                charge_error_responses=cfg['quota'].get(
                    'charge_error_responses', False),
                **stop_kw)
            client = YouTubeAPIClient(
                api_key=cfg['api']['youtube_api_key'],
                max_retries=cfg.get('api', {}).get('max_retries', 3),
                retry_delay=cfg.get('api', {}).get('retry_delay', 2),
                governor=governor,
                allow_search=False,   # daily path never pays 100 units
            )

            if sweep is not None:
                report = stages.run_sweep(db.conn, client, cfg)
            else:
                report = stages.run(db.conn, client, cfg, stages=tuple(args.stages))
            db.close()

        print(json.dumps(report))
        return 0

    except LockUnavailable as e:
        logger.error(f"could not acquire lock: {e}")
        print(json.dumps({'error': 'lock_unavailable', 'detail': str(e)}))
        return 1


def cmd_status(args) -> int:
    # Database only: no client is constructed, so no key is needed.
    cfg = load_config(config_path(args.config), require_key=False)
    db = open_db(cfg, allow_replica=args.i_know_this_is_a_replica)
    con = db.conn
    budget = cfg['quota']['daily_budget']
    governor = QuotaGovernor(con, budget)

    day = pacific_day()
    print(f"Quota (Pacific day {day})")
    print("-" * 56)
    spend = governor.spend_by_endpoint(day)
    if spend:
        for endpoint, s in spend.items():
            print(f"  {endpoint:<20} {s['calls']:>8,} calls  {s['units']:>10,} units")
    else:
        print("  no calls recorded today")
    print(f"  {'TOTAL':<20} {'':>8}        {governor.spent_today():>10,} units "
          f"of {budget:,} ({governor.remaining():,} left)")

    print("\nLedger, last 7 Pacific days")
    print("-" * 72)
    print(f"  {'day':<12} {'units':>8} {'calls':>8} {'error_calls':>12} "
          f"{'units+errors':>13}")
    ledger = con.execute("""
        SELECT day, SUM(units), SUM(calls), SUM(COALESCE(error_calls, 0))
          FROM quota_ledger GROUP BY day ORDER BY day DESC LIMIT 7
    """).fetchall()
    for day, units, calls, errors in ledger:
        note = ''
        if day == '2026-09-16':
            note = '  <- 723 units of this belong to the old Cloud project'
        print(f"  {day:<12} {units:>8,} {calls:>8,} {errors:>12,} "
              f"{units + errors:>13,}{note}")
    if not cfg['quota'].get('charge_error_responses', False):
        print("  charge_error_responses is false: compare 'units+errors' with "
              "the Cloud console.")
    else:
        print("  charge_error_responses is TRUE: error responses are already "
              "in 'units'; compare that column.")

    print("\nChannels by tier and status")
    print("-" * 56)
    rows = con.execute("""
        SELECT COALESCE(tier, 0) AS tier, COALESCE(status, 'unknown') AS status,
               COUNT(*) AS n
          FROM channels GROUP BY tier, status ORDER BY tier, status
    """).fetchall()
    if rows:
        for tier, status, n in rows:
            print(f"  tier {tier}  {status:<14} {n:>8,}")
    else:
        print("  no channels")

    print("\nSnapshots")
    print("-" * 56)
    for table in ('channel_snapshots', 'video_snapshots'):
        n = con.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
        days = con.execute(
            f"SELECT COUNT(DISTINCT substr(observed_at, 1, 10)) FROM {table}"
        ).fetchone()[0]
        print(f"  {table:<20} {n:>10,} rows over {days} day(s)")

    _print_storage(con)

    print("\nLast run")
    print("-" * 56)
    last = con.execute("""
        SELECT run_id, MAX(finished_at) AS finished
          FROM run_log WHERE finished_at IS NOT NULL
         GROUP BY run_id ORDER BY finished DESC LIMIT 1
    """).fetchone()
    if last and last[1]:
        from datetime import datetime
        age = utcnow_dt() - datetime.fromisoformat(last[1])
        hours = age.total_seconds() / 3600
        print(f"  run {last[0]} finished {last[1]} ({hours:.1f}h ago)")
        for r in con.execute("""
            SELECT stage, calls, units_spent, items, note
              FROM run_log WHERE run_id = ? ORDER BY started_at
        """, (last[0],)):
            print(f"    {r[0]:<18} {r[1]:>6,} calls {r[2]:>8,} units "
                  f"{r[3]:>9,} items   {r[4] or ''}")
    else:
        print("  no completed run recorded")

    db.close()
    return 0


def _print_storage(con) -> None:
    """
    Last 7 days of storage_ledger with day-over-day deltas and a projection.

    The NAS is a shared resource, so its growth is measured rather than
    assumed: a linear projection from the observed daily delta is crude but it
    answers the only question the share's owner will ask.
    """
    try:
        rows = con.execute("""
            SELECT day, location, bytes FROM storage_ledger
             WHERE day >= date('now', '-7 day')
             ORDER BY location, day
        """).fetchall()
    except Exception:
        return
    if not rows:
        return

    print("\nStorage (last 7 days)")
    print("-" * 66)
    by_location = {}
    for day, location, byte_count in rows:
        by_location.setdefault(location, []).append((day, byte_count or 0))

    for location, series in by_location.items():
        print(f"  {location}")
        previous = None
        for day, byte_count in series:
            delta = '' if previous is None else f"{(byte_count - previous) / 1e6:+9.1f} MB"
            print(f"    {day}  {byte_count / 1e9:>8.3f} GB  {delta}")
            previous = byte_count
        if len(series) >= 2:
            span_days = len(series) - 1
            per_day = (series[-1][1] - series[0][1]) / span_days
            current = series[-1][1]
            projection = "  ".join(
                f"{n}d {(current + per_day * n) / 1e9:.2f} GB"
                for n in (30, 90, 365))
            print(f"    growth {per_day / 1e6:+.1f} MB/day  ->  {projection}")
        else:
            print("    (one observation; no growth estimate yet)")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description='Daily YouTube monitoring run')
    sub = parser.add_subparsers(dest='command', required=True)

    p_run = sub.add_parser('run', help='Execute the daily stages')
    p_run.add_argument('--config', default=None,
                       help='Config file (default: $YTMON_CONFIG, else %s)' % DEFAULT_CONFIG)
    p_run.add_argument('--stages', nargs='+', default=list(stages.DEFAULT_STAGES),
                       choices=list(stages.STAGES),
                       help='Stages to run, in order')
    p_run.add_argument('--budget', type=int, default=None,
                       help='Override quota.daily_budget for this run')
    p_run.add_argument('--max-tier', type=int, default=None,
                       help='Only serve channels at or below this tier '
                            '(tier 3 is never collected regardless)')
    p_run.add_argument('--i-know-this-is-a-replica', action='store_true',
                       help='Operate on a *.replica.db file. Production is on the cluster.')
    p_run.add_argument('--sweep', action='store_true',
                       help='End-of-day sweep: comments only, up to sweep.max_tier, '
                            'oldest first, budget sweep.budget, stops before the '
                            'Pacific reset. Ignores --stages.')
    p_run.add_argument('--ignore-window', action='store_true',
                       help='With --sweep: run outside sweep.start_window_pacific '
                            '(manual use)')
    p_run.set_defaults(func=cmd_run)

    p_status = sub.add_parser('status', help='Print quota, tiers, and last run')
    p_status.add_argument('--config', default=None,
                          help='Config file (default: $YTMON_CONFIG, else %s)' % DEFAULT_CONFIG)
    p_status.add_argument('--i-know-this-is-a-replica', action='store_true',
                       help='Operate on a *.replica.db file. Production is on the cluster.')
    p_status.set_defaults(func=cmd_status)

    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ReplicaRefused as e:
        # A policy refusal, not a crash: print it as such so an operator does
        # not read a stack trace as a broken install.
        print(f"Refusing to open the database:\n{e}", file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
