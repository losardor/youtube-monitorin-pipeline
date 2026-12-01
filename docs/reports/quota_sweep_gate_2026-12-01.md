# Quota sweep: gate report (1 Dec 2026)

Brief: `docs/briefs/CC_brief_quota_sweep_2026-12-01.md`. Claude Code on the Mac; NUC used read-only and for a scratch test copy only. No API call on any key, no secret printed, no merge, no push, no deploy, no crontab change.

**Gate: passed.** Mac 222 passed, 11 skipped. NUC 232 passed, 1 skipped (195 existing + 37 new).

## Branch and commits

Worktree `~/Documents/Youtube/ytmon-sweep`, branch `feat/quota-sweep`, branched from `production` at **bf27001** (`LOGBOOK: production host moved to makerfaire-nuc (cutover 9cf11a0)`). The main checkout and `~/Documents/Youtube/ytmon_fix` were not touched.

| Commit | |
|---|---|
| 405e38c | Tests for the sweep, committed first and failing (29 failed, 3 passed: the two daily-run invariants recorded on bf27001 and the stage-name guard) |
| 3b06f18 | Implementation: stop rule, queue order, stage name, `--sweep`, config, wrapper, healthcheck |
| a32cb3b | Proposed cron lines (comments) and the operations section |
| 0836113, d73e5c9, 77b330b | `deploy/ytmon-cron`: NUC form of the lines, CRON_TZ finding, minute :30 note |
| 5d9dbaa | `deploy/healthcheck.sh`: header lists the sweep checks |

Files changed (bf27001..5d9dbaa): `config/config_daily.yaml`, `daily.py`, `src/daily.py`, `src/quota.py`, `deploy/run_sweep.sh` (new), `deploy/healthcheck.py`, `deploy/healthcheck.sh`, `deploy/ytmon-cron`, `docs/operations/ytmon_daily_run.md`, `tests/test_daily.py`, `tests/test_paths.py`. 936 insertions, 22 deletions.

## What was built

1. **Config.** `sweep:` block as specified, `expected: false`.
2. **`daily.py run --sweep`.** Comments stage only, `limits.max_tier = sweep.max_tier`, share 1.0 of a governor whose budget is `sweep.budget`, so the allowance is `sweep.budget - spent_today()`. Outside `start_window_pacific` (Pacific local time, minutes inclusive) it exits 0 before the lock, the database and the client, writing one `pipeline.log` line and one `{"sweep": "skipped", "reason": "outside_window", ...}` line on stdout. `--ignore-window` overrides; `--budget` overrides `sweep.budget` (for the budget-0 dry run). Same `advisory_lock` as the daily run.
3. **Stop rule** (`src/quota.py`). `QuotaGovernor(..., stop_before_reset_minutes=None, clock=None)`. With the option, `can_afford` is False when the time to midnight Pacific is at most N minutes, or once the Pacific day differs from the day at construction. Ledger keying is unchanged. Without the option, behaviour is unchanged. The report carries `stopped_by` when the rule ended the stage.
4. **Queue order and stage name** (`src/daily.py`). `_comment_queue(con, cfg, order='newest_first')`, `oldest_first` = tier ASC, `published_at` ASC; unknown order raises. `harvest_comments(..., stage_name='harvest_comments', queue_order='newest_first')`. `run_sweep()` logs as `sweep_comments` and returns a report shaped like `run()`'s with `mode: sweep`.
5. **Wrapper** `deploy/run_sweep.sh`. As `run_daily.sh`, with `exec flock -n "$YTMON_LOCK" timeout 95m .venv/bin/python daily.py run --sweep ...`, stdout to `logs/sweep.jsonl`, stderr to `logs/pipeline.log`.
6. **Healthcheck.** See below.
7. **Cron.** Proposed lines as comments in `deploy/ytmon-cron`; nothing installed.
8. **Docs.** "End-of-day sweep" section in `docs/operations/ytmon_daily_run.md`.

### Decisions agreed in the session that depart from, or add to, the brief

- **`QuotaExhausted` ends the comment stage, in the daily run too.** Before, `harvest_comments` marked the video pending and went on to the next one, so with the real client a key spent outside the governor cost one 403 per queued video. Now the video keeps its cursor, stays pending, the `run_log` row is written, and no further video is tried. This is the one behaviour change to a daily run without `--sweep`; it only shows on a day the key is refused, and is pinned by `test_quota_exhausted_also_stops_the_daily_comment_stage`.
- **`timeout 95m`, not 70m.** With 70m a 22:30 start is killed at 23:40, before the stop rule at 23:45, and a killed process writes no `run_log` row. 95m from the earliest start (22:15) ends at 23:50 Pacific, 08:50 Rome, ahead of the 09:18 run. It is a backstop for a hang only; about 3,400 units take roughly 15 to 20 minutes.
- **Healthcheck: sweep rows never count as the daily run, anywhere.** Beyond `EXPECTED_STAGES`, `checks()` took the newest finished `run_log` row as "the last run". On a day the daily run did not start, that is the sweep's row, and a 0-unit sweep then raised "spent 0 units" and "due > 0 but spent 0 units", while a sweep row would also hide a stale daily cron. `sweep_comments` is now excluded from `stage_completeness`, the last-run choice, the staleness check and both zero-spend checks. A day with only a sweep row reports "No run recorded".
- **Refused start writes a JSON line to `sweep.jsonl`** as well as the log line, so a later summary can tell "skipped" from "did not fire".

### Healthcheck

- `stage_completeness` drops `sweep_comments` rows before pooling the Rome day.
- `sweep_check(con, now, expected)`: with `sweep.expected` true, one problem line when no `sweep_comments` row finished in the last 36 hours.
- `sweep_expected()` reads `config/config_daily.yaml` (or `YTMON_CONFIG`); missing or unreadable gives False. `checks(con, now, sweep_expected=None)` reads it when not passed, so existing callers are unchanged.
- A 0-unit sweep is healthy.

## Tests

**Existing tests changed: none.** `git diff bf27001 -- tests` contains only added lines. No expected value was edited. One of my own new tests was fixed after the first implementation run (`test_sweep_takes_the_oldest_video_and_the_daily_run_the_newest` did not create its two sub-directories).

New tests (37 collected; the window test is parametrised six ways):

| Group | Tests |
|---|---|
| Known answers | allowance 3,386 from a 6,414 ledger and budget 9,800, spend never above it; 29/15/1-day videos with a one-video allowance: sweep takes 29, daily takes 1; one `sweep_comments` row and no `harvest_comments`; resume from stored cursor |
| False-positive guards | tier 1 video untouched with allowance left; sweep row does not stand in for a missing `harvest_comments`; a sweep alone is not a daily run; `expected` false/none OK, true/recent OK, true/none one line, true/older than 36 h one line; 0-unit sweep healthy; shipped config does not expect a sweep |
| Invariants | stop rule True at 23:44, False at 23:46; False after the Pacific day changes; no rule: unaffected at 23:59 and after midnight; stop rule ends a running sweep through the budget path and the row is written; window read in Pacific time (6 cases, also given Rome-zoned input); CLI at 10:00 Pacific: exit 0, no client, no `run_log` or ledger row, one JSON line; `--ignore-window` runs with budget 9,800 and the stop rule; daily stage allowances (100, 99, 99, 197) and queue order (d, a, c, b, e) as recorded on bf27001; order argument default and `oldest_first` |
| Edge cases | empty queue: one 0-item row; ledger at `sweep.budget`: 0 calls, one 0-unit row; `QuotaExhausted` on the first call: one attempt, videos stay pending, row written; same in the daily stage |
| Wrapper (`test_paths.py`) | no hard-coded host path; lock held during the run and `sweep.jsonl` written, `run.jsonl` not; `.env` missing exits 78; key unset exits 78; held lock exits 1 without starting Python |

### Gate results

**Mac** (worktree, Python 3.10.12): `pytest -q --no-cov` gives **222 passed, 11 skipped**. Skipped: 6 GNU-tool tests in `test_paths.py` (existing), 4 new wrapper tests (`linux_only`), 1 real-database test (existing). Baseline on bf27001 was 189 passed, 7 skipped.

**NUC** (`~/ytmon/dryrun/sweep-test/`, rsync of the worktree without `.git`, `data/`, `.env`, caches; `~/ytmon/code/.venv/bin/python`, Python 3.12.16, `YOUTUBE_API_KEY` and `YTMON_DB` unset): `pytest -q --no-cov` gives **232 passed, 1 skipped** (`test_daily.py:793`, production database not present). This matches the expected 195 existing + 37 new, 1 skipped. No failures on either host.

The scratch copy holds no database; no process opened the production database. `~/ytmon/code` is still at 9cf11a0 with only its known untracked `logs/run.jsonl`.

## Cron: proposal and CRON_TZ

Checked read-only on makerfaire-nuc: Ubuntu 22.04.5 LTS, `cron` 3.0pl1-137ubuntu3 (Debian vixie cron), active; system timezone **Europe/Rome**; `flock` and `timeout` in `/usr/bin`. The live ytmon crontab has no `CRON_TZ` line. Each job runs under `tgsignal-wrap -p ytmon -n <name>`, with a `PATH` line that includes `~/bots/venv/bin`.

**Proposed** (add to the ytmon block of the makerfaire crontab):

```cron
30 6 * * *   tgsignal-wrap -p ytmon -n sweep -- /home/makerfaire/ytmon/code/deploy/run_sweep.sh
30 7 * * *   tgsignal-wrap -p ytmon -n sweep -- /home/makerfaire/ytmon/code/deploy/run_sweep.sh
```

07:30 Rome is 22:30 Pacific in most weeks, and 06:30 Rome is 21:30 there, so it is refused. In the weeks when only one zone is on summer time (US from the second Sunday of March to the EU's last Sunday of March; the EU's last Sunday of October to the US's first Sunday of November), 06:30 Rome is 22:30 Pacific and 07:30 is 23:30, so it is refused. A refusal exits 0, so `tgsignal-wrap` stays quiet. A lock collision (exit 1) or a crash reaches the monitor bot.

**`CRON_TZ=America/Los_Angeles`: not a safe alternative on this host.** Neither `crontab(5)` nor the `cron` binary mentions `CRON_TZ`, so this cron does not implement it and treats it as an ordinary environment variable. A `30 22 * * *` line would fire at 22:30 Rome (13:30 Pacific), be refused by the window guard every day, and never sweep, silently until `sweep.expected` is true. Where `CRON_TZ` is honoured (cronie), it applies to every following line, so it would also move jobs added below it. The `CRON_TZ=Europe/Rome` line of the gdelt-server era worked only because it agreed with the host zone.

## The 11:05 Telegram summary

Produced by `monitorbot-check ytmon --summary` (crontab `5 11 * * *`). That is the `monitorbot` package installed in `~/bots/venv` on the NUC (`site-packages/monitorbot/checks/ytmon.py`, `cli.py`), **not in this repo**. It reads **only `logs/run.jsonl`** (path from `YTMON_RUN_LOG`, default `~/ytmon/code/logs/run.jsonl`), takes the last JSON line, and sends `summarise()` of it. It flags a report not from today (after 11:00 Rome), missing daily stages (`channels`, `discovery`, `videos`, `comments`), 0 units, or 0 comments with new videos.

Keeping the sweep in `logs/sweep.jsonl` matters here. Had the sweep appended to `run.jsonl`, on a day the daily run failed the summary would have read the sweep report as the daily run and reported "missing stages" instead of "no daily run report".

To add a sweep line in the next step, change `monitorbot` (in `~/bots`), not ytmon. Read the last line of `~/ytmon/code/logs/sweep.jsonl` (for example via a `YTMON_SWEEP_LOG` setting). Report `units_spent` and `stages.sweep_comments.{videos_done, comments, queued}` for a sweep report, and treat `{"sweep": "skipped"}` lines as expected (one a day). Only a missing report from today's window is worth a warning once `sweep.expected` is true.

## Open issues

1. **Monitor bot sweep line**: lives in `~/bots/monitorbot`, outside this repo; see above.
2. **Daily-path change** on `QuotaExhausted` (agreed). Worth one line in the LOGBOOK entry for the merge.
3. **`logs/sweep.jsonl`** is untracked like `logs/run.jsonl`; the `logs/` entry in `.gitignore` is still the open follow-up from the cutover.
4. **Operations doc**: the new section uses NUC paths, but the rest of `docs/operations/ytmon_daily_run.md` still describes gdelt-server (known follow-up from the cutover).
5. **Budget arithmetic from the start day on**: the daily spend changes from ~6,400 to ~9,800 units on the Pacific day the sweep starts. `charge_error_responses` is true, so served errors count against `sweep.budget`. The 200-unit margin to 10,000 covers manual queries and console disagreement as the 1,000 did before; it is now thinner.
6. **Ledger and the console**: a sweep finishing near 23:45 Pacific (08:45 Rome) bills the same Pacific day as that morning's 09:18 run. Any console comparison (Gate 3(e)) should be made for whole Pacific days.
7. **Concurrency with the dashboard and monitor-bot `*/15` jobs at :30**: these share no file or lock with ytmon. Noted only because the brief asked for clear minutes.
8. **Scratch copy** `~/ytmon/dryrun/sweep-test/` stays on the NUC until you say to remove it.

## After the gate (Ruggiero)

Review this report; merge `feat/quota-sweep` to `production` and push; `git pull` on the NUC; a sweep dry run by hand (`daily.py run --sweep --ignore-window --budget 0`, with `.env` sourced); set `sweep.expected: true`; add the two cron lines; LOGBOOK entry with the Pacific day the sweep starts.
