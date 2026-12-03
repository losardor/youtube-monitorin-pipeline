#!/usr/bin/env python3
"""
NAS retention for the ytmon database backups, called by deploy/backup.sh.

    python3 deploy/nas_prune.py NAS_DIR [--dry-run [--today YYYY-MM-DD]]

Only files named ytmon_YYYY-MM-DD.db.gz are considered; anything else in the
directory (the weekly raw tarballs, which are kept forever) is left alone.
Ages are counted from the newest backup present, not from the clock, so a
backup that failed for a few days does not age the older copies out.

Policy:
  - the four most recent days (age 0 to 3);
  - Sundays, for 8 weeks (age up to 59);
  - the 1st of every month, indefinitely, whatever its weekday.

Until 2026-12-03 the monthly tier only applied beyond 59 days, and a 1st aged
4 to 59 days was kept only if it was a Sunday. A 1st on any other weekday was
therefore deleted at age 4 and never reached the monthly tier
(docs/reports/healthcheck_nas_2026-12-03.md).

Standard library only: backup.sh runs it with the system python3, not the venv.
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from datetime import date
from typing import Iterable

BACKUP_NAME = re.compile(r'^ytmon_(\d{4}-\d{2}-\d{2})\.db\.gz$')
DAILY_DAYS = 3          # ages 0..3: four daily copies
WEEKLY_DAYS = 3 + 56    # Sundays up to this age: eight weekly copies
SUNDAY = 6


def keep_set(days: Iterable[date], today: date | None = None) -> set[date]:
    """
    The backup days to keep, given every backup day present.

    Ages count from the newest backup. `today` (for dry runs) evaluates the
    policy as of a later day, as if that day's backup existed: ages count from
    max(newest backup, today).
    """
    days = set(days)
    if not days:
        return set()
    newest = max(days | ({today} if today else set()))
    keep = set()
    for d in days:
        age = (newest - d).days
        if age <= DAILY_DAYS:
            keep.add(d)                       # daily
        elif d.day == 1:
            keep.add(d)                       # monthly, indefinitely
        elif age <= WEEKLY_DAYS and d.weekday() == SUNDAY:
            keep.add(d)                       # weekly, for 8 weeks
    return keep


def backups_in(directory: str) -> dict[date, str]:
    found = {}
    for name in os.listdir(directory):
        m = BACKUP_NAME.match(name)
        if m:
            found[date.fromisoformat(m.group(1))] = name
    return found


def prune(directory: str, dry_run: bool = False,
          today: date | None = None) -> list[str]:
    """Remove (or, with dry_run, only list) the backups the policy drops."""
    files = backups_in(directory)
    keep = keep_set(files, today)
    removed = []
    for d in sorted(set(files) - keep):
        if not dry_run:
            os.remove(os.path.join(directory, files[d]))
        removed.append(files[d])
    return removed


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument('directory')
    parser.add_argument('--dry-run', action='store_true',
                        help='List what would be removed and kept; remove nothing.')
    parser.add_argument('--today', type=date.fromisoformat, default=None,
                        metavar='YYYY-MM-DD',
                        help='Evaluate the policy as of this day (only with --dry-run).')
    args = parser.parse_args(argv)
    if args.today and not args.dry_run:
        parser.error('--today is for dry runs only')

    files = backups_in(args.directory)
    if args.today:
        print(f"as of {args.today.isoformat()}")
    removed = prune(args.directory, dry_run=args.dry_run, today=args.today)
    verb = 'would remove' if args.dry_run else 'removing'
    for name in removed:
        print(f"{verb} NAS {name}")
    if args.dry_run:
        for d in sorted(keep_set(files, args.today)):
            print(f"would keep NAS {files[d]}")
    return 0


if __name__ == '__main__':
    sys.exit(main())
