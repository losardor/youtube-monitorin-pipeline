"""
NAS retention (deploy/nas_prune.py): 4 daily, Sundays for 8 weeks, the 1st
of every month forever.

The regression: until 2026-12-03 a 1st aged 4 to 59 days survived only if it
was a Sunday, so ytmon_2026-12-01.db.gz (a Tuesday) would have been deleted on
2026-12-05 and the monthly tier never filled.
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
from datetime import date, timedelta
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / 'deploy' / 'nas_prune.py'

spec = importlib.util.spec_from_file_location('ytmon_nas_prune', str(SCRIPT))
nas_prune = importlib.util.module_from_spec(spec)
spec.loader.exec_module(nas_prune)


def _name(d: date) -> str:
    return f"ytmon_{d.isoformat()}.db.gz"


def _simulate(first: date, last: date) -> set[date]:
    """One backup a day from first to last, pruned after each, as backup.sh does."""
    present: set[date] = set()
    d = first
    while d <= last:
        present.add(d)
        present = nas_prune.keep_set(present)
        d += timedelta(days=1)
    return present


# ---- the two cases asked for -------------------------------------------------

def test_first_of_month_on_a_tuesday_survives_age_four():
    """1 Dec 2026 is a Tuesday: kept on 5 Dec, when it turns 4 days old."""
    first = date(2026, 12, 1)
    assert first.weekday() == 1
    days = {first + timedelta(days=i) for i in range(5)}      # 1..5 Dec
    assert first in nas_prune.keep_set(days)


def test_first_of_month_on_a_tuesday_survives_for_good():
    first = date(2026, 12, 1)
    kept = _simulate(first, date(2027, 12, 31))
    assert first in kept
    for month in range(1, 13):
        assert date(2027, month, 1) in kept


def test_first_of_month_on_a_sunday_is_kept_beyond_the_weekly_tier():
    """1 Aug 2027 is a Sunday: past 59 days it is kept as the monthly copy."""
    first = date(2027, 8, 1)
    assert first.weekday() == 6
    kept = _simulate(date(2027, 7, 1), date(2027, 12, 31))
    assert first in kept
    # Other Sundays of August are older than 59 days by 31 Dec and are gone.
    assert date(2027, 8, 8) not in kept
    assert date(2027, 8, 15) not in kept


# ---- the rest of the policy is unchanged --------------------------------------

def test_steady_state_has_four_dailies_eight_sundays_and_the_firsts():
    start, end = date(2026, 12, 1), date(2027, 6, 30)
    kept = _simulate(start, end)
    dailies = {end - timedelta(days=i) for i in range(4)}
    sundays = {d for d in kept
               if 3 < (end - d).days <= 59 and d.weekday() == 6}
    firsts = {date(y, m, 1) for y, m in
              [(2026, 12), (2027, 1), (2027, 2), (2027, 3), (2027, 4),
               (2027, 5), (2027, 6)]}
    assert dailies <= kept
    assert len(sundays) == 8
    assert firsts <= kept
    assert kept == dailies | sundays | firsts


def test_ordinary_weekday_is_dropped_at_age_four():
    days = {date(2026, 12, 2) + timedelta(days=i) for i in range(5)}  # 2..6 Dec
    assert date(2026, 12, 2) not in nas_prune.keep_set(days)


def test_empty_directory():
    assert nas_prune.keep_set(set()) == set()


# ---- the command backup.sh calls ------------------------------------------------

def _populate(tmp_path: Path, days) -> None:
    for d in days:
        (tmp_path / _name(d)).write_bytes(b'x')
    (tmp_path / 'wikidata_raw_2026-12-06.tar.gz').write_bytes(b'raw')


def test_dry_run_removes_nothing_and_reports_the_monthly_copy(tmp_path):
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(6)]  # 1..6 Dec
    _populate(tmp_path, days)
    before = sorted(p.name for p in tmp_path.iterdir())
    out = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path), '--dry-run'],
                         capture_output=True, text=True, check=True).stdout
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert 'would keep NAS ytmon_2026-12-01.db.gz' in out
    assert 'would remove NAS ytmon_2026-12-02.db.gz' in out


def test_real_run_removes_only_what_the_policy_drops(tmp_path):
    days = [date(2026, 12, 1) + timedelta(days=i) for i in range(6)]  # 1..6 Dec
    _populate(tmp_path, days)
    out = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path)],
                         capture_output=True, text=True, check=True).stdout
    assert out.splitlines() == ['removing NAS ytmon_2026-12-02.db.gz']
    left = sorted(p.name for p in tmp_path.iterdir())
    assert left == ['wikidata_raw_2026-12-06.tar.gz',
                    'ytmon_2026-12-01.db.gz', 'ytmon_2026-12-03.db.gz',
                    'ytmon_2026-12-04.db.gz', 'ytmon_2026-12-05.db.gz',
                    'ytmon_2026-12-06.db.gz']


# ---- --today: the policy as of a later day (dry runs only) --------------------

def test_today_ages_copies_from_the_later_day():
    """The live NAS on 3 Dec holds 1..3 Dec; as of 5 Dec, 1 Dec is age 4."""
    days = {date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)}
    assert nas_prune.keep_set(days) == days
    as_of_5 = nas_prune.keep_set(days, today=date(2026, 12, 5))
    assert date(2026, 12, 1) in as_of_5                 # monthly, a Tuesday
    as_of_6 = nas_prune.keep_set(days, today=date(2026, 12, 6))
    assert date(2026, 12, 2) not in as_of_6             # ordinary day, age 4
    assert date(2026, 12, 1) in as_of_6


def test_today_earlier_than_the_newest_backup_changes_nothing():
    days = {date(2026, 12, 1) + timedelta(days=i) for i in range(6)}
    assert nas_prune.keep_set(days, today=date(2026, 12, 2)) == nas_prune.keep_set(days)


def test_dry_run_as_of_5_december_keeps_the_1_december_copy(tmp_path):
    _populate(tmp_path, [date(2026, 12, 1), date(2026, 12, 2), date(2026, 12, 3)])
    before = sorted(p.name for p in tmp_path.iterdir())
    out = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path), '--dry-run',
                          '--today', '2026-12-05'],
                         capture_output=True, text=True, check=True).stdout
    assert sorted(p.name for p in tmp_path.iterdir()) == before
    assert out.splitlines()[0] == 'as of 2026-12-05'
    assert 'would keep NAS ytmon_2026-12-01.db.gz' in out
    assert 'would remove' not in out


def test_today_is_refused_without_dry_run(tmp_path):
    _populate(tmp_path, [date(2026, 12, 1)])
    r = subprocess.run([sys.executable, str(SCRIPT), str(tmp_path),
                        '--today', '2026-12-05'], capture_output=True, text=True)
    assert r.returncode == 2
    assert (tmp_path / 'ytmon_2026-12-01.db.gz').exists()
