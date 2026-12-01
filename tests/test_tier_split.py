"""Tier split (brief 2026-12-01): tier 0 only here, seed export and init for
the tier 1-2 project, and a per-host config file (YTMON_CONFIG).

No test spends quota: the daily runs use the fake client from test_daily.
"""

from __future__ import annotations

import csv
import hashlib
import importlib.util
import json
import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from src import daily                                              # noqa: E402
from src.database import Database                                  # noqa: E402
from tests.test_daily import FakeYouTube, CFG                      # noqa: E402

SEED_FIELDS = ['channel_id', 'tier', 'tier_reason', 'wd_item', 'wd_class',
               'wd_label', 'wd_country', 'alt_of']
CANDIDATE_FIELDS = ['channel_id', 'label', 'stratum', 'country', 'language',
                    'sitelinks', 'wd_item', 'wd_class', 'news_specific',
                    'strata_seen']
MARKER = 'XMARKERX'

# Columns of `channels` that may leave for the other project. Everything else
# is API-derived, NewsGuard-derived or operational, and gets a marker below.
EXPORTED = {'channel_id', 'tier', 'tier_reason', 'alt_of'}


def _cid(tag: str) -> str:
    return ("UC" + tag).ljust(24, "x")[:24]


T0, T1A, T1B, T2, T3, T1_NOCAND = (_cid(t) for t in
                                   ('t0', 't1a', 't1b', 't2', 't3', 't1nocand'))


def _script(name):
    return [sys.executable, str(REPO / 'scripts' / name)]


def _run(name, *args):
    return subprocess.run(_script(name) + [str(a) for a in args],
                          capture_output=True, text=True, cwd=str(REPO))


def _write_candidates(path: Path, rows: list) -> Path:
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=CANDIDATE_FIELDS)
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in CANDIDATE_FIELDS})
    return path


def _candidates(tmp_path: Path) -> Path:
    return _write_candidates(tmp_path / 'candidates.csv', [
        dict(channel_id=T0, label='Outlet Zero', country='Italy',
             wd_item='Q10', wd_class='newspaper'),
        dict(channel_id=T1A, label='Outlet One', country='France',
             wd_item='Q11', wd_class='news website', language='fr',
             stratum='outlet', sitelinks='12'),
        # No Wikidata country: the export must not borrow channels.country.
        dict(channel_id=T1B, label='Q12', country='',
             wd_item='Q12', wd_class='television channel'),
        dict(channel_id=T2, label='Pundit Two', country='Germany',
             wd_item='Q13', wd_class='journalist|YouTuber'),
        dict(channel_id=T3, label='Rejected Three', country='Spain',
             wd_item='Q14', wd_class='YouTuber'),
    ])


def _marked_db(path: Path) -> Path:
    """Channels in tiers 0-3 with every non-exported column set to a marker."""
    db = Database(db_path=str(path))
    con = db.conn
    cols = [r[1] for r in con.execute("PRAGMA table_info(channels)")]
    rows = [
        (T0, 0, 'topic+title', None),
        (T1A, 1, 'topic+title', None),
        (T1B, 1, 'topic:stale', None),
        (T1_NOCAND, 1, 'topic+title', None),
        (T2, 2, 'topic:politics:alt', T0),     # alternate of a tier 0 channel
        (T3, 3, 'title_only:gate2_fp68', None),
    ]
    for cid, tier, reason, alt in rows:
        values = {c: f"{MARKER}_{c}" for c in cols}
        values.update(channel_id=cid, tier=tier, tier_reason=reason, alt_of=alt)
        con.execute(f"INSERT INTO channels ({', '.join(cols)}) VALUES "
                    f"({', '.join('?' * len(cols))})", [values[c] for c in cols])
    # API data in the other tables, which the export must not read either.
    vcols = [r[1] for r in con.execute("PRAGMA table_info(videos)")]
    v = {c: f"{MARKER}_v_{c}" for c in vcols}
    v.update(video_id='vid1', channel_id=T1A)
    con.execute(f"INSERT INTO videos ({', '.join(vcols)}) VALUES "
                f"({', '.join('?' * len(vcols))})", [v[c] for c in vcols])
    con.commit()
    db.close()
    return path


def _read(path: Path) -> list:
    with open(path, newline='') as f:
        return list(csv.DictReader(f))


def _export(db, out, candidates, tiers=('1', '2')):
    return _run('export_seed.py', '--db', db, '--tiers', *tiers,
                '--candidates', candidates, '--out', out)


def _sha(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


# ---------------------------------------------------------------------------
# export_seed.py
# ---------------------------------------------------------------------------

def test_export_holds_exactly_the_requested_tiers(tmp_path):
    db = _marked_db(tmp_path / 'a.db')
    out = tmp_path / 'seed.csv'
    r = _export(db, out, _candidates(tmp_path))
    assert r.returncode == 0, r.stderr
    rows = _read(out)
    assert sorted(r['channel_id'] for r in rows) == sorted([T1A, T1B, T1_NOCAND, T2])
    assert {r['tier'] for r in rows} == {'1', '2'}
    with open(out) as f:
        assert next(csv.reader(f)) == SEED_FIELDS


def test_export_values_come_from_channels_and_the_candidates_file(tmp_path):
    db = _marked_db(tmp_path / 'a.db')
    out = tmp_path / 'seed.csv'
    assert _export(db, out, _candidates(tmp_path)).returncode == 0
    by = {r['channel_id']: r for r in _read(out)}
    assert by[T1A] == dict(channel_id=T1A, tier='1', tier_reason='topic+title',
                           wd_item='Q11', wd_class='news website',
                           wd_label='Outlet One', wd_country='France', alt_of='')
    # alt_of pointing at a tier 0 channel is kept as text.
    assert by[T2]['alt_of'] == T0
    # No candidate row: every wd_* field empty, never a fallback.
    assert {k: by[T1_NOCAND][k] for k in SEED_FIELDS if k.startswith('wd_')} == \
        dict(wd_item='', wd_class='', wd_label='', wd_country='')


def test_export_carries_no_api_or_newsguard_value(tmp_path):
    """Every non-exported column holds a marker; none may reach the file."""
    db = _marked_db(tmp_path / 'a.db')
    out = tmp_path / 'seed.csv'
    assert _export(db, out, _candidates(tmp_path)).returncode == 0
    text = out.read_text()
    assert MARKER not in text
    for name in ('source_domain', 'source_rating', 'source_orientation',
                 'channel_title', 'topic_categories', 'uploads_playlist',
                 'subscriber_count', 'country', 'custom_url'):
        assert name not in text.splitlines()[0].split(',')


def test_wikidata_country_only_never_channels_country(tmp_path):
    db = _marked_db(tmp_path / 'a.db')
    con = sqlite3.connect(str(db))
    con.execute("UPDATE channels SET country = 'IT' WHERE channel_id = ?", (T1B,))
    con.commit()
    con.close()
    out = tmp_path / 'seed.csv'
    assert _export(db, out, _candidates(tmp_path)).returncode == 0
    row = {r['channel_id']: r for r in _read(out)}[T1B]
    assert row['wd_country'] == ''


def test_a_label_that_is_only_the_qid_exports_empty(tmp_path):
    """The SPARQL label service falls back to the QID when there is no label."""
    db = _marked_db(tmp_path / 'a.db')
    out = tmp_path / 'seed.csv'
    assert _export(db, out, _candidates(tmp_path)).returncode == 0
    row = {r['channel_id']: r for r in _read(out)}[T1B]
    assert row['wd_item'] == 'Q12' and row['wd_label'] == ''


def test_export_does_not_write_to_the_database(tmp_path):
    db = _marked_db(tmp_path / 'a.db')
    before = _sha(db)
    db.chmod(0o444)
    try:
        r = _export(db, tmp_path / 'seed.csv', _candidates(tmp_path))
    finally:
        db.chmod(0o644)
    assert r.returncode == 0, r.stderr
    assert _sha(db) == before
    # A read-only reader of a WAL database may leave an empty -wal and -shm
    # behind (it cannot remove them); it must not leave a frame in the -wal.
    wal = Path(str(db) + '-wal')
    assert not wal.exists() or wal.stat().st_size == 0


# ---------------------------------------------------------------------------
# init_from_seed.py
# ---------------------------------------------------------------------------

def _write_seed(path: Path, rows: list) -> Path:
    with open(path, 'w', newline='') as f:
        w = csv.DictWriter(f, fieldnames=SEED_FIELDS, lineterminator='\n')
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in SEED_FIELDS})
    return path


S1, S2, S3 = _cid('s1'), _cid('s2'), _cid('s3')
THREE = [
    dict(channel_id=S1, tier='1', tier_reason='topic+title', wd_item='Q1',
         wd_class='newspaper', wd_label='Paper', wd_country='Italy'),
    dict(channel_id=S2, tier='1', tier_reason='topic:stale', wd_item='Q2',
         wd_class='news website'),
    dict(channel_id=S3, tier='2', tier_reason='topic:politics:alt', wd_item='Q3',
         wd_class='journalist', alt_of=_cid('tier0canonical')),
]


def _channels(db) -> list:
    con = sqlite3.connect(str(db))
    rows = con.execute("SELECT * FROM channels ORDER BY channel_id").fetchall()
    con.close()
    return rows


def test_init_creates_one_row_per_seed_row(tmp_path):
    seed = _write_seed(tmp_path / 'seed.csv', THREE)
    db = tmp_path / 'new.db'
    r = _run('init_from_seed.py', '--seed', seed, '--db', db)
    assert r.returncode == 0, r.stderr
    con = sqlite3.connect(str(db))
    got = {row[0]: row[1:] for row in con.execute(
        "SELECT channel_id, tier, tier_reason, wd_item, wd_class, alt_of, status, "
        "channel_title, country FROM channels")}
    assert got == {
        S1: (1, 'topic+title', 'Q1', 'newspaper', None, None, None, None),
        S2: (1, 'topic:stale', 'Q2', 'news website', None, None, None, None),
        S3: (2, 'topic:politics:alt', 'Q3', 'journalist', _cid('tier0canonical'),
             None, None, None),
    }
    # The full schema is there, migrations included.
    tables = {r[0] for r in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    assert {'channels', 'videos', 'comments', 'quota_ledger', 'run_log',
            'channel_snapshots', 'video_snapshots'} <= tables


def test_first_resolve_run_picks_up_every_seeded_channel(tmp_path):
    seed = _write_seed(tmp_path / 'seed.csv', THREE)
    db = tmp_path / 'new.db'
    assert _run('init_from_seed.py', '--seed', seed, '--db', db).returncode == 0

    from src.quota import QuotaGovernor
    d = Database(db_path=str(db))
    gov = QuotaGovernor(d.conn, 500)
    yt = FakeYouTube(gov)
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [1, 2]
    result = daily.resolve_channels(d.conn, yt, cfg, 'first-run')

    assert yt.calls == [('channels', 3)]
    assert result['queued'] == 3 and result['resolved'] == 3
    status = {r[0]: r[1] for r in d.conn.execute("SELECT channel_id, status FROM channels")}
    assert status == {S1: 'active', S2: 'active', S3: 'active'}
    d.close()


def test_init_twice_with_the_same_seed_changes_nothing(tmp_path):
    seed = _write_seed(tmp_path / 'seed.csv', THREE)
    db = tmp_path / 'new.db'
    assert _run('init_from_seed.py', '--seed', seed, '--db', db).returncode == 0
    first = _channels(db)
    r = _run('init_from_seed.py', '--seed', seed, '--db', db)
    assert r.returncode == 0, r.stderr
    assert _channels(db) == first and len(first) == 3


def test_export_init_export_round_trip_is_identical(tmp_path):
    src = _marked_db(tmp_path / 'src.db')
    cand = _candidates(tmp_path)
    first, second = tmp_path / 'first.csv', tmp_path / 'second.csv'
    assert _export(src, first, cand).returncode == 0
    new = tmp_path / 'emergent.db'
    r = _run('init_from_seed.py', '--seed', first, '--db', new)
    assert r.returncode == 0, r.stderr
    assert _export(new, second, cand).returncode == 0
    assert first.read_bytes() == second.read_bytes()


def test_empty_seed_gives_an_empty_database_with_the_schema(tmp_path):
    seed = _write_seed(tmp_path / 'seed.csv', [])
    db = tmp_path / 'new.db'
    r = _run('init_from_seed.py', '--seed', seed, '--db', db)
    assert r.returncode == 0, r.stderr
    con = sqlite3.connect(str(db))
    assert con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM sqlite_master WHERE name = 'run_log'"
                       ).fetchone()[0] == 1


@pytest.mark.parametrize('bad', [
    THREE + [dict(THREE[0])],                          # duplicate channel_id
    THREE[:2] + [dict(THREE[2], tier='3')],            # tier 3 is never collected
    THREE[:2] + [dict(THREE[2], tier='-1')],
    THREE[:2] + [dict(THREE[2], tier='x')],
    THREE[:2] + [dict(THREE[2], tier='')],
], ids=['duplicate', 'tier3', 'negative', 'not-a-number', 'empty-tier'])
def test_bad_seed_writes_nothing(tmp_path, bad):
    seed = _write_seed(tmp_path / 'seed.csv', bad)
    db = tmp_path / 'new.db'
    r = _run('init_from_seed.py', '--seed', seed, '--db', db)
    assert r.returncode != 0
    assert not db.exists()

    # Against an existing database: unchanged.
    good = _write_seed(tmp_path / 'good.csv', THREE)
    assert _run('init_from_seed.py', '--seed', good, '--db', db).returncode == 0
    before = _sha(db)
    r = _run('init_from_seed.py', '--seed', seed, '--db', db)
    assert r.returncode != 0
    assert _sha(db) == before


def test_alt_of_outside_the_seed_is_kept_as_text(tmp_path):
    seed = _write_seed(tmp_path / 'seed.csv', [THREE[2]])
    db = tmp_path / 'new.db'
    r = _run('init_from_seed.py', '--seed', seed, '--db', db)
    assert r.returncode == 0, r.stderr
    con = sqlite3.connect(str(db))
    assert con.execute("SELECT alt_of FROM channels").fetchone()[0] == _cid('tier0canonical')


def test_init_refuses_a_database_holding_channels_not_in_the_seed(tmp_path):
    db = tmp_path / 'new.db'
    assert _run('init_from_seed.py', '--seed', _write_seed(tmp_path / 'a.csv', THREE),
                '--db', db).returncode == 0
    before = _sha(db)
    r = _run('init_from_seed.py', '--seed', _write_seed(tmp_path / 'b.csv', THREE[:2]),
             '--db', db)
    assert r.returncode != 0
    assert S3 in (r.stderr + r.stdout)
    assert _sha(db) == before


def test_init_refuses_a_seed_that_contradicts_an_existing_row(tmp_path):
    db = tmp_path / 'new.db'
    assert _run('init_from_seed.py', '--seed', _write_seed(tmp_path / 'a.csv', THREE),
                '--db', db).returncode == 0
    before = _sha(db)
    changed = [dict(THREE[0], tier='2')] + THREE[1:]
    r = _run('init_from_seed.py', '--seed', _write_seed(tmp_path / 'b.csv', changed),
             '--db', db)
    assert r.returncode != 0
    assert _sha(db) == before


def test_init_keeps_what_the_pipeline_wrote_since(tmp_path):
    """Re-running after a resolve pass leaves the collected columns alone."""
    seed = _write_seed(tmp_path / 'seed.csv', THREE)
    db = tmp_path / 'new.db'
    assert _run('init_from_seed.py', '--seed', seed, '--db', db).returncode == 0
    con = sqlite3.connect(str(db))
    con.execute("UPDATE channels SET status = 'active', channel_title = 'from API'")
    con.commit()
    con.close()
    before = _channels(db)
    assert _run('init_from_seed.py', '--seed', seed, '--db', db).returncode == 0
    assert _channels(db) == before


# ---------------------------------------------------------------------------
# tier 0 only, and YTMON_CONFIG
# ---------------------------------------------------------------------------

def test_shipped_config_collects_tier_zero_only():
    cfg = yaml.safe_load((REPO / 'config' / 'config_daily.yaml').read_text())
    assert cfg['collect_tiers'] == [0]
    assert daily.collect_tiers(cfg) == [0]


class _OwnChannelFake(FakeYouTube):
    """Video ids carry their channel, so videos.list reports the right one."""

    def playlist_items(self, playlist_id, page_token=None):
        self._charge("playlistItems")
        self.calls.append(("playlistItems", playlist_id))
        cid = 'UC' + playlist_id[2:]
        return {"items": [{"contentDetails": {
            "videoId": f"{cid}~new", "videoPublishedAt": daily.utcnow() + 'Z'}}]}

    def videos_by_id(self, ids, part=None):
        out = super().videos_by_id(ids, part)
        for item in out['items']:
            item['snippet']['channelId'] = item['id'].split('~')[0]
            item['snippet']['publishedAt'] = daily.utcnow() + 'Z'
        return out


MIXED = {0: _cid('mix0'), 1: _cid('mix1'), 2: _cid('mix2'), 3: _cid('mix3')}


def _mixed_db(path: Path) -> Path:
    db = Database(db_path=str(path))
    con = db.conn
    for tier, cid in MIXED.items():
        con.execute("INSERT INTO channels (channel_id, channel_title, tier, status, "
                    "uploads_playlist) VALUES (?, 'x', ?, 'active', ?)",
                    (cid, tier, 'UU' + cid[2:]))
        con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                    "comments_state) VALUES (?, ?, ?, 'pending')",
                    (f"{cid}~seed", cid, daily._iso_days_ago(2)))
    con.commit()
    db.close()
    return path


def _cli_run(tmp_path, monkeypatch, config_path):
    """daily.py run with no --config: the path comes from YTMON_CONFIG."""
    import daily as cli
    monkeypatch.setenv('YOUTUBE_API_KEY', 'test-key-not-real')
    monkeypatch.setenv('YTMON_DB', str(tmp_path / 'mixed.db'))
    if config_path is None:
        monkeypatch.delenv('YTMON_CONFIG', raising=False)
    else:
        monkeypatch.setenv('YTMON_CONFIG', str(config_path))
    clients = []

    def fake(**kw):
        clients.append(_OwnChannelFake(kw['governor'], comment_pages=1))
        return clients[-1]
    monkeypatch.setattr(cli, 'YouTubeAPIClient', fake)
    assert cli.main(['run']) == 0
    return clients[0]


def _host_config(tmp_path, **override) -> Path:
    """The shipped config with this host's lock and log, plus overrides."""
    cfg = yaml.safe_load((REPO / 'config' / 'config_daily.yaml').read_text())
    cfg['lock']['path'] = str(tmp_path / '.lock')
    cfg['logging']['file'] = str(tmp_path / 'pipeline.log')
    cfg.update(override)
    path = tmp_path / f"local_{'_'.join(map(str, cfg['collect_tiers']))}.yaml"
    path.write_text(yaml.safe_dump(cfg))
    return path


def _touched(db: Path, yt) -> dict:
    """Channel ids each stage spent on, from the database and the fake's log."""
    con = sqlite3.connect(str(db))
    checked = {r[0] for r in con.execute(
        "SELECT channel_id FROM channels WHERE last_checked IS NOT NULL")}
    snapped = {r[0] for r in con.execute(
        "SELECT v.channel_id FROM video_snapshots s "
        "JOIN videos v ON v.video_id = s.video_id")}
    commented = {r[0] for r in con.execute(
        "SELECT DISTINCT v.channel_id FROM comments c "
        "JOIN videos v ON v.video_id = c.video_id")}
    con.close()
    discovered = {'UC' + c[1][2:] for c in yt.calls if c[0] == 'playlistItems'}
    return dict(channels=checked, discovery=discovered,
                videos=snapped, comments=commented)


def test_shipped_config_run_touches_tier_zero_only(tmp_path, monkeypatch):
    _mixed_db(tmp_path / 'mixed.db')
    yt = _cli_run(tmp_path, monkeypatch, _host_config(tmp_path))
    touched = _touched(tmp_path / 'mixed.db', yt)
    for stage, ids in touched.items():
        assert ids == {MIXED[0]}, stage


def test_ytmon_config_selects_the_tier_one_and_two_project(tmp_path, monkeypatch):
    _mixed_db(tmp_path / 'mixed.db')
    yt = _cli_run(tmp_path, monkeypatch,
                  _host_config(tmp_path, collect_tiers=[1, 2]))
    touched = _touched(tmp_path / 'mixed.db', yt)
    for stage, ids in touched.items():
        assert ids == {MIXED[1], MIXED[2]}, stage


def test_shipped_config_queues_no_tier_one_or_two_video(tmp_path):
    _mixed_db(tmp_path / 'mixed.db')
    cfg = yaml.safe_load((REPO / 'config' / 'config_daily.yaml').read_text())
    con = sqlite3.connect(str(tmp_path / 'mixed.db'))
    con.row_factory = sqlite3.Row
    queued = {r['channel_id'] for r in daily._comment_queue(con, cfg)}
    assert queued == {MIXED[0]}
    # expire_stale_pending leaves tier 1 and 2 rows alone: a record, not work.
    con.execute("UPDATE videos SET published_at = ?", (daily._iso_days_ago(400),))
    con.commit()
    daily.expire_stale_pending(con, cfg)
    states = {r[0]: r[1] for r in con.execute(
        "SELECT channel_id, comments_state FROM videos")}
    assert states[MIXED[0]] == 'expired'
    assert states[MIXED[1]] == states[MIXED[2]] == 'pending'


def test_config_path_resolution(monkeypatch):
    import daily as cli
    monkeypatch.delenv('YTMON_CONFIG', raising=False)
    assert cli.config_path(None) == 'config/config_daily.yaml'
    monkeypatch.setenv('YTMON_CONFIG', 'config/local.yaml')
    assert cli.config_path(None) == 'config/local.yaml'
    assert cli.config_path('other.yaml') == 'other.yaml'     # --config wins
    monkeypatch.setenv('YTMON_CONFIG', '')
    assert cli.config_path(None) == 'config/config_daily.yaml'


def test_status_reads_ytmon_config(tmp_path, monkeypatch, capsys):
    import daily as cli
    db = tmp_path / 's.db'
    Database(db_path=str(db)).close()
    cfg = yaml.safe_load((REPO / 'config' / 'config_daily.yaml').read_text())
    cfg['quota']['daily_budget'] = 4321
    path = tmp_path / 'local.yaml'
    path.write_text(yaml.safe_dump(cfg))
    monkeypatch.setenv('YTMON_CONFIG', str(path))
    monkeypatch.setenv('YTMON_DB', str(db))
    monkeypatch.delenv('YOUTUBE_API_KEY', raising=False)
    assert cli.main(['status']) == 0
    assert 'of 4,321' in capsys.readouterr().out


def _load_hc(monkeypatch, value):
    if value is None:
        monkeypatch.delenv('YTMON_CONFIG', raising=False)
    else:
        monkeypatch.setenv('YTMON_CONFIG', value)
    spec = importlib.util.spec_from_file_location(
        'ytmon_hc_split', str(REPO / 'deploy' / 'healthcheck.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_healthcheck_reads_ytmon_config(tmp_path, monkeypatch):
    cfg = tmp_path / 'local.yaml'
    cfg.write_text("sweep:\n  expected: false\n")
    assert _load_hc(monkeypatch, str(cfg)).sweep_expected() is False
    cfg.write_text("sweep:\n  expected: true\n")
    assert _load_hc(monkeypatch, str(cfg)).sweep_expected() is True


def test_healthcheck_reads_a_relative_ytmon_config_from_the_checkout(monkeypatch):
    hc = _load_hc(monkeypatch, 'config/config_daily.yaml')
    assert Path(hc.CONFIG) == REPO / 'config' / 'config_daily.yaml'
    hc = _load_hc(monkeypatch, None)
    assert Path(hc.CONFIG) == REPO / 'config' / 'config_daily.yaml'


def test_local_config_is_ignored_and_documented():
    # Read the file rather than ask git: the NUC test copy has no .git.
    ignored = [l.strip() for l in (REPO / '.gitignore').read_text().splitlines()]
    assert 'config/local.yaml' in ignored
    template = (REPO / '.env.template').read_text()
    assert 'YTMON_CONFIG=' in template
