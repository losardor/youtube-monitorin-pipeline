#!/usr/bin/env python3
"""
Export a channel seed for a separate collection: channel IDs, our tiering
decision, and Wikidata fields only.

    python scripts/export_seed.py --db <path> --tiers 1 2 \\
        --candidates seeds/wikidata/frame_candidates.csv --out <csv>

Written for the tier split of 2026-12-01: tiers 1 and 2 move to a separate
research project with its own API client, which starts from an empty database
(scripts/init_from_seed.py). Nothing collected through the YouTube API may go
with them, so the columns are fixed:

  channel_id, tier, tier_reason, alt_of   from `channels` (our decision record)
  wd_item, wd_class, wd_label, wd_country from the Wikidata candidates file
                                          only (P2397 harvest)

Never read: channel_title, description, custom_url, statistics, topic
categories, uploads_playlist, `channels.country` (snippet.country), the
NewsGuard columns, or any other table. A wd_* field the candidates file does
not have is left empty; there is no fallback. A label equal to the item's QID
is the label service's placeholder for "no label" and is exported empty.

The database is opened read-only. Spends no quota.
"""

from __future__ import annotations

import argparse
import csv
import sqlite3
import sys
from pathlib import Path

FIELDS = ['channel_id', 'tier', 'tier_reason', 'wd_item', 'wd_class',
          'wd_label', 'wd_country', 'alt_of']


def load_wikidata(path: str) -> dict:
    """channel_id -> {wd_item, wd_class, wd_label, wd_country}."""
    csv.field_size_limit(sys.maxsize)
    out = {}
    with open(path, newline='') as f:
        for row in csv.DictReader(f):
            cid = (row.get('channel_id') or '').strip()
            if not cid or cid in out:
                continue
            item = (row.get('wd_item') or '').strip()
            label = (row.get('label') or '').strip()
            if label == item:
                label = ''
            out[cid] = {
                'wd_item': item,
                'wd_class': (row.get('wd_class') or '').strip(),
                'wd_label': label,
                'wd_country': (row.get('country') or '').strip(),
            }
    return out


def seed_rows(db_path: str, tiers: list, wikidata: dict) -> list:
    uri = f"file:{Path(db_path).resolve()}?mode=ro"
    con = sqlite3.connect(uri, uri=True)
    try:
        placeholders = ','.join('?' * len(tiers))
        rows = con.execute(f"""
            SELECT channel_id, COALESCE(tier, 0), tier_reason, alt_of
              FROM channels
             WHERE COALESCE(tier, 0) IN ({placeholders})
             ORDER BY COALESCE(tier, 0), channel_id
        """, tiers).fetchall()
    finally:
        con.close()

    out = []
    for cid, tier, reason, alt in rows:
        wd = wikidata.get(cid, {})
        out.append({
            'channel_id': cid,
            'tier': int(tier),
            'tier_reason': reason or '',
            'wd_item': wd.get('wd_item', ''),
            'wd_class': wd.get('wd_class', ''),
            'wd_label': wd.get('wd_label', ''),
            'wd_country': wd.get('wd_country', ''),
            'alt_of': alt or '',
        })
    return out


def write_seed(rows: list, out: str) -> None:
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    with open(out, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=FIELDS, lineterminator='\n')
        w.writeheader()
        w.writerows(rows)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.strip().splitlines()[0])
    parser.add_argument('--db', required=True)
    parser.add_argument('--tiers', type=int, nargs='+', required=True)
    parser.add_argument('--candidates', required=True,
                        help='Wikidata candidates CSV (seeds/wikidata/frame_candidates.csv)')
    parser.add_argument('--out', required=True)
    args = parser.parse_args(argv)

    if not Path(args.db).exists():
        print(f"no database at {args.db}", file=sys.stderr)
        return 2
    rows = seed_rows(args.db, args.tiers, load_wikidata(args.candidates))
    write_seed(rows, args.out)

    counts = {}
    for r in rows:
        counts[r['tier']] = counts.get(r['tier'], 0) + 1
    print(f"wrote {len(rows)} rows to {args.out}: "
          + ", ".join(f"tier {t}: {n}" for t, n in sorted(counts.items())))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
