# Tier split: gate 1 report (1 Dec 2026)

Brief: `docs/briefs/CC_brief_tier_split_handover_2026-12-01.md`, gate 1 (code and tests). Claude Code on the Mac; NUC used as `makerfaire` in user space for a scratch test copy and an unpacked backup copy only. No API call, no secret printed or written, no merge, no push, no deploy, no crontab change. `~/ytmon/code` and `~/ytmon/data` untouched.

**Gate 1: passed.** Mac 254 passed, 13 skipped. NUC 266 passed, 1 skipped (232 existing + 34 new).

## Branch and commits

Worktree `~/Documents/Youtube/ytmon-split`, branch `feat/tier-split`, branched from `production` at **4d53ac6** (`LOGBOOK: sweep cron lines installed on the NUC, crontab backup recorded`).

| Commit | |
|---|---|
| a40e9d4 | Tests, committed first: 30 failing, 2 already passing (`.env` already reaches `paths.sh`; the healthcheck already read an absolute `YTMON_CONFIG`), 2 wrapper tests skipped off Linux |
| 1d6b908 | Implementation: tier 0 only, `export_seed.py`, `init_from_seed.py`, `YTMON_CONFIG`; the two existing tests below |
| (this report) | |

Files changed: `config/config_daily.yaml`, `daily.py`, `deploy/paths.sh`, `deploy/run_daily.sh`, `deploy/run_sweep.sh`, `deploy/healthcheck.py`, `.env.template`, `.gitignore`, `scripts/export_seed.py` (new), `scripts/init_from_seed.py` (new), `tests/test_daily.py`, `tests/test_paths.py`, `tests/test_tier_split.py` (new).

## What was built

### A. Tier 0 only

`collect_tiers: [0]`, with a comment giving the date, the reason and where tiers 1 and 2 went. The per-tier schedule entries for 1 and 2 stay in the file: they are the cadence the other project starts from, and no stage reads them while the tier is not collected. `sweep.max_tier` was already 0.

Tier 1 and 2 rows stay as they are. On a copy of the 1 Dec 03:34 backup (`~/ytmon/dryrun/split_2026-12-01.db`, `quick_check` ok), with the new code and config:

- **`daily.py status`** still lists every tier under "Channels by tier and status", because it reads `channels` without a tier filter. Tier 1: 783 active, 4 unresolved, 1 uploads_unavailable (788). Tier 2: 665 active, 3 unresolved (668). Tier 0: 2,814 / 12 / 30. Tier 3: 1,724 unknown.
- **`harvest_comments` coverage note** covers only the collected tiers, so it becomes `t0 discovered=838408 in_window=304243 collected=198452 aged_out=392580 aged_out_collected_share=0.2508`. Tiers 1 and 2 no longer appear in it.
- For the record, their figures on the same copy: tier 1 discovered 260,265, collected 0, aged out 220,226; tier 2 discovered 28,864, collected 0, aged out 28,807. **Neither tier has ever had a comment collected** (the tier 1/2 starvation of October), so the split loses no comment harvest; it frees their discovery (about 788/7 + 668/14 ≈ 160 units a day) and their video refreshes.
- **Videos of tiers 1 and 2 by `comments_state`**: tier 1 expired 215,425, pending 44,777, unavailable 63; tier 2 expired 28,780, pending 83, unavailable 1. `expire_stale_pending` runs only over the collected tiers, so the 44,860 pending rows stay `pending` from now on, a record of what was due when the tiers left, and are never marked expired. A coverage query on them must treat them as aged out (as `comment_coverage` already does).
- The comment queue under the new config holds 264,038 videos, all tier 0.

### B. Per-host config: `YTMON_CONFIG`

- `deploy/paths.sh` exports `YTMON_CONFIG`, default `config/config_daily.yaml`, relative to `$ROOT`.
- `run_daily.sh` and `run_sweep.sh` call `daily.py run [--sweep] --config "$YTMON_CONFIG"`. With the variable unset the argument is exactly the old `config/config_daily.yaml`, so the existing wrapper tests pass unchanged.
- `daily.py`: `config_path()` takes `--config` first, then `YTMON_CONFIG`, then `config/config_daily.yaml`, for both `run` and `status`.
- `deploy/healthcheck.py`: `CONFIG` is `YTMON_CONFIG` read relative to the checkout (an absolute path stays absolute), as the wrappers see it after `cd "$ROOT"`.
- `config/local.yaml` is in `.gitignore`; `.env.template` documents `YTMON_CONFIG`.

### C. Seed export and init

`scripts/export_seed.py --db <path> --tiers 1 2 --candidates <csv> --out <csv>`

- Columns `channel_id, tier, tier_reason, wd_item, wd_class, wd_label, wd_country, alt_of`, ordered by tier then channel ID.
- `tier`, `tier_reason`, `alt_of` from `channels`; `wd_item`, `wd_class`, `wd_label` (candidates `label`), `wd_country` (candidates `country`) from the candidates file only. No other column or table is read, and nothing falls back to `channel_title` or `channels.country`. `channels.wd_item` and `channels.wd_class` are not read either: the brief takes every `wd_*` from the file.
- A candidates `label` equal to the row's QID is exported empty: the Wikidata label service writes the QID when an item has no label (e.g. `Q61493249`), so it is not a label.
- The database is opened `mode=ro`. On a WAL database SQLite still leaves an empty `-wal` and `-shm` beside the file (a read-only reader cannot remove them); the database file itself is unchanged. `immutable=1` would avoid the two files but reads a torn state if anything writes meanwhile, so it was not used.

`scripts/init_from_seed.py --seed <csv> --db <path>`

- Validates the whole seed first, then checks an existing database read-only, then creates or opens it through `src.database.Database` and inserts in one transaction: `tier`, `tier_reason`, `wd_item`, `wd_class`, `alt_of`; `status` NULL, so the first `resolve_channels` queues every row. `wd_label` and `wd_country` have no column and stay in the seed file.
- Refuses with exit 2 and writes nothing: a duplicate `channel_id`; a tier that is empty, not a number, or outside 0–2; a database holding a channel absent from the seed; **and (an addition to the brief) a seed row that contradicts an existing row on any of the five seed fields**. Without that last rule a re-run with a changed seed would silently keep the old values.
- Idempotent: a re-run with the same seed inserts nothing and leaves every column, including those the pipeline filled since, as it was.

## Tests

### Existing tests changed

1. `tests/test_daily.py::test_shipped_config_collects_the_gated_tiers`: asserted `collect_tiers == [0, 1, 2]` in the shipped config; now `[0]`, docstring updated. The brief's expected exception.
2. `tests/test_daily.py::test_discovery_cadence_covers_the_frame_over_fourteen_days`: simulates 14 days of discovery over the whole 4,312-channel frame with the shipped config and asserts every tier is visited at its cadence. With tier 0 only it failed on tier 2 never being visited. It now pins `cfg['collect_tiers'] = [0, 1, 2]` inside the test, with a comment: it tests the shipped cadence over the whole frame, which the tier 1–2 project starts from. No expected value changed.

No other existing test changed. The `hc`, wrapper and sweep tests pass with `YTMON_CONFIG` unset.

One of my own new tests was corrected after the first implementation run: `test_export_does_not_write_to_the_database` asserted that no `-wal` file exists afterwards, which a read-only reader of a WAL database cannot guarantee (see C). It now asserts the database's sha256 is unchanged and any `-wal` is empty.

### New tests (34)

`tests/test_tier_split.py` (29):

| Group | Tests |
|---|---|
| Known answers | export of tiers 1–2 from a tier 0–3 fixture holds exactly the tier 1 and 2 IDs, header as specified; values come from `channels` and the candidates file; init from a three-row seed gives three rows with the seed's fields and status NULL; the next `resolve_channels` (fake client, `collect_tiers [1, 2]`) queues all three and sets them active; a run through `daily.py` with `YTMON_CONFIG` → `collect_tiers [1, 2]` touches tiers 1 and 2 only in all four stages; with the shipped config it touches tier 0 only |
| False-positive guards | every non-exported `channels` column and a `videos` row hold a marker string, none reaches the output file, and no API or NewsGuard column name is in the header; a tier 1 row with `channels.country` set and no Wikidata country exports an empty `wd_country`; a QID-only label exports empty; with the shipped config no tier 1 or 2 video is queued, and `expire_stale_pending` leaves them pending |
| Invariants | export → init → export gives byte-identical files; init twice changes nothing; init after the pipeline wrote columns changes nothing; the export leaves the database file unchanged (chmod 444); `config_path()` order (`--config`, `YTMON_CONFIG`, default; empty variable = default); `daily.py status` reads `YTMON_CONFIG`; the healthcheck reads `YTMON_CONFIG`, relative to the checkout or absolute |
| Edge cases | empty seed: schema, no rows, exit 0; duplicate ID, tier 3, −1, non-numeric, empty tier: exit ≠ 0, no file created, and an existing database unchanged; `alt_of` outside the seed kept as text; database with a channel absent from the seed refused; contradicting seed refused; `config/local.yaml` in `.gitignore` and `YTMON_CONFIG` in `.env.template` |

`tests/test_paths.py` (5): `paths.sh` exports the default `YTMON_CONFIG`, and the `.env` value when set; `run_daily.sh` and `run_sweep.sh` pass it to `daily.py` (Linux, `flock`); neither wrapper names a config file of its own.

### Gate results

- **Mac** (worktree, Python 3.10.12): `pytest -q --no-cov` → **254 passed, 13 skipped**. Skipped: the 11 existing GNU-tool and real-database skips, and the 2 new wrapper tests (`linux_only`). Baseline on 4d53ac6: 222 passed, 11 skipped.
- **NUC** (`~/ytmon/dryrun/split-test/`, rsync without `.git`, `data/`, `logs/`, `.env`, caches; `~/ytmon/code/.venv/bin/python`, Python 3.12.16; `YOUTUBE_API_KEY`, `YTMON_DB`, `YTMON_CONFIG` unset): **266 passed, 1 skipped** (`test_daily.py:793`, production database not present). Expected 232 + 34, 1 skipped. No failures on either host.

## LOGBOOK draft (Ruggiero fills in the day)

```markdown
## 2026-12-0X: Tier 0 only from Pacific day [YYYY-MM-DD]; tiers 1 and 2 move to a separate project

### Summary
- **Decision (1 Dec):** the monitoring splits into two research projects, each its own API client. This project keeps tier 0 (the NewsGuard frame, misinformation), aiming at complete coverage. Tiers 1 and 2 (polarisation in emergent news media) move to Emanuele Brugnoli's project: his own Google account, Cloud project and key, his own Linux user, database, cron, backups and alerts on makerfaire-nuc. The two collections exchange no API data unless YouTube approves it.
- **Effective:** Pacific day [YYYY-MM-DD], the first run after the deploy of [commit]. From that day `collect_tiers` is `[0]`.
- **Tier 1 and 2 rows stay in this database as a record** and are queued by no stage. On the 1 Dec backup: tier 1 788 channels, 260,265 videos; tier 2 668 channels, 28,864 videos; neither tier ever had a comment collected. Their 44,860 pending videos stay `pending` (no longer expired); the harvest coverage note reports tier 0 only.
- **Freed quota:** tier 1 and 2 discovery (about 160 units a day) and their video refreshes now go to tier 0 through the stage shares.
- **`YTMON_CONFIG`** (default `config/config_daily.yaml`) selects the config for the wrappers, `daily.py` and the healthcheck; a host with its own collection uses an untracked `config/local.yaml`.
- **Seed tools:** `scripts/export_seed.py` (channel IDs, our tier decision, Wikidata fields only) and `scripts/init_from_seed.py`. Gate report: `docs/reports/tier_split_gate1_2026-12-01.md`.
```

## Open issues

1. **The Wikidata candidates file is not in the repository.** `seeds/wikidata/frame_candidates.csv` (17,094 rows, one per channel, from the Wikidata P2397 harvest per `external/ytmon/README.md`) exists only untracked in the main Mac checkout; `seeds/` is not on `production` and not on the NUC. Gate 2 needs it on the NUC to build the seed: either copy it to `~/ytmon/dryrun/` for the export, or commit it (Wikidata content, CC0). Your call.
2. **`tier_reason` encodes the outcome of checks on API data.** Values such as `topic+title`, `topic:stale` (no upload in 180 days) or `title_only:gate2_fp68` record our decision, but `topic` and `stale` were decided from `topicDetails` and upload dates. The brief lists `tier_reason` for export; confirm that a decision label, rather than the data behind it, is acceptable to hand over. Removing it is a one-line change.
3. **Quota shares under tier 0 only** are unchanged. Discovery for tier 0 at its 2-day cadence needs about 1,428 units a day; `share_discovery: 0.20` was sized for the whole frame (about 1,590). Whatever discovery leaves passes to the later stages and to the sweep, so nothing is lost, but the shares could be revisited at the Gate 3(f) sizing.
4. **`docs/operations/ytmon_daily_run.md`** does not mention `YTMON_CONFIG` yet; the gate 2 `SETUP.md` will. A two-line note in the operations doc can go with the merge.
5. **NUC scratch files kept:** `~/ytmon/dryrun/split-test/` (code) and `~/ytmon/dryrun/split_2026-12-01.db` (3.6 GB, unpacked 1 Dec 03:34 backup, opened by `daily.py status` with the new code, which may have run migrations on that copy). The copy can serve the gate 2 sizing, or be replaced by a newer backup then.

## Needs Ruggiero

Review; merge to `production` and push; `git pull` on the NUC; the LOGBOOK entry with the Pacific day tier 0 only takes effect; the decision on open issues 1 and 2 before gate 2.
