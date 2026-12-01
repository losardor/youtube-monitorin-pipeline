#!/usr/bin/env python3
"""
Create a monitoring database from a channel seed (scripts/export_seed.py).

    python scripts/init_from_seed.py --seed <csv> --db <path>

Builds the schema through src.database.Database (tables, indexes and
migrations), then inserts one `channels` row per seed row with tier,
tier_reason, wd_item, wd_class and alt_of. status is left NULL, so the first
resolve_channels pass queues every row and fills in the rest from the API.
wd_label and wd_country have no column; they stay in the seed file.

Refuses, writing nothing:
  - a seed with a duplicate channel_id, or a tier outside 0-2;
  - a database whose `channels` table holds a row absent from the seed;
  - a seed row that contradicts an existing row on any seed field.

Re-running with the same seed changes nothing, including the columns the
pipeline has filled since. Spends no quota.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from src.database import Database  # noqa: E402

REQUIRED = ('channel_id', 'tier', 'tier_reason', 'wd_item', 'wd_class', 'alt_of')
STORED = ('tier', 'tier_reason', 'wd_item', 'wd_class', 'alt_of')
VALID_TIERS = (0, 1, 2)


class SeedError(Exception):
    pass


def read_seed(path: str) -> list:
    """Parsed and validated seed rows; raises SeedError on any bad row."""
    with open(path, newline='') as f:
        reader = csv.DictReader(f)
        missing = [c for c in REQUIRED if c not in (reader.fieldnames or [])]
        if missing:
            raise SeedError(f"seed lacks column(s): {', '.join(missing)}")
        raw = list(reader)

    rows, seen, problems = [], set(), []
    for n, r in enumerate(raw, start=2):          # line 1 is the header
        cid = (r['channel_id'] or '').strip()
        if not cid:
            problems.append(f"line {n}: empty channel_id")
            continue
        if cid in seen:
            problems.append(f"line {n}: duplicate channel_id {cid}")
            continue
        seen.add(cid)
        try:
            tier = int((r['tier'] or '').strip())
        except ValueError:
            problems.append(f"line {n}: tier {r['tier']!r} is not a number ({cid})")
            continue
        if tier not in VALID_TIERS:
            problems.append(f"line {n}: tier {tier} outside 0-2 ({cid})")
            continue
        rows.append({
            'channel_id': cid,
            'tier': tier,
            **{k: ((r.get(k) or '').strip() or None)
               for k in ('tier_reason', 'wd_item', 'wd_class', 'alt_of')},
        })
    if problems:
        raise SeedError("; ".join(problems[:20])
                        + (f" (and {len(problems) - 20} more)" if len(problems) > 20 else ""))
    return rows


def check_against(con, rows: list) -> list:
    """Rows to insert; raises SeedError if the database disagrees with the seed."""
    seed = {r['channel_id']: r for r in rows}
    existing = {r[0]: r[1:] for r in con.execute(
        f"SELECT channel_id, {', '.join(STORED)} FROM channels")}

    extra = sorted(set(existing) - set(seed))
    if extra:
        raise SeedError(f"database holds {len(extra)} channel(s) absent from the "
                        f"seed, e.g. {', '.join(extra[:5])}")
    conflicts = [cid for cid, values in existing.items()
                 if tuple(values) != tuple(seed[cid][k] for k in STORED)]
    if conflicts:
        raise SeedError(f"{len(conflicts)} existing row(s) differ from the seed on "
                        f"{', '.join(STORED)}, e.g. {', '.join(sorted(conflicts)[:5])}")
    return [r for cid, r in seed.items() if cid not in existing]


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('--seed', required=True)
    parser.add_argument('--db', required=True)
    args = parser.parse_args(argv)

    try:
        rows = read_seed(args.seed)
    except (SeedError, OSError) as e:
        print(f"refusing: {e}", file=sys.stderr)
        return 2

    db_path = Path(args.db)
    if db_path.exists():
        # Check before Database() runs migrations, so a refusal writes nothing.
        con = sqlite3.connect(f"file:{db_path.resolve()}?mode=ro", uri=True)
        try:
            check_against(con, rows)
        except SeedError as e:
            print(f"refusing: {e}", file=sys.stderr)
            return 2
        except sqlite3.OperationalError:
            pass                    # no channels table yet: Database() makes it
        finally:
            con.close()

    db = Database(db_path=str(db_path))
    con = db.conn
    try:
        todo = check_against(con, rows)
        with con:
            con.executemany(
                "INSERT INTO channels (channel_id, tier, tier_reason, wd_item, "
                "wd_class, alt_of) VALUES (?, ?, ?, ?, ?, ?)",
                [(r['channel_id'], r['tier'], r['tier_reason'], r['wd_item'],
                  r['wd_class'], r['alt_of']) for r in todo])
    except SeedError as e:
        print(f"refusing: {e}", file=sys.stderr)
        return 2
    finally:
        db.close()

    print(f"{db_path}: {len(todo)} channel(s) inserted, "
          f"{len(rows) - len(todo)} already present, {len(rows)} in the seed")
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
