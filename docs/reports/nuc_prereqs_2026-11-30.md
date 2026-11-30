# NUC cutover prerequisites: 30 Nov 2026

Executes `docs/briefs/CC_brief_nuc_prereqs_2026-11-30.md`. Claude Code on the Mac, 30 Nov 2026, 14:50–15:45 Rome.
gdelt-server was accessed read-only through Ruggiero's control socket. On makerfaire-nuc, everything ran in user space.
No API call was made, nothing was pushed, and no secret value appears below.

| Block | Prerequisite | Result |
|---|---|---|
| A | Good scheduled run on the fix | **Met**: three cron runs on dcebf9e (28, 29, 30 Nov), all four stages each day, no errors |
| B | Paths commit | **Met**: b94b78f on `feat/configurable-paths`; NUC 195 passed / 1 skipped |
| C | NAS credentials file | **Met (file prepared)**: the password and the fstab change are left for Ruggiero |
| D | NUC code and second dry run | **Met**: 4936b9e, 180/1; 30 Nov backup verified; dry run at 0 calls, 0 units |

## A. Scheduled runs on the fix (gdelt-server, read-only)

**Verdict: good scheduled run on dcebf9e: yes.**

| Cron run (08:18Z) | Pacific day | run_id | Units | Ledger day total |
|---|---|---|---|---|
| 28 Nov | 2026-11-28 | dea0bff30dd3 | 6,574 | 6,574 |
| 29 Nov | 2026-11-29 | 86ac6dcee290 | 6,507 | 6,507 |
| 30 Nov | 2026-11-30 | f0bc63c95d2e | 6,574 | 6,574 |

All three runs wrote four stage rows, and run.jsonl records `quota_before 0` and `units_spent` equal to the ledger total.

### A1. Version and crontab
`deploy/VERSION`:
```
dcebf9e975c3d6229451f009cd1ae3ecb334f7e7
2026-11-27 15:34:26 +0100
refresh_videos: keep the stored channel when a video moves off-frame
```
`crontab -l | grep youtube_monitoring`:
```
18 9 * * *   /data/home/infosphere/youtube_monitoring/deploy/run_daily.sh
46 12 * * *  /data/home/infosphere/youtube_monitoring/deploy/healthcheck.sh
34 3 * * *   /data/home/infosphere/youtube_monitoring/deploy/backup.sh >> /data/home/infosphere/youtube_monitoring/logs/backup.log 2>&1
```

### A2. run_log (started_at in UTC; notes truncated)
| run_id | stage | started | finished | units | items | note |
|---|---|---|---|---|---|---|
| e6ef666f3da7 | resolve_channels | 11-27 08:18:01 | 08:18:11 | 86 | 4264 | 4281 queued, 17 unresolved |
| e6ef666f3da7 | discover_uploads | 08:18:11 | 08:37:27 | 1692 | 22543 | 1507/1509 due channels scanned |
| e6ef666f3da7 | refresh_videos | 08:37:27 | 08:39:51 | 1083 | 54007 | 577342 queued, 143 unavailable |
| e6ef666f3da7 | harvest_comments | 08:39:51 | 08:48:08 | 3683 | 28902 | 3312/329084 videos, 85367 expired |
| d39c050cf092 | resolve_channels | 11-27 14:43:00 | 14:43:01 | 1 | 2 | 19 queued, 17 unresolved (manual run after deploy) |
| d39c050cf092 | discover_uploads | 14:43:01 | 14:43:02 | 2 | 0 | 0/2 due channels scanned |
| d39c050cf092 | refresh_videos | 14:43:02 | 14:44:09 | 367 | 18299 | 520531 queued, 51 unavailable, **1 moved off-frame** |
| d39c050cf092 | harvest_comments | 14:44:09 | 14:48:05 | 1251 | 18662 | 939/322653 videos, 3600 expired |
| dea0bff30dd3 | resolve_channels | 11-28 08:18:01 | 08:18:11 | 86 | 4264 | 4281 queued, 17 unresolved |
| dea0bff30dd3 | discover_uploads | 08:18:11 | 08:34:15 | 1782 | 9406 | 1716/1947 due channels scanned |
| dea0bff30dd3 | refresh_videos | 08:34:15 | 08:37:07 | 1069 | 53341 | 501018 queued, 109 unavailable |
| dea0bff30dd3 | harvest_comments | 08:37:07 | 08:45:10 | 3637 | 51637 | 2867/322245 videos, 9366 expired |
| 86ac6dcee290 | resolve_channels | 11-29 08:18:02 | 08:18:13 | 86 | 4264 | 4281 queued, 17 unresolved |
| 86ac6dcee290 | discover_uploads | 08:18:13 | 08:36:45 | 1583 | 15496 | 1463/1465 due channels scanned |
| 86ac6dcee290 | refresh_videos | 08:36:45 | 08:39:16 | 1099 | 54837 | 575049 queued, 113 unavailable |
| 86ac6dcee290 | harvest_comments | 08:39:16 | 08:48:28 | 3739 | 45087 | 3003/323030 videos, 12919 expired |
| f0bc63c95d2e | resolve_channels | 11-30 08:18:02 | 08:18:10 | 86 | 4264 | 4281 queued, 17 unresolved |
| f0bc63c95d2e | discover_uploads | 08:18:10 | 08:33:57 | 1782 | 7519 | 1736/1742 due channels scanned |
| f0bc63c95d2e | refresh_videos | 08:33:57 | 08:36:36 | 1069 | 53291 | 513775 queued, 159 unavailable, **1 moved off-frame** |
| f0bc63c95d2e | harvest_comments | 08:36:36 | 08:45:26 | 3637 | 69696 | 2489/312524 videos, 13721 expired |

In every run, calls equal units. The 27 Nov 08:18Z cron run (e6ef666f3da7) ran on the code that was live before the 14:34Z deploy. The manual run d39c050cf092 was the first run on the fix.

### A3. quota_ledger (per Pacific day)
| day | units | calls | error_calls |
|---|---|---|---|
| 2026-11-26 | 2,256 | 2,256 | 2 |
| 2026-11-27 | 8,165 | 8,165 | 108 |
| 2026-11-28 | 6,574 | 6,574 | 157 |
| 2026-11-29 | 6,507 | 6,507 | 53 |
| 2026-11-30 | 6,574 | 6,574 | 149 |

The 27 Nov total is 6,544 (cron) plus 1,621 (manual) = 8,165. Every day from 28 Nov on has `error_calls` only on `commentThreads`, except 2 on `playlistItems` each day.

### A4. video_channel_moves
1 row: `wjdUbeqWWto`, old `UCK7tptUDHh-RYDsdxO1-5QQ`, new `UCMliswJ7oukCeW35GSayhRA`, first_seen 2026-11-27T14:43:03, last_seen 2026-11-30T08:33:59.
This is the video behind the 21–26 Nov crash. It came back on 30 Nov and the stage carried on past it.

### A5. Logs
`logs/run.jsonl` has one line per cron run on 28, 29 and 30 Nov:
- dea0bff30dd3: 08:18:01Z to 08:45:10Z, 6,574 units
- 86ac6dcee290: 08:18:02Z to 08:48:28Z, 6,507 units
- f0bc63c95d2e: 08:18:02Z to 08:45:26Z, 6,574 units

Each line has all four stage blocks, `moved_off_frame` 0, 0 and 1, and `skipped` 0.

`logs/pipeline.log` timestamps are in Rome time. From line 8043 (27 Nov 15:43 Rome, the manual run) to the end at line 8489, there are **0 `Traceback` and 0 `ERROR` lines**. The last Traceback is at line 7949, before the deploy.
That stretch has 395 WARNING lines:
- 392 `403 commentsDisabled`
- 2 for the `wjdUbeqWWto` channel move
- 1 `commentThreads 400 processingFailure` for LB6vMDzneD4

### A6. Healthcheck
`deploy/healthcheck.sh --dry-run` printed `2026-11-30T14:34:25.836515 healthcheck OK` and exited **0**. `healthcheck.sh` passes its arguments to `healthcheck.py`; `--dry-run` skips `notify()`, and an OK result sends nothing.

Mail sent: every notify call is appended to `~/dagster_home_prod/alerts.log`. Its last ytmon entry is 2026-11-26T11:46:01Z. There is **no ytmon alert on 27, 28, 29 or 30 Nov**, so the 12:46 healthchecks passed.

### A7. Backups
`logs/backup.log`:
```
2026-11-28T02:34:54Z [backup] integrity_check: ok
2026-11-29T02:34:56Z [backup] integrity_check: ok
2026-11-30T02:34:57Z [backup] integrity_check: ok
```
The 30 Nov backup was copied to the NAS at 02:36:36Z, and the storage_ledger line reads `live_db=3586191360 data_ytmon=26316158989 nas_ytmon=11128037147`.

NAS backup: `/data/nas_penpen/infosphere/ytmon/backups/ytmon_2026-11-30.db.gz`
- size 1,179,514,322 bytes
- sha256 `61804bc8e423c9a03bfcb1e9fcb653a745dc3ea25eb18fc3defa55f39c3bbbd7`

### A8. Locks
```
-rw-r--r-- 1 infosphere infosphere 8 nov 30 09:18 /data/home/infosphere/youtube_monitoring/data/.ytmon.lock
-rw-rw-r-- 1 infosphere infosphere 0 nov 27 15:42 /data/ytmon/.ytmon.lock
```
`data` in the code directory is a real directory (`drwxr-xr-x … set 16 12:48 data`), not a symlink.
- `deploy/run_daily.sh:25` flocks `/data/ytmon/.ytmon.lock`.
- `config/config_daily.yaml:21` has `lock.path: data/.ytmon.lock`, which resolves to the file under the code directory. That file was written at the 09:18 run.

**Confirmed: the wrapper lock and the config lock are two different files.** The server's config comment (line 19, "Must match the flock target in deploy/run_daily.sh") is the stale comment the paths commit corrects.

## B. The paths commit

- Patch: `~/Downloads/0001-configurable-paths.patch` (upstream From c7f0a30, "Host paths from .env (YTMON_*), gdelt-server layout as the default").
- Worktree `../ytmon-paths` on new branch `feat/configurable-paths`, from `production` = 4936b9e. `git am` applied cleanly.
- **Commit: `b94b78f`**. Not merged, not pushed.
- Mac: `pytest -q --no-cov` gives **189 passed, 7 skipped**:
  - 6 in `tests/test_paths.py`: 2 because `flock(1)` is not installed, 4 because the deploy scripts use GNU stat/du
  - 1 `tests/test_daily.py:793` because the production database is not present
- NUC: rsync to `~/ytmon/dryrun/paths-test/` (excluding `.git`, `data/`, `.env`, caches). `/usr/bin/flock` and `/usr/bin/sqlite3` are present. `~/ytmon/code/.venv312/bin/python -m pytest -q --no-cov` gives **195 passed, 1 skipped**, as expected. The skip is `test_daily.py:793`; all 15 tests in `test_paths.py` passed. No failures.

## C. NAS credentials file (NUC)

Current fstab entry (the password option's value is not shown):
`//192.168.0.225/homes /mnt/nas cifs`, with options `username=ruggiero`, `password=<redacted>`, `iocharset=utf8`, `file_mode=0777`, `dir_mode=0777`, `noperm`. The entry has no dump or pass fields.

File created; its content is `username=ruggiero` and an empty `password=` line:
```
700 makerfaire /home/makerfaire/.config/nas
600 makerfaire /home/makerfaire/.config/nas/homes-225.cred
```

**For Ruggiero:**
1. Type the password after `password=` in `~/.config/nas/homes-225.cred`.
2. With sudo, replace the fstab line with:
   ```
   //192.168.0.225/homes /mnt/nas cifs credentials=/home/makerfaire/.config/nas/homes-225.cred,iocharset=utf8,file_mode=0777,dir_mode=0777,noperm
   ```
3. Run `sudo umount /mnt/nas && sudo mount /mnt/nas` and check with `df -h /mnt/nas`.

`df -h /mnt/nas`: `//192.168.0.225/homes  64T  60T  3,9T  94% /mnt/nas`. The 3.9 TB free is well above the 500 GB guard.

`/mnt/nas/ruggiero/` is world-writable (`drwxrwxrwx root root`). I created `/mnt/nas/ruggiero/ytmon/backups/` with `mkdir -p`. A zero-byte test file was written and then removed without sudo, and the directory is now empty.

## D. NUC code and second dry run

1. `~/ytmon/code`: `git fetch`, then `git pull --ff-only`: "Already up to date". `git rev-parse HEAD` = `4936b9e9eaf548ed0b37055bbda0f71e4d0a05ae` = origin/production. The working tree is clean.
2. `.venv312/bin/python -m pytest -q --no-cov` gives **180 passed, 1 skipped**, as expected.
3. The backup was streamed gdelt-server → Mac → NUC (ssh pipe, nothing stored on the Mac) to `~/ytmon/dryrun/ytmon_2026-11-30.db.gz`:
   - size 1,179,514,322 bytes; sha256 `61804bc8…3bbbd7` on both ends (**match**)
   - unpacked to `ytmon_2026-11-30.db`: 3,586,191,360 bytes, equal to `live_db` in the server's storage_ledger; sha256 `b16a119e2cff756c3c19ffc3bf93caf2d38e5b0b1a480ae3f5c0beb992808891`
   - the 27 Nov files are kept
4. `PRAGMA integrity_check` gives `ok`. `check_module.py` prints `video_channel_moves before open: present; after Database(): present (1 rows); integrity ok` and exits 0.
5. Dry run, `dryrun.py` from `~/ytmon/code` with `.venv312`: sockets blocked, placeholder key, budget 0.
   - `status` exits 0. Output is in `~/ytmon/dryrun/status_2026-11-30.txt`:
     - quota for Pacific day 2026-11-30 is 0 of 9,000
     - the ledger matches A3 up to 29 Nov
     - the last run in the copy is 86ac6dcee290, because the backup was taken at 02:34Z, before the 30 Nov run
     - snapshots: 310,176 channel and 3,762,790 video rows
   - `run` exits 0 with empty stderr. Output is in `run_report_2026-11-30.json`, run_id `f7cdee2fc8f9`:
     - **0 calls and 0 units** in every stage (`quota_before 0`, `quota_after 0`, `units_spent 0`)
     - queues: 4,281 channels to resolve, 1,740 channels due for discovery, 559,915 videos to refresh, 303,076 comment videos pending
     - coverage: tier 0 has 304,611 in window and 196,109 collected (aged-out collected share 0.2491); tiers 1 and 2 have 0 collected
   - Written to the copy:
     - run_log grew from 294 to 298 rows (4 stage rows for f7cdee2fc8f9, all with 0 calls and 0 units)
     - `expire_stale_pending` set `comments_state='expired'` on 15,492 videos (`src/daily.py:758`)
     - channels, videos, comments, quota_ledger, the snapshots, video_channel_moves and storage_ledger kept their row counts (6,036 / 1,120,667 / 3,836,000 / 363 / 3,762,790 / 310,176 / 1 / 222)
6. Free space on `/` after the copy and unpack: `/dev/sda2  1,8T  192G  1,6T  11% /`.

Nothing under `~/ytmon/dryrun/` was deleted. Added there: `paths-test/`, `counts.sh` (a row-count helper), `ytmon_2026-11-30.db(.gz)`, `status_2026-11-30.txt`, `run_report_2026-11-30.json` and `run_stderr_2026-11-30.log`.

## Left for Ruggiero
- The NAS password in `~/.config/nas/homes-225.cred`, and the fstab change and remount with sudo (C).
- Push `feat/configurable-paths` (b94b78f) and merge it to production.
- The go for the cutover.
