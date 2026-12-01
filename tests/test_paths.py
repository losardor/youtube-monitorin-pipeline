"""
Host paths are configuration (YTMON_* in .env), with the gdelt-server layout
as the default.

The shell tests build a throwaway host under tmp_path: a copy of deploy/, an
.env, and directories standing in for the data disk and the NAS. They need
GNU userland (flock, stat -c, du -sb) and the sqlite3 CLI, as the deployment
hosts have, and skip elsewhere.
"""

from __future__ import annotations

import gzip
import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

import daily as daily_cli                                           # noqa: E402

SERVER_DEFAULTS = {
    'YTMON_DB': '/data/ytmon/youtube_monitoring.db',
    'YTMON_LOCK': '/data/ytmon/.ytmon.lock',
    'YTMON_BACKUP_DIR': '/data/ytmon/backups',
    'YTMON_NAS_DIR': '/data/nas_penpen/infosphere/ytmon/backups',
    'YTMON_DATA_DIR': '/data/ytmon',
    'YTMON_NAS_MIN_FREE_GB': '0',
}
YTMON_VARS = ('YTMON_ROOT', 'YTMON_DB', 'YTMON_LOCK', 'YTMON_BACKUP_DIR',
              'YTMON_NAS_DIR', 'YTMON_DATA_DIR', 'YTMON_RAW_DIR',
              'YTMON_BACKUP_LOG', 'YTMON_NAS_MIN_FREE_GB', 'YTMON_DATA_MOUNT')

linux_only = pytest.mark.skipif(
    not sys.platform.startswith('linux'),
    reason='deploy scripts use GNU stat/du, as on the deployment hosts')
needs_sqlite3 = pytest.mark.skipif(
    shutil.which('sqlite3') is None, reason='sqlite3 CLI not installed')
needs_flock = pytest.mark.skipif(
    shutil.which('flock') is None, reason='flock(1) not installed')


def _clean_env(**extra) -> dict:
    """The caller's environment without any YTMON_* or API key."""
    env = {k: v for k, v in os.environ.items()
           if not k.startswith('YTMON_') and k != 'YOUTUBE_API_KEY'}
    env.update(extra)
    return env


def _host(tmp_path: Path, env_lines: list = None) -> Path:
    """A checkout-shaped directory with deploy/ and, optionally, an .env."""
    code = tmp_path / 'code'
    shutil.copytree(REPO / 'deploy', code / 'deploy',
                    ignore=shutil.ignore_patterns('__pycache__'))
    if env_lines is not None:
        (code / '.env').write_text("\n".join(env_lines) + "\n")
    return code


def _paths(code: Path, env: dict) -> dict:
    """Source paths.sh the way the wrappers do and return what it exports."""
    script = ('set -euo pipefail; . "$1/deploy/paths.sh"; echo "ROOT=$ROOT"; '
              + '; '.join(f'echo "{v}=${{{v}:-}}"' for v in YTMON_VARS))
    out = subprocess.run(['bash', '-c', script, 'bash', str(code)],
                         env=env, capture_output=True, text=True, check=True)
    return dict(line.split('=', 1) for line in out.stdout.splitlines())


# ---------------------------------------------------------------------------
# deploy/paths.sh
# ---------------------------------------------------------------------------

def test_paths_default_to_the_gdelt_server_layout(tmp_path):
    """No .env, no YTMON_* in the environment: the server is unaffected."""
    code = _host(tmp_path)
    got = _paths(code, _clean_env())
    for name, value in SERVER_DEFAULTS.items():
        assert got[name] == value, name
    # ROOT follows the checkout; under the server crontab that is the former
    # hard-coded /data/home/infosphere/youtube_monitoring.
    assert got['ROOT'] == str(code)
    assert got['YTMON_RAW_DIR'] == f"{code}/data/raw"
    assert got['YTMON_BACKUP_LOG'] == f"{code}/logs/backup.log"


def test_paths_are_read_from_env_file(tmp_path):
    code = _host(tmp_path, [
        'YTMON_DB=/home/makerfaire/ytmon/data/youtube_monitoring.db',
        'YTMON_LOCK=/home/makerfaire/ytmon/data/.ytmon.lock',
        'YTMON_BACKUP_DIR=/home/makerfaire/ytmon/backups',
        'YTMON_NAS_DIR=/mnt/nas/ruggiero/ytmon/backups',
        'YTMON_NAS_MIN_FREE_GB=500',
    ])
    got = _paths(code, _clean_env())
    assert got['YTMON_DB'] == '/home/makerfaire/ytmon/data/youtube_monitoring.db'
    assert got['YTMON_LOCK'] == '/home/makerfaire/ytmon/data/.ytmon.lock'
    assert got['YTMON_BACKUP_DIR'] == '/home/makerfaire/ytmon/backups'
    assert got['YTMON_NAS_DIR'] == '/mnt/nas/ruggiero/ytmon/backups'
    assert got['YTMON_NAS_MIN_FREE_GB'] == '500'
    # Derived from the database when not named.
    assert got['YTMON_DATA_DIR'] == '/home/makerfaire/ytmon/data'


def test_ytmon_root_overrides_the_checkout_location(tmp_path):
    code = _host(tmp_path, [f'YTMON_ROOT={tmp_path}/elsewhere'])
    got = _paths(code, _clean_env())
    assert got['ROOT'] == f"{tmp_path}/elsewhere"
    assert got['YTMON_BACKUP_LOG'] == f"{tmp_path}/elsewhere/logs/backup.log"


def test_no_hard_coded_host_path_outside_the_defaults():
    """/data/... may appear in the wrappers only as a default in paths.sh."""
    for name in ('run_daily.sh', 'backup.sh', 'healthcheck.sh'):
        code_lines = [
            line for line in (REPO / 'deploy' / name).read_text().splitlines()
            if not line.lstrip().startswith('#')]
        assert not [l for l in code_lines if '/data/' in l], name


# ---------------------------------------------------------------------------
# daily.py and healthcheck.py
# ---------------------------------------------------------------------------

def _config(tmp_path: Path) -> Path:
    cfg = tmp_path / 'config.yaml'
    cfg.write_text("database:\n  sqlite_path: /data/ytmon/youtube_monitoring.db\n")
    return cfg


def test_daily_config_keeps_its_database_without_ytmon_db(tmp_path, monkeypatch):
    monkeypatch.delenv('YTMON_DB', raising=False)
    cfg = daily_cli.load_config(str(_config(tmp_path)), require_key=False)
    assert cfg['database']['sqlite_path'] == '/data/ytmon/youtube_monitoring.db'


def test_ytmon_db_overrides_the_config_database(tmp_path, monkeypatch):
    monkeypatch.setenv('YTMON_DB', str(tmp_path / 'nuc.db'))
    cfg = daily_cli.load_config(str(_config(tmp_path)), require_key=False)
    assert cfg['database']['sqlite_path'] == str(tmp_path / 'nuc.db')


def test_committed_config_default_is_the_server_database():
    import yaml
    cfg = yaml.safe_load((REPO / 'config' / 'config_daily.yaml').read_text())
    assert cfg['database']['sqlite_path'] == SERVER_DEFAULTS['YTMON_DB']


def _hc():
    spec = importlib.util.spec_from_file_location(
        'ytmon_hc_paths', str(REPO / 'deploy' / 'healthcheck.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_healthcheck_defaults_to_the_server_paths(monkeypatch):
    for name in YTMON_VARS:
        monkeypatch.delenv(name, raising=False)
    hc = _hc()
    assert hc.DB == SERVER_DEFAULTS['YTMON_DB']
    assert hc.NAS_BACKUPS == SERVER_DEFAULTS['YTMON_NAS_DIR']
    assert hc.NAS == '/data/nas_penpen/infosphere/ytmon'
    assert hc.DATA_MOUNT == '/data'
    assert hc.BACKUP_LOG == str(REPO / 'logs' / 'backup.log')


def test_healthcheck_reads_the_same_variables_as_the_wrappers(monkeypatch):
    monkeypatch.setenv('YTMON_DB', '/home/makerfaire/ytmon/data/youtube_monitoring.db')
    monkeypatch.setenv('YTMON_NAS_DIR', '/mnt/nas/ruggiero/ytmon/backups')
    monkeypatch.setenv('YTMON_BACKUP_LOG', '/home/makerfaire/ytmon/code/logs/backup.log')
    monkeypatch.setenv('YTMON_DATA_MOUNT', '/home/makerfaire/ytmon/data')
    hc = _hc()
    assert hc.DB == '/home/makerfaire/ytmon/data/youtube_monitoring.db'
    assert hc.NAS_BACKUPS == '/mnt/nas/ruggiero/ytmon/backups'
    assert hc.NAS == '/mnt/nas/ruggiero/ytmon'
    assert hc.BACKUP_LOG == '/home/makerfaire/ytmon/code/logs/backup.log'
    assert hc.DATA_MOUNT == '/home/makerfaire/ytmon/data'


# ---------------------------------------------------------------------------
# run_daily.sh
# ---------------------------------------------------------------------------

@linux_only
@needs_flock
def test_run_daily_uses_the_configured_lock_and_exports_the_database(tmp_path):
    data = tmp_path / 'data'
    code = _host(tmp_path, [
        'YOUTUBE_API_KEY=test-key-not-real',
        f'YTMON_DB={data}/youtube_monitoring.db',
        f'YTMON_LOCK={data}/.ytmon.lock',
    ])
    # Stands in for the venv interpreter: records what the wrapper passed.
    stub = code / '.venv' / 'bin' / 'python'
    stub.parent.mkdir(parents=True)
    stub.write_text('#!/usr/bin/env bash\n'
                    'echo "args=$*"\n'
                    'echo "db=$YTMON_DB"\n'
                    'echo "cwd=$PWD"\n'
                    # The wrapper's lock is held while the run is going.
                    'flock -n "$YTMON_LOCK" true && echo "lock=free" || echo "lock=held"\n')
    stub.chmod(0o755)

    out = subprocess.run(['bash', str(code / 'deploy' / 'run_daily.sh')],
                         env=_clean_env(), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    record = (code / 'logs' / 'run.jsonl').read_text()
    assert 'args=daily.py run --config config/config_daily.yaml' in record
    assert f'db={data}/youtube_monitoring.db' in record
    assert f'cwd={code}' in record
    assert 'lock=held' in record
    assert (data / '.ytmon.lock').exists()


@linux_only
@needs_flock
def test_run_daily_still_refuses_without_env_file(tmp_path):
    code = _host(tmp_path)
    out = subprocess.run(['bash', str(code / 'deploy' / 'run_daily.sh')],
                         env=_clean_env(YTMON_LOCK=str(tmp_path / 'l.lock')),
                         capture_output=True, text=True)
    assert out.returncode == 78
    assert '.env missing' in out.stderr


# ---------------------------------------------------------------------------
# run_sweep.sh
# ---------------------------------------------------------------------------

def _python_stub(code: Path, marker: Path = None) -> None:
    """Stands in for the venv interpreter: records what the wrapper passed."""
    stub = code / '.venv' / 'bin' / 'python'
    stub.parent.mkdir(parents=True)
    stub.write_text('#!/usr/bin/env bash\n'
                    + (f'touch "{marker}"\n' if marker else '')
                    + 'echo "args=$*"\n'
                    'echo "db=$YTMON_DB"\n'
                    'flock -n "$YTMON_LOCK" true && echo "lock=free" || echo "lock=held"\n')
    stub.chmod(0o755)


def test_run_sweep_has_no_hard_coded_host_path():
    code_lines = [
        line for line in (REPO / 'deploy' / 'run_sweep.sh').read_text().splitlines()
        if not line.lstrip().startswith('#')]
    assert not [l for l in code_lines if '/data/' in l]


@linux_only
@needs_flock
def test_run_sweep_takes_the_daily_lock_and_logs_apart(tmp_path):
    data = tmp_path / 'data'
    code = _host(tmp_path, [
        'YOUTUBE_API_KEY=test-key-not-real',
        f'YTMON_DB={data}/youtube_monitoring.db',
        f'YTMON_LOCK={data}/.ytmon.lock',
    ])
    _python_stub(code)
    out = subprocess.run(['bash', str(code / 'deploy' / 'run_sweep.sh')],
                         env=_clean_env(), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    record = (code / 'logs' / 'sweep.jsonl').read_text()
    assert 'args=daily.py run --sweep --config config/config_daily.yaml' in record
    assert f'db={data}/youtube_monitoring.db' in record
    assert 'lock=held' in record
    assert not (code / 'logs' / 'run.jsonl').exists()


@linux_only
@needs_flock
def test_run_sweep_refuses_without_env_file(tmp_path):
    code = _host(tmp_path)
    out = subprocess.run(['bash', str(code / 'deploy' / 'run_sweep.sh')],
                         env=_clean_env(YTMON_LOCK=str(tmp_path / 'l.lock')),
                         capture_output=True, text=True)
    assert out.returncode == 78
    assert '.env missing' in out.stderr


@linux_only
@needs_flock
def test_run_sweep_refuses_without_api_key(tmp_path):
    code = _host(tmp_path, [f'YTMON_LOCK={tmp_path}/l.lock'])
    out = subprocess.run(['bash', str(code / 'deploy' / 'run_sweep.sh')],
                         env=_clean_env(), capture_output=True, text=True)
    assert out.returncode == 78
    assert 'YOUTUBE_API_KEY unset' in out.stderr


@linux_only
@needs_flock
def test_run_sweep_exits_1_on_a_held_lock_without_starting_python(tmp_path):
    import fcntl
    lock = tmp_path / 'data' / '.ytmon.lock'
    lock.parent.mkdir()
    code = _host(tmp_path, ['YOUTUBE_API_KEY=test-key-not-real',
                            f'YTMON_LOCK={lock}'])
    marker = tmp_path / 'python-started'
    _python_stub(code, marker)
    with open(lock, 'w') as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)   # the daily run
        out = subprocess.run(['bash', str(code / 'deploy' / 'run_sweep.sh')],
                             env=_clean_env(), capture_output=True, text=True)
    assert out.returncode == 1
    assert not marker.exists()


# ---------------------------------------------------------------------------
# YTMON_CONFIG: per-host config file (tier split, 2026-12-01)
# ---------------------------------------------------------------------------

def _exported(code: Path, name: str) -> str:
    script = f'set -euo pipefail; . "$1/deploy/paths.sh"; echo "${{{name}:-UNSET}}"'
    out = subprocess.run(['bash', '-c', script, 'bash', str(code)],
                         env=_clean_env(), capture_output=True, text=True, check=True)
    return out.stdout.strip()


def test_paths_export_the_default_config_without_ytmon_config(tmp_path):
    assert _exported(_host(tmp_path), 'YTMON_CONFIG') == 'config/config_daily.yaml'


def test_paths_read_ytmon_config_from_env_file(tmp_path):
    code = _host(tmp_path, ['YTMON_CONFIG=config/local.yaml'])
    assert _exported(code, 'YTMON_CONFIG') == 'config/local.yaml'


@linux_only
@needs_flock
@pytest.mark.parametrize('wrapper,args', [
    ('run_daily.sh', 'daily.py run --config config/local.yaml'),
    ('run_sweep.sh', 'daily.py run --sweep --config config/local.yaml'),
])
def test_wrappers_pass_ytmon_config_to_daily(tmp_path, wrapper, args):
    data = tmp_path / 'data'
    code = _host(tmp_path, [
        'YOUTUBE_API_KEY=test-key-not-real',
        f'YTMON_LOCK={data}/.ytmon.lock',
        'YTMON_CONFIG=config/local.yaml',
    ])
    _python_stub(code)
    out = subprocess.run(['bash', str(code / 'deploy' / wrapper)],
                         env=_clean_env(), capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    log = 'sweep.jsonl' if wrapper == 'run_sweep.sh' else 'run.jsonl'
    assert f'args={args}' in (code / 'logs' / log).read_text()


def test_wrappers_name_no_config_file_of_their_own():
    """The config path comes from YTMON_CONFIG, never a literal in a wrapper."""
    for name in ('run_daily.sh', 'run_sweep.sh'):
        code_lines = [
            line for line in (REPO / 'deploy' / name).read_text().splitlines()
            if not line.lstrip().startswith('#')]
        assert not [l for l in code_lines if 'config_daily.yaml' in l], name
        assert any('--config "$YTMON_CONFIG"' in l for l in code_lines), name


# ---------------------------------------------------------------------------
# backup.sh
# ---------------------------------------------------------------------------

def _backup_host(tmp_path: Path, extra_env: list = ()) -> tuple:
    data, nas = tmp_path / 'data', tmp_path / 'nas' / 'ytmon' / 'backups'
    data.mkdir()
    db = data / 'youtube_monitoring.db'
    con = sqlite3.connect(db)
    con.execute("CREATE TABLE t (x INTEGER)")
    con.execute("INSERT INTO t VALUES (42)")
    con.commit()
    con.close()
    code = _host(tmp_path, [
        'YOUTUBE_API_KEY=test-key-not-real',
        f'YTMON_DB={db}',
        f'YTMON_BACKUP_DIR={tmp_path}/backups',
        f'YTMON_NAS_DIR={nas}',
        *extra_env,
    ])
    return code, db, tmp_path / 'backups', nas


def _run_backup(code: Path):
    return subprocess.run(['bash', str(code / 'deploy' / 'backup.sh')],
                          env=_clean_env(), capture_output=True, text=True)


@linux_only
@needs_sqlite3
def test_backup_writes_to_the_configured_directories(tmp_path):
    code, db, local, nas = _backup_host(tmp_path)
    out = _run_backup(code)
    assert out.returncode == 0, out.stdout + out.stderr
    assert 'integrity_check: ok' in out.stdout

    local_files = sorted(p.name for p in local.glob('ytmon_*.db.gz'))
    assert len(local_files) == 1
    assert sorted(p.name for p in nas.glob('ytmon_*.db.gz')) == local_files

    # The copy is the database, not an empty file.
    restored = tmp_path / 'restored.db'
    restored.write_bytes(gzip.decompress((local / local_files[0]).read_bytes()))
    assert sqlite3.connect(restored).execute("SELECT x FROM t").fetchone() == (42,)

    # storage_ledger measures the configured locations.
    rows = dict(sqlite3.connect(db).execute(
        "SELECT location, bytes FROM storage_ledger").fetchall())
    assert set(rows) == {'live_db', 'data_ytmon', 'nas_ytmon'}
    assert rows['data_ytmon'] > 0 and rows['nas_ytmon'] > 0


@linux_only
@needs_sqlite3
def test_backup_keeps_fourteen_local_copies(tmp_path):
    code, db, local, nas = _backup_host(tmp_path)
    local.mkdir()
    for day in range(1, 21):
        old = local / f'ytmon_2026-01-{day:02d}.db.gz'
        old.write_bytes(b'x')
        os.utime(old, (1_700_000_000 + day * 86400,) * 2)
    assert _run_backup(code).returncode == 0
    assert len(list(local.glob('ytmon_*.db.gz'))) == 14


@linux_only
@needs_sqlite3
def test_nas_guard_skips_the_copy_and_exits_non_zero(tmp_path):
    """Below the free-space floor: local backup made, NAS untouched, alert."""
    # No filesystem has this much free space, so the guard always trips.
    code, db, local, nas = _backup_host(
        tmp_path, ['YTMON_NAS_MIN_FREE_GB=999999999'])
    nas.mkdir(parents=True)
    kept = nas / 'ytmon_2026-01-01.db.gz'      # would be pruned by a normal run
    kept.write_bytes(b'x')

    out = _run_backup(code)
    assert out.returncode == 3, out.stdout + out.stderr
    assert 'GB free < 999999999 GB' in out.stdout
    assert [l for l in out.stdout.splitlines() if 'nas_guard: ' in l]
    assert len(list(local.glob('ytmon_*.db.gz'))) == 1
    assert [p.name for p in nas.iterdir()] == [kept.name]
    # The ledger row is still written: growth stays a measured series.
    assert sqlite3.connect(db).execute(
        "SELECT COUNT(*) FROM storage_ledger").fetchone()[0] == 3


@linux_only
@needs_sqlite3
def test_nas_guard_is_off_by_default(tmp_path):
    code, db, local, nas = _backup_host(tmp_path)
    out = _run_backup(code)
    assert out.returncode == 0
    assert 'nas_guard: ' not in out.stdout
