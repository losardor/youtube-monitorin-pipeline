# Healthcheck NAS-growth alert, 2026-12-03

Read-only investigation on makerfaire-nuc, 3 Dec 2026, 14:36 to about 15:00 Rome. Nothing on the NUC was changed: no edits, no cron change, no deletion, no API call. The database was read only through `sqlite3 "file:…?mode=ro"`. `daily.py status` was **not** run, because it opens the database read-write (see finding 5). The ledger queries below give the same figures.

**Verdict: false alarm.** The +1.24 GB is the third daily backup on a share that started empty on 1 Dec. The NAS prune is running but cannot remove anything until a copy is 4 days old. The rule has fired twice (2 Dec and 3 Dec) and will fire once more on 4 Dec, then stop. Sweeps and daily runs are healthy.

Host state seen: code `~/ytmon/code` at `05e09a3` (tier split, LOGBOOK 1 Dec), not `4d53ac6`. `/mnt/nas` (`//192.168.0.225/homes`) is 64 TB with 3.9 TB free (94% used). `/` is 1.8 TB with 1.5 TB free.

---

## 1. What accounts for the +1.24 GB

`/mnt/nas/ruggiero/ytmon/` holds only `backups/`, and `backups/` holds only three daily copies: no duplicate, no temp file, no pre-deploy copy, no raw tarball yet (the first is due Sunday 6 Dec).

| File on NAS | Bytes | mtime (Rome) |
|---|---:|---|
| `ytmon_2026-12-01.db.gz` | 1,196,302,332 | 2026-12-01 03:36:32 |
| `ytmon_2026-12-02.db.gz` | 1,206,686,686 | 2026-12-02 03:36:33 |
| `ytmon_2026-12-03.db.gz` | 1,238,039,659 | 2026-12-03 03:36:35 |
| **total** (`du -sh` 3.4 GiB) | **3,641,028,677** | |

The local `~/ytmon/backups/` has the same three files, byte for byte the same sizes (written 03:34, copied to the NAS at 03:36).

`storage_ledger` (written by `backup.sh` after each backup):

| day | live_db | nas_ytmon | NAS Δ |
|---|---:|---:|---:|
| 2026-11-30 (server, `.237` share) | 3,586,191,360 | 11,128,037,147 | |
| 2026-12-01 (NUC, `.225` share) | 3,634,978,816 | 1,196,302,332 | new share |
| 2026-12-02 | 3,664,171,008 | 2,402,989,018 | +1.21 GB (+101%) |
| 2026-12-03 | 3,743,551,488 | 3,641,028,677 | +1.24 GB (+52%) |

Live database now: 3,806,851,072 bytes (mtime 09:42 today, after the run). The 2.40 → 3.64 GB in the alert is exactly the sum of two copies, then three. The 3 Dec copy is +31 MB over the 2 Dec copy; the live database grew 79 MB that day, about twice the November average of 40 MB a day, because the sweep now collects about 70,000 more comments a day.

The same rule **already fired on 2 Dec**: the monitor bot's `alerts.json` has `job:ytmon/healthcheck` with `since 2026-12-02T13:00:01` and a Telegram message sent at 2 Dec 13:00. Today's 13:15 message is the reminder for the same open alert.

**Proposed fix:** none to the files; nothing on the NAS should be removed. Measure the NAS rate for Betta only once the retention reaches its steady state (finding 2), not from these first days.

## 2. Rotation

`deploy/backup.sh` does prune the NAS, on every run after the copy (lines 84–119): keep a copy if it is at most 3 days older than the newest copy, keep Sundays aged 4 to 59 days, and keep the 1st of each month beyond that. Raw tarballs are kept for good. The log shows the prune ran on 1, 2 and 3 Dec and had nothing to remove; on gdelt-server it removed one copy a day (for example "removing NAS ytmon_2026-11-25.db.gz" on 29 Nov).

Two defects in the policy:

- **The monthly tier never fills.** A 1st-of-month copy between 4 and 59 days old is kept only if it is a Sunday, so it is deleted at age 4 and is gone before it reaches the monthly band. `ytmon_2026-12-01.db.gz`, the first NUC backup, will be deleted on 5 Dec. In 2027 only 1 August (a Sunday) would survive.
- The comment and log line say "3 daily", but `age <= 3` keeps 4 (ages 0–3). This one is harmless.

Projection at the current backup size (1.24 GB) and growth (live database +40 to +80 MB a day, gzip ratio 0.33, so each copy grows by about 13 to 26 MB a day):

- **Steady state under the current code:** 4 daily copies + 8 Sunday copies = 12 copies ≈ 15 GB, reached by about 31 Jan 2027 (59 days). It then grows by 12 × (13 to 26 MB) ≈ 0.16 to 0.31 GB a day, or 60 to 115 GB a year. Weekly raw tarballs of `data/raw/` (67 MB uncompressed, unchanged since the cutover) add well under 1 GB a year.
- **If the monthly tier is fixed:** add one copy a month, about 15 to 25 GB in the first year.
- **Worst case, prune broken:** one copy a day, about 1.3 GB a day, or about 470 GB a year.
- **500 GB guard:** it trips when the share as a whole has under 500 GB free, i.e. after 3.4 TB more is used. At the steady-state rate, ytmon alone would need about 30 years. Even with no pruning it would take about 7 years. The date the guard is reached therefore depends on the other users of the 94%-full share, not on ytmon.

These figures go to Betta (see "Owed to others" on the card) once a week of sweeps has been measured.

**Proposed fix:** in the 4–59-day band, keep `d.weekday() == 6 or d.day == 1`, so 1st-of-month copies survive into the monthly tier; correct "3 daily" to "4 daily" in the comment and log line. Optional: skip the weekly raw tarball when `data/raw/` has not changed since the last one.

**Done the same day** on Ruggiero's instruction (branch `fix/nas-monthly-tier`): `deploy/nas_prune.py` keeps the 1st of every month indefinitely, whatever its weekday, and has a `--dry-run`; tests in `tests/test_nas_prune.py`. Gate and deploy: see the LOGBOOK entry of 3 Dec. The raw-tarball option was not taken up.

## 3. Healthcheck rule

`deploy/healthcheck.py`:

```python
NAS_GROWTH_LIMIT = 0.25
NAS_GROWTH_MIN_BYTES = 1_000_000_000
...
    rows = con.execute("""
        SELECT day, bytes FROM storage_ledger
         WHERE location = 'nas_ytmon' ORDER BY day DESC LIMIT 2
    """).fetchall()
    if len(rows) == 2 and rows[1][1]:
        today_b, prev_b = rows[0][1], rows[1][1]
        delta = today_b - prev_b
        growth = delta / prev_b
        if growth > NAS_GROWTH_LIMIT and delta > NAS_GROWTH_MIN_BYTES:
            problems.append(...)
```

The 1 GB floor was added in September, when one backup was 0.16 GB, to stop exactly this ramp-up misfire. A single backup is now 1.24 GB, so the floor no longer filters one backup, and the ratio fires while the share is filling to its 4 daily copies:

| day | copies | Δ | ratio | fires |
|---|---:|---:|---:|---|
| 2 Dec | 2 | +1.21 GB | 101% | yes |
| 3 Dec | 3 | +1.24 GB | 52% | yes |
| 4 Dec (forecast) | 4 | about +1.25 GB | about 34% | **yes** |
| 5 Dec (forecast) | 4 (1 Dec copy pruned) | about +0.03 GB | about 1% | no |

After that, a Sunday copy entering the weekly band adds about one copy to five or more, under 25%, so the rule would be quiet in steady state. It would misfire again on any new share, and the fixed 1 GB floor will mean less and less as the backup grows.

**Proposed fix (not applied):** measure growth in backups, not in percent. Read the size of the newest `ytmon_*.db.gz` (B) and alert when the day's delta exceeds `1.5 × B` plus that day's raw tarball, i.e. more than one new backup landed. Add a second check: alert when the NAS directory holds a `ytmon_*.db.gz` that the retention policy would not keep, which catches a prune that stopped working. Both rules are quiet on a new share, scale with the backup, and catch the two real failures (a runaway writer, a dead prune). Factor the keep-set function out of `backup.sh`'s heredoc into a module both scripts import, so the two cannot drift apart. Tests: a new share (1 → 4 copies, quiet), steady state (quiet), two copies in one day (fires), an unpruned old copy (fires).

## 4. Why `--dry-run`

- Crontab line on the NUC: `46 12 * * *  tgsignal-wrap -p ytmon -n healthcheck -- /home/makerfaire/ytmon/code/deploy/healthcheck.sh --dry-run`. `.env` sets nothing for it, and `healthcheck.sh` passes its arguments on (`exec .venv/bin/python deploy/healthcheck.py "$@"`). The script's default is to send mail; the flag comes only from the crontab.
- **It is intended, not a cutover leftover.** The cutover brief prescribed this exact line (`docs/briefs/CC_brief_nuc_cutover_2026-11-30.md`, step 13), and the LOGBOOK cutover entry of 30 Nov says: "Alerts: through the monitor bot (`tgsignal-wrap -p ytmon`) … The healthcheck runs with `--dry-run`, so it sends no mail." `tgsignal-wrap` records the exit code and the output tail, and the monitor bot turns exit 1 into the Telegram alert. Without the flag nothing would change on the NUC anyway: `~/.taiwa_notify_secrets` does not exist there, so `notify()` would fail soft.
- Before the cutover, gdelt-server ran the healthcheck without the flag (`46 12 * * * /data/home/infosphere/youtube_monitoring/deploy/healthcheck.sh`, server crontab in `docs/reports/nuc_prereqs_2026-11-30.md`), mailing through the vendored `notify.py` to `TAIWA_ALERT_TO` in the server's `~/.taiwa_notify_secrets`, the address the GDELT jobs share. **Recipient not verified:** gdelt-server refused the login (no open control master), and the briefs forbid printing values from that file. Whether it was Betta can be checked in `~/dagster_home_prod/alerts.log` on the server, or by Ruggiero in his own mail.
- Stale text left behind: the `healthcheck.sh` header still says "Alerts via the vendored notify.py (Gmail SMTP…)", and the message "(--dry-run: no mail sent)" in every failing run reads like a test run.

**Proposed fix:** keep the bot as the alert channel. Correct the `healthcheck.sh` header and `docs/operations/ytmon_daily_run.md` (alerting section) to say so; optionally rename the flag `--no-mail` and keep `--dry-run` as an alias, so the production log does not look like a test.

## 5. Sweeps and the 09:18 runs

`logs/sweep.jsonl` (tail): each day has one "skipped" line at 06:30 Rome (21:30 Pacific) and one report at 07:30 Rome (22:30 Pacific), as designed. The first two lines are the 1 Dec deploy checks.

```
{"sweep": "skipped", "reason": "outside_window", "pacific_time": "2026-12-01 21:30", "window": "22:15-22:59"}
{"run_id": "1bdf226b68e0", "mode": "sweep", "started_at": "2026-12-02T06:30:01", "quota_before": 6414, … "units": 3386, … "quota_after": 9800, "finished_at": "2026-12-02T06:38:24"}
{"sweep": "skipped", "reason": "outside_window", "pacific_time": "2026-12-02 21:30", "window": "22:15-22:59"}
{"run_id": "8545b6f9d854", "mode": "sweep", "started_at": "2026-12-03T06:30:01", "quota_before": 6562, … "units": 3238, … "quota_after": 9800, "finished_at": "2026-12-03T06:38:08"}
```

`run_log` (times naive UTC):

| run_id | stage | started | units | items | note (start) |
|---|---|---|---:|---:|---|
| 6e46ff9b61d0 | sweep_comments | 12-01 15:16 | 0 | 0 | budget-0 deploy check |
| 1bdf226b68e0 | sweep_comments | 12-02 06:30 | 3,386 | 73,226 | 2011/264455 videos, 1968 expired |
| 8545b6f9d854 | sweep_comments | 12-03 06:30 | 3,238 | 66,374 | 2042/264645 videos, 7701 expired |

`quota_ledger` by Pacific day:

| Pacific day | units | calls | error_calls | made of |
|---|---:|---:|---:|---|
| 2026-11-30 | 6,574 | 6,574 | 149 | last server run |
| 2026-12-01 | **9,800** | 9,800 | 143 | run 367e64b3f5ce 6,414 + sweep 3,386 |
| 2026-12-02 | **9,800** | 9,800 | 278 | run ddb02fc15347 6,562 + sweep 3,238 |
| 2026-12-03 | 6,398 | 6,398 | 91 | run 07a2a8bebd8c so far; sweep at 4 Dec 07:30 Rome |

The 09:18 runs were unaffected: all four stages present on 1, 2 and 3 Dec, the 3 Dec run 57 + 1,293 + 1,147 + 3,901 = 6,398 units, exit 0 in 1,484 s. Tier 0 aged-out coverage moved from 25.07% to 25.21% (sweep 1) to 25.55% (sweep 2). Since the tier split, `resolve_channels` is due 2,826 instead of 4,281. `error_calls` doubled on 2 Dec (278); with `charge_error_responses: true` these are already inside the 9,800, so the 200-unit margin to the key's 10,000 holds. The Cloud console should still be compared for Pacific days 12-01 and 12-02.

`daily.py status` was not run: its `Database()` constructor opens the production file read-write and runs `_create_tables()`, so it was ruled out for a no-write check. It also shows only the current Pacific day; its "last 7 Pacific days" block is the `quota_ledger` query above.

**Proposed fix:** sweeps need none. Give `status` a read-only open (`mode=ro`, no `_create_tables`) so routine checks can run it without write access to production. Optional: `--day` to print one Pacific day's breakdown.
