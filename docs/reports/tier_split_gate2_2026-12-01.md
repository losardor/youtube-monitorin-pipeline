# Tier split: gate 2 report, the handover kit (1 Dec 2026)

Brief: `docs/briefs/CC_brief_tier_split_handover_2026-12-01.md`, gate 2. Gate 1 merged as `077dcf7`, LOGBOOK `05e09a3`. Decisions of 1 Dec: the Wikidata candidates file is copied to the NUC (not committed); `tier_reason` stays in the seed.

Work as `makerfaire` on the NUC in user space: no sudo, no crontab change, no new user, no API call (the one dry run used a placeholder key, budget 0 and blocked sockets). `~/ytmon/code` and `~/ytmon/data` untouched; the production database never opened. No value from `.env` was printed; the key comparison below printed only true/false.

**Gate 2: the kit is assembled and rehearsed, but it must not leave as it is.** Two findings come first. Blocker 1 is resolved: the key was deleted on 1 Dec 2026 (see below); blocker 2 is open.

## Blockers

### 1. An API key is in the public repository's history (resolved 1 Dec: key deleted)

`losardor/youtube-monitorin-pipeline` is **public** on GitHub (`gh repo view`: visibility PUBLIC, 0 forks). A search of every commit (`git grep` over `git rev-list --all`, values never printed) finds **one full-length Google API key** (`AIza` + 35 characters):

- committed in `9689d47` (2025-11-25, "Setup migration branch for archivial purposes") in `config/config.yaml`, `config/config_comprehensive.yaml`, `logs/pipeline.log` and five `logs/auto_resume_202511*.log`;
- removed from the tree in `ee892cc` (2025-11-26, "Remove database and log files from version control"), but still in history;
- **not** the key in the NUC's `.env` today (compared in memory, result false), and absent from `HEAD`.

The LOGBOOK's earlier check ("the entire tracked tree for `AIza`-prefixed keys returns nothing", line 289) covered the tree, not the history. Whatever project that key belongs to (probably the Mac key or the 1M-request project, which the card lists among the three Cloud projects to retire), **it should be deleted in the Cloud console now**, independently of the handover: anyone who cloned or browsed the repository since it was pushed can use it against that project's quota. Rewriting history does not undo that exposure; revoking the key does.

The kit's `code/.git` (54 MB) contains it too.

**Resolution, 1 Dec 2026.** Identified without printing it: the key ends in `FTCk` and is the Mac key, the one still in the untracked `.env`, `config/config.yaml` and `config/config_comprehensive.yaml` of the Mac's main checkout; it is not the NUC's production key. Ruggiero deleted it in its Cloud project on 1 Dec 2026. Not verified by a request, since the brief allows no API call. The copy in the history is now inert, so the key alone no longer calls for a history rewrite; the data files of blocker 2 still do, if a clean history is wanted. Mac scripts that read the key (`collect.py`, `test_api_quick.py`) fail until a new key replaces it there or it is removed.

### 2. The repository tracks files under the brief's exclusion list

`code/` is a clean clone of `production` at `05e09a3`, as specified. It has no `.env`; `logs/` holds only `.gitkeep`; but `data/` is not empty, because the repository tracks it. Files that fall under the exclusion list, in the working tree and in history (report only; nothing removed):

| files | why excluded |
|---|---|
| `data/raw/wikidata_confirm/*.json` (73 files: 71 responses, of which 39 outlet_candidate, 26 person_candidate, 5 outlet_labelled, 1 person_labelled, plus `confirm_ids.json` and `confirm_meta.json`) | raw `channels.list` responses: snippet (title, description, customUrl, publishedAt, thumbnails), statistics, contentDetails, status |
| `data/gate2_sample.csv` (100 rows), `data/gate2_redraw.csv` (50) | `channel_title`, `subscribers`, `videos`, `topics`, `description` from the API |
| `data/validation/validation_results.csv` (3,307), `failed_channels.csv` (814), `real_failed_channels.csv` (814), `corrected_urls_validation.csv` (69), `validation_progress.json` | NewsGuard `domain` and `brand_name`, with API `channel_title`, `subscriber_count`, `video_count` |
| `data/problematic_urls_to_fix.csv` (103), `data/validation/encoded_urls.csv` (10), `comma_separated_urls.csv` (244) | NewsGuard `domain`, `brand_name` and source URLs |
| `reports/coverage_newsguard_unresolved.csv` (66) | NewsGuard domain and brand |
| `data/frame_tiers.csv` (6,036) | the tier assignment of the whole frame, including tier 0 (the NewsGuard channel list); its `label` falls back to API titles where Wikidata has none |
| `config/config.yaml`, `config/config_comprehensive.yaml`, `logs/*.log` (history only) | the key above; our logs |

Probably acceptable but for you to judge: `reports/coverage_wikidata_frame_gap.csv` and `data/wikidata_occupations.json`, `data/wikidata_citizenship.json` (Wikidata fields); `LOGBOOK.md` and `docs/reports/*` (our operational record: host paths, run IDs, checksums, aggregate counts, NewsGuard named in prose); `.claude/settings.local.json` (a local permissions list) and `.coverage`, which are stray. The NewsGuard column names also occur as schema in `src/database.py`, in tests, scripts and docs (14 files, listed below); that is code, not data.

Because the repository is public, these files are already public too. That is wider than the handover: the NewsGuard licence question on the card ("Is the NewsGuard frame transferable under the Sapienza licence?") and YouTube's storage rules both bear on it.

Ways to proceed with the kit (your call; none applied):

- **(a) A history-free export:** replace `code/` with `git archive` of `production` minus the paths above. No `.git`, so updates would come as a new archive, or later through (c).
- **(b) Remove the files in a commit** (and add them to `.gitignore`), then re-clone. The working tree is clean, but the history still carries them and the key.
- **(c) Rewrite the history** (`git filter-repo` on the paths and the key), force-push, re-clone everywhere (Mac, NUC, any other clone). Only then is a clone with history clean; it changes every commit hash after November 2025 and needs care with the NUC's `production` checkout.
- **(d) Make the repository private** in any case, and give Emanuele read access only after (b) or (c).

## The kit

`~/ytmon-handover/emergent/` on makerfaire-nuc:

| path | size | |
|---|---:|---|
| `code/` | 195 files, `.git` 54 MB | `git clone --branch production` from GitHub at `05e09a3` (contains the `077dcf7` merge). `.git/config` holds only the public URL: no credential (the NUC authenticates through the `gh` helper) |
| `seed/emergent_seed.csv` | 155,264 B | 1,456 rows |
| `config/local.yaml` | 4,284 B | template |
| `.env.template` | 1,422 B | his paths, empty key |
| `SIZING.md` | 6,757 B | |
| `SETUP.md` | 8,865 B | |

### Seed

`scripts/export_seed.py` from the kit's own `code/`, on `~/ytmon/dryrun/split_2026-12-01.db` (the 1 Dec 03:34 backup, unpacked, `quick_check` ok, sha256 unchanged since unpacking), with `~/ytmon/dryrun/seeds/wikidata/frame_candidates.csv` (copied from the Mac, sha256 equal, 17,094 rows).

| | rows | wd_item | wd_class | wd_label | wd_country | alt_of |
|---|---:|---:|---:|---:|---:|---:|
| Tier 1 | **788** | 100% | 100% | 93.4% | 81.0% | 5.1% |
| Tier 2 | **668** | 100% | 100% | 92.5% | 87.3% | 3.0% |
| All | 1,456 | 100% | 100% | 93.0% | 83.9% | 4.1% |

As expected (788 and 668). Every row has a Wikidata item; `wd_label` is empty where the label service returned only the QID. `tier_reason` (kept, as decided) takes 12 values, most frequent `topic+title` 500, `topic` 273, `topic+title:stale` 236, `topic+title:politics` 155, `topic:stale` 111, `topic:politics` 109; the suffix `country_from_citizenship` (48 rows) marks a `wd_country` taken from P27 rather than the channel's own country.

### `config/local.yaml`

The shipped config with: `collect_tiers: [1, 2]`, `daily_budget: 9000`, `sweep.expected: false` (and `sweep.max_tier: 2`, so it works if he turns it on), database path under `/home/<user>/`. Proposed from the sizing:

- discovery every **2 days for tier 1 and 3 for tier 2** (was 7 and 14), lookback 3 and 4: at 7 days 17 tier 1 channels exceed the 100 uploads two playlist pages hold and lose about 0.5% of uploads; at 2 days none does. Cost about 620 units a day against 160.
- comment windows **14 days for both tiers** (was 14 and 7), at least the discovery cadence as the brief requires.
- everything else as shipped, with comments pointing at the levers (`video_tracking_days`, `fetch_full_replies`, tier 1 page cap).

Checked on the Mac with the fake client: init from a four-row seed, a full daily run and a sweep under this config run all four stages and log the coverage note for tiers 1 and 2.

### `.env.template`

`YOUTUBE_API_KEY=` empty; `YTMON_CONFIG=config/local.yaml`; `YTMON_DB`, `YTMON_LOCK`, `YTMON_DATA_DIR`, `YTMON_DATA_MOUNT`, `YTMON_BACKUP_DIR`, `YTMON_RAW_DIR` under `/home/<user>/ytmon/`; `YTMON_NAS_DIR=/nonexistent/ytmon-emergent-nas`, a path he cannot create, so `backup.sh` keeps the local copy and logs a warning (exit 0, checked in `backup.sh`).

### `SIZING.md`

Aggregates only, from the backup copy (script `~/ytmon/dryrun/sizing_emergent.py`, read-only):

- channels per tier by status (tier 1: 783 active, 4 unresolved, 1 uploads unavailable; tier 2: 665 active, 3 unresolved);
- new videos a day: tier 1 about 3,300, tier 2 about 350 (days 15–30 before the backup, complete under both cadences), and the uploads lost per discovery cadence;
- comments per video from the 10.0% (tier 1) and 19.6% (tier 2) of videos with a statistics snapshot, taken almost all in September in the videos' first days, stated as a lower bound: tier 1 mean 57.6, median 3; tier 2 mean 291.2, median 47; thread pages per first pull 1.33 and 1.64 under the page caps;
- units a day per stage for discovery at 7/14 days (about 7,350 before replies and re-polls) and at 2/3 days (about 7,810), with the arithmetic and the allowances the share rule gives: under either option the videos and comments stages run short, with the levers listed;
- the tier 0 reference: the 1 Dec run per stage (86 / 1,311 / 1,140 / 3,877 units), the share rule and the end-of-day sweep.

### `SETUP.md`

In the brief's order: Cloud project and API; key (with the API restriction); the venv (uv 0.13.10, uv-managed CPython 3.12.16, `uv venv --python 3.12`, `uv pip install -r requirements.txt`, no pip in the venv, exactly as on this host); `.env` mode 600 and `config/local.yaml`; `init_from_seed.py`; tests; `daily.py run --budget 0`; first run by hand; `daily.py status` with `. deploy/paths.sh`; crontab at **09:52, 04:12 and 13:07 Rome**, clear of ours (03:34, 06:30, 07:30, 09:18, 11:05, 12:46) and of the host's `*/15` jobs; backups; the healthcheck with `--dry-run` and two ways to alert (the built-in Gmail path through `~/.taiwa_notify_secrets` in his home, or his own notifier on the exit codes). One paragraph on the rules: his key and project only, no API data between the projects, the 30-day retention rule.

### Rehearsal of `SETUP.md` steps 5–7

In `~/ytmon/dryrun/kit-rehearsal/` (a copy of `code/` with `local.yaml`; the kit itself untouched), with our venv:

- `init_from_seed.py`: 1,456 inserted; again: 0 inserted, 1,456 present.
- tests: **266 passed, 1 skipped**.
- `daily.py run --budget 0` with `YTMON_CONFIG=config/local.yaml`, a placeholder key and `socket.connect` disabled: exit 0, four `run_log` rows, 0 calls and 0 units in every stage.

## Exclusion checks

- Outside `code/` (seed, config, `.env.template`, `SIZING.md`, `SETUP.md`): **no** `source_domain`, `source_rating`, `source_orientation`; **no** `AIza`. The seed's header is the eight specified columns; no row matches `newsguard`, `subscriber`, `playlist` or an uploads-playlist ID.
- `code/` working tree: `AIza` once, in `LOGBOOK.md` line 289, as prose (no characters follow the prefix). The NewsGuard column names in 14 files: `src/database.py` (schema), `view_data.py`, `verify_queries.sql`, `scripts/{audit_frame_coverage,export_frame_tiers,load_frame,recheck_unresolved}.py`, `tests/{test_daily,test_tier_split,unit/test_database}.py`, `README.md`, `CLAUDE.md`, `BASIC_INSTRUCTIONS.md`, `docs/submission/data_collection_methodologyV2.md`. These are names, not values; the values are in the data files of blocker 2.
- `code/.git`: the key of blocker 1 and the data files of blocker 2.

## Permissions on makerfaire-nuc

| path | mode | |
|---|---|---|
| `/home/makerfaire` | `drwxr-xr-x` | any local user can enter and list |
| `~/ytmon`, `code`, `data`, `backups`, `dryrun`, `code/logs` | `drwxrwxr-x` | world-readable and traversable |
| `~/ytmon/data/youtube_monitoring.db` | `-rw-rw-r--` | **readable by any local user** |
| `~/ytmon/backups/ytmon_2026-12-01.db.gz` | `-rw-r--r--` | readable by any local user |
| `~/ytmon/code/logs/{run.jsonl,pipeline.log,backup.log}` | `-rw-rw-r--` | readable by any local user |
| `~/ytmon/dryrun/split_2026-12-01.db` | `-rw-rw-r--` | readable by any local user |
| `~/ytmon-handover` | `drwxrwxr-x` | readable by any local user |
| `~/ytmon/code/.env` | `-rw-------` | correct |
| `~/.config/tgbots/*.env`, `~/.config/nas/homes-225.cred` | `-rw-------` | correct |
| umask | `0002` | new files are group-writable and world-readable |

Today makerfaire is the only human account, so nothing is exposed yet; once Emanuele's user exists, it could read our database, backups and logs. Fix, in user space, **before** his user is created:

```bash
chmod 750 /home/makerfaire                       # others can no longer enter the home
chmod -R o-rwx ~/ytmon ~/ytmon-handover ~/bots   # belt and braces inside it
grep -q '^umask 027' ~/.profile || echo 'umask 027' >> ~/.profile   # new files not world-readable
```

Nothing found that needs another account to read `/home/makerfaire`: the bots and the dashboard run as `makerfaire`, and `~/dashboard` is already `700`. Cron jobs do not read `~/.profile`, so files they create keep cron's umask, but inside a `750` home no other user can reach them. Do not add Emanuele's user to the `makerfaire` group.

## Open issues

1. ~~Revoke the key of blocker 1.~~ Done 1 Dec 2026 (Mac key, ending `FTCk`). Remaining: replace or remove the dead key in the Mac checkout's `.env`, `config/config.yaml` and `config/config_comprehensive.yaml`. With the key deleted, this report can be pushed.
2. **Choose how `code/` reaches Emanuele** (blocker 2, options a–d), and whether the public repository should stay public.
3. **Sizing caveats:** comment counts are lower bounds (young snapshots); reply pages and re-polls were not measured separately; per-channel upload rates above 14 a day were themselves capped by discovery.
4. **Candidates file:** on the NUC at `~/ytmon/dryrun/seeds/wikidata/frame_candidates.csv`, still untracked in the repository; only needed again to regenerate the seed.
5. **Scratch on the NUC, kept until you say:** `~/ytmon/dryrun/split_2026-12-01.db` (3.6 GB, world-readable now, see above), `split-test/`, `kit-rehearsal/`, `sizing_emergent.py`, `seeds/`.

## Needs Ruggiero

Blocker 2; the permissions fix; then, with sudo, Emanuele's Linux user, his SSH key, the copy of the kit to his home with `chown`; whether he gets access to the repository; the vault card changes and the new card for his project.
