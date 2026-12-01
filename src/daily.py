"""
Daily monitoring stages.

Four stages, run in order, each with a fixed share of the day's remaining
budget:

  resolve_channels  channels.list, refresh metadata and take a snapshot
  discover_uploads  playlistItems.list on channels.uploads_playlist
  refresh_videos    videos.list, statistics snapshot for tracked videos
  harvest_comments  commentThreads.list, resumable per video

Named `daily`, not `monitor`: monitor_collection.py is the terminal progress
viewer for backfills and the two must not be confused.

Two properties are load-bearing and are what the tests pin down:

  - Every stage stops cleanly when its budget share is spent, leaving enough
    state behind to resume exactly where it stopped on the next run.
  - Snapshots are append-only. Re-observing a channel or video adds a row; it
    never overwrites one. Re-observing a comment inserts nothing and does not
    count towards the run's item total.

Two deliberate differences from the ytmon reference implementation:

  - Tier-aware ordering. Every stage processes tier 0 before tier 1 before
    tier 2, with one shared budget over the union, so lower tiers get only
    what is left after the primary frame is served.
  - Tier-specific depth. max_comment_pages_per_video and comment_tracking_days
    are per-tier mappings, not scalars.
"""

from __future__ import annotations

import copy
import json
import logging
import sqlite3
import uuid
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from src.errors import QuotaExhausted, CommentsDisabled, ItemUnavailable, APIError
from src.timeutil import utcnow as _utcnow, utcnow_dt
from src.quota import Budget, PACIFIC, pacific_day

logger = logging.getLogger(__name__)

TIERS = (0, 1, 2)

# comments_state values and what each means for the budget:
#   pending      never harvested; still inside its tier's tracking window
#   done         harvested; re-polled while the count keeps growing
#   disabled     the channel turned comments off
#   unavailable  the video is gone
#   expired      aged out of the tracking window before it was reached.
#                Not an error -- an explicit record that this video was
#                never harvested, so coverage can be measured rather than
#                assumed. Leaving it 'pending' would overstate the queue
#                forever, because newer videos always outrank it.
#   deferred     deliberately parked: collected before the daily pipeline
#                existed and not worth competing with live videos for
#                quota. Revisited only by an explicit decision.
COMMENT_STATE_EXPIRED = 'expired'
COMMENT_STATE_DEFERRED = 'deferred'

# Tier 3 is "recorded, never collected": the row exists to document that the
# candidate was considered and rejected. No stage may spend a unit on it.
TIER_NEVER_COLLECT = 3


def collect_tiers(cfg: dict) -> list:
    """
    Tiers this run may spend quota on.

    `collect_tiers` in config is the standing scope decision -- a tier that has
    not passed its gate is left out of it. `--max-tier` narrows further for a
    single run. Tier 3 is filtered out unconditionally: no configuration can
    opt into collecting rows recorded never to be collected.
    """
    tiers = cfg.get('collect_tiers')
    if tiers is None:
        tiers = [t for t in TIERS]
    tiers = [int(t) for t in tiers if int(t) < TIER_NEVER_COLLECT]

    max_tier = cfg.get('limits', {}).get('max_tier')
    if max_tier is not None:
        tiers = [t for t in tiers if t <= int(max_tier)]
    return sorted(set(tiers))


def _tier_filter(cfg: dict) -> tuple:
    """SQL fragment and params restricting a query to the collectable tiers."""
    tiers = collect_tiers(cfg)
    if not tiers:
        return "0", ()          # nothing collectable: match no rows
    placeholders = ','.join('?' * len(tiers))
    return f"COALESCE(tier, 0) IN ({placeholders})", tuple(tiers)


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------

# Re-exported so existing callers (and the stages below) keep one definition.
utcnow = _utcnow


def _chunks(seq, n):
    for i in range(0, len(seq), n):
        yield seq[i:i + n]


def _int(v) -> Optional[int]:
    """Coerce an API statistic to int, preserving absence as None.

    A missing commentCount means comments are disabled, which is not zero.
    """
    if v is None or v == '':
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _iso_days_ago(days: int) -> str:
    return (datetime.now(timezone.utc) - timedelta(days=days)).replace(tzinfo=None).isoformat()


def _pacific_due_date(days: int, today: str = None) -> str:
    """
    The latest discovery date that is still due today, as YYYY-MM-DD.

    A channel is due when it was last discovered on or before
    (today - cadence), both read as Pacific billing dates. Pacific is used
    because it is the day the quota ledger is keyed by, so a run's cadence and
    its budget roll over together.
    """
    from datetime import date
    anchor = date.fromisoformat(today or pacific_day())
    return (anchor - timedelta(days=days)).isoformat()


def due_by_date(column: str, days: int, today: str = None) -> tuple:
    """
    SQL fragment and parameter for "this column's date is at or past due".

    The one place the cadence test lives. Both stages that schedule on a
    cadence use it, so they cannot drift apart again: discovery was converted
    to Pacific dates in ee6a1d3 while resolve_channels was left comparing
    timestamps, and the two then behaved differently for the same config.

    A NULL column counts as due -- never observed, so always owed an
    observation.
    """
    return (f"({column} IS NULL OR date({column}) <= ?)",
            _pacific_due_date(days, today))


def _jdump(value) -> Optional[str]:
    return json.dumps(value) if value is not None else None


def _per_tier(cfg_value, tier: int, default):
    """
    Read a possibly per-tier config value.

    Accepts a scalar (same for every tier) or a mapping {tier: value}. YAML
    gives integer keys, JSON and env overrides give strings, so both are tried.
    """
    if cfg_value is None:
        return default
    if isinstance(cfg_value, dict):
        if tier in cfg_value:
            return cfg_value[tier]
        if str(tier) in cfg_value:
            return cfg_value[str(tier)]
        return default
    return cfg_value


def log_run(con, run_id: str, stage: str, started_at: str, budget: Budget,
            items: int, note: str = None) -> None:
    """
    Record one stage in run_log.

    budget.calls is this stage's call count, not the session's: ytmon passed
    gov.session_calls here, which is cumulative and overstates every stage
    after the first.
    """
    con.execute(
        "INSERT INTO run_log (run_id, stage, started_at, finished_at, calls, "
        "units_spent, items, note) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (run_id, stage, started_at, utcnow(), budget.calls, budget.used, items, note),
    )
    con.commit()


def insert_ignore(con, table: str, rows: List[Dict]) -> int:
    """
    Insert rows, skipping ones already present.

    Returns the number of rows actually inserted, which is what a stage
    reports as items: a comment seen again on a later run is not a new item
    and must not inflate the count.
    """
    if not rows:
        return 0
    cols = list(rows[0].keys())
    sql = (f"INSERT OR IGNORE INTO {table} ({','.join(cols)}) "
           f"VALUES ({','.join('?' * len(cols))})")
    before = con.total_changes
    con.executemany(sql, [tuple(r.get(c) for c in cols) for r in rows])
    con.commit()
    return con.total_changes - before


def _tier_ordered(con, sql: str, params: tuple = ()) -> List[sqlite3.Row]:
    """
    Run a query that selects channels, ordering tier 0 first.

    The caller's SQL supplies its own tail ordering; `{tier_order}` in the SQL
    is replaced by the tier clause so a stage can order within a tier however
    it likes.
    """
    return con.execute(sql.format(tier_order="COALESCE(tier, 0) ASC"), params).fetchall()


# ---------------------------------------------------------------------------
# stage 1: resolve / refresh channels
# ---------------------------------------------------------------------------

def resolve_channels(con, client, cfg: dict, run_id: str) -> dict:
    """
    Refresh channel metadata and append a channel snapshot.

    Also populates uploads_playlist, which stage 2 needs and which costs
    nothing extra: it arrives in contentDetails on the same call.
    """
    started = utcnow()
    budget = Budget(client.governor, cfg['quota']['share_channels'], floor=1)

    # Pacific-date cadence, not elapsed hours. last_checked is written at
    # stage start, so comparing it against "run start minus exactly N days"
    # made staleness turn on sub-second cron jitter: the channel series lost
    # 2026-09-19 and 2026-09-22 entirely that way.
    due_sql, due_param = due_by_date(
        'last_checked', cfg['schedule']['channel_refresh_days'])

    tier_sql, tier_params = _tier_filter(cfg)
    rows = _tier_ordered(con, f"""
        SELECT channel_id FROM channels
         WHERE {tier_sql}
           AND (status IS NULL OR status = 'unresolved' OR {due_sql})
           AND COALESCE(status, '') != 'uploads_unavailable'
         ORDER BY {{tier_order}},
                  (last_checked IS NULL) DESC, last_checked ASC
    """, tier_params + (due_param,))
    todo = [r[0] for r in rows]

    now = utcnow()
    resolved, unresolved = 0, 0

    for batch in _chunks(todo, 50):
        if not budget.ok():
            break
        try:
            page = client.channels_by_id(batch)
        except QuotaExhausted:
            break
        except (ItemUnavailable, APIError) as e:
            logger.warning(f"channels.list batch failed: {e}")
            continue

        returned = set()
        for item in page.get('items', []):
            cid = item['id']
            returned.add(cid)
            sn = item.get('snippet', {})
            st = item.get('statistics', {})
            uploads = (item.get('contentDetails', {})
                           .get('relatedPlaylists', {})
                           .get('uploads'))

            con.execute("""
                UPDATE channels
                   SET channel_title = ?, custom_url = ?, country = ?,
                       published_at = ?, description = ?, topic_categories = ?,
                       uploads_playlist = COALESCE(?, uploads_playlist),
                       subscriber_count = ?, video_count = ?, view_count = ?,
                       -- A channel whose uploads playlist is refusing is not
                       -- 'active' just because channels.list answers: flipping
                       -- it back would have discovery demote it again next
                       -- run, the two oscillating a unit at a time forever.
                       status = CASE WHEN status = 'uploads_unavailable'
                                     THEN status ELSE 'active' END,
                       last_checked = ?, last_updated_at = ?,
                       first_collected_at = COALESCE(first_collected_at, ?)
                 WHERE channel_id = ?
            """, (
                sn.get('title'), sn.get('customUrl'), sn.get('country'),
                sn.get('publishedAt'), (sn.get('description') or '')[:5000],
                _jdump(item.get('topicDetails', {}).get('topicCategories')),
                uploads,
                _int(st.get('subscriberCount')), _int(st.get('videoCount')),
                _int(st.get('viewCount')),
                now, now, now, cid,
            ))

            con.execute("""
                INSERT OR IGNORE INTO channel_snapshots (
                    channel_id, observed_at, subscriber_count,
                    hidden_subscribers, view_count, video_count
                ) VALUES (?, ?, ?, ?, ?, ?)
            """, (
                cid, now,
                _int(st.get('subscriberCount')),
                int(bool(st.get('hiddenSubscriberCount'))),
                _int(st.get('viewCount')), _int(st.get('videoCount')),
            ))
            resolved += 1

        # Ids the API did not return are dead: terminated, deleted, or wrong.
        # Marked, never deleted -- a channel that 404s today may be a
        # temporary suspension, and the row carries the seed provenance.
        for cid in set(batch) - returned:
            con.execute(
                "UPDATE channels SET status = 'unresolved', last_checked = ? "
                "WHERE channel_id = ?", (now, cid))
            unresolved += 1
        con.commit()

    log_run(con, run_id, 'resolve_channels', started, budget, resolved,
            f"{len(todo)} queued, {unresolved} unresolved due={len(todo)}")
    return {'queued': len(todo), 'resolved': resolved,
            'unresolved': unresolved, 'units': budget.used,
            'calls': budget.calls}


# ---------------------------------------------------------------------------
# stage 2: discover new uploads
# ---------------------------------------------------------------------------

def discover_uploads(con, client, cfg: dict, run_id: str) -> dict:
    """
    Find new uploads through each channel's uploads playlist.

    playlistItems.list costs 1 unit per page of 50, where search.list would
    cost 100 for the same answer. This is why search is banned on this path.
    """
    started = utcnow()
    budget = Budget(client.governor, cfg['quota']['share_discovery'], floor=1)
    max_pages = cfg['limits']['max_upload_pages_per_channel']
    stop_known = cfg['limits']['stop_after_known_videos']
    cadence_cfg = cfg['schedule'].get('discovery_days')
    lookback_cfg = cfg['schedule']['upload_lookback_days']

    # Per-tier cadence. playlistItems costs a hard 1 unit per channel per
    # visit, so visiting every channel every day is what makes the primary
    # frame alone exceed a 10k budget. Tier 0 every 2 days, tier 1 weekly,
    # tier 2 fortnightly keeps the whole frame inside one day's discovery
    # share. A channel is queued only once its own cadence has elapsed, and
    # within a tier the longest-unvisited go first, so no channel starves.
    tiers = collect_tiers(cfg)
    clauses, params = [], []
    for tier in tiers:
        days = _per_tier(cadence_cfg, tier, 1)
        # Due on the Pacific *date*, not by timestamp arithmetic. A strict
        # "older than N days" test evaluated at a fixed daily run time rounds
        # the cadence up to the next whole run: a channel visited at 10:00
        # comes due at 10:00 two days later, which is after the 07:18 run, so
        # it waits until the following morning and tier 0 ran at an effective
        # 2.85-day cadence instead of 2. Comparing dates makes "every 2 days"
        # mean what it says regardless of the hour either event happened.
        frag, param = due_by_date('last_discovered', days)
        clauses.append(f"(COALESCE(tier, 0) = ? AND {frag})")
        params.extend([tier, param])
    due_sql = " OR ".join(clauses) if clauses else "0"

    chans = _tier_ordered(con, f"""
        SELECT channel_id, uploads_playlist, COALESCE(tier, 0) AS tier
          FROM channels
         WHERE status = 'active' AND uploads_playlist IS NOT NULL
           AND ({due_sql})
         ORDER BY {{tier_order}},
                  (last_discovered IS NULL) DESC,
                  COALESCE(last_discovered, '') ASC
    """, tuple(params))

    known = {r[0] for r in con.execute("SELECT video_id FROM videos")}
    now = utcnow()
    new_rows, scanned = [], 0

    for ch in chans:
        if not budget.ok():
            break
        channel_id, playlist, tier = ch[0], ch[1], ch[2]
        # Lookback is the tier's cadence plus a day, so consecutive passes
        # overlap and no upload can fall into the gap between them.
        lookback = _iso_days_ago(_per_tier(lookback_cfg, tier,
                                           _per_tier(cadence_cfg, tier, 1) + 1))
        consecutive_known, pages, token = 0, 0, None

        while budget.ok() and pages < max_pages:
            try:
                page = client.playlist_items(playlist, page_token=token)
            except ItemUnavailable:
                con.execute(
                    "UPDATE channels SET status = 'unresolved', last_checked = ? "
                    "WHERE channel_id = ?", (now, channel_id))
                con.commit()
                break
            except QuotaExhausted:
                break
            except APIError as e:
                logger.warning(f"playlistItems failed for {channel_id}: {e}")
                break

            pages += 1
            stop = False
            for item in page.get('items', []):
                cd = item.get('contentDetails', {})
                vid, pub = cd.get('videoId'), cd.get('videoPublishedAt')
                if not vid:
                    continue
                if pub and pub < lookback:
                    # The playlist is newest-first, so everything past here is
                    # older than the lookback window.
                    stop = True
                    continue
                if vid in known:
                    consecutive_known += 1
                    if consecutive_known >= stop_known:
                        stop = True
                    continue
                consecutive_known = 0
                known.add(vid)
                new_rows.append(dict(
                    video_id=vid, channel_id=channel_id, published_at=pub,
                    comments_state='pending', comment_pages_fetched=0,
                    collected_at=now,
                ))

            token = page.get('nextPageToken')
            if stop or not token:
                break

        if pages:
            # Only a channel we actually paged counts as discovered; one
            # skipped on budget stays due and keeps its place at the front.
            con.execute("UPDATE channels SET last_discovered = ? "
                        "WHERE channel_id = ?", (now, channel_id))
            scanned += 1
    con.commit()

    inserted = insert_ignore(con, 'videos', new_rows)
    log_run(con, run_id, 'discover_uploads', started, budget, inserted,
            f"{scanned}/{len(chans)} due channels scanned due={len(chans)}")
    return {'channels_scanned': scanned, 'channels_due': len(chans),
            'new_videos': inserted, 'units': budget.used, 'calls': budget.calls}


# ---------------------------------------------------------------------------
# stage 3: video metadata and statistics
# ---------------------------------------------------------------------------

def refresh_videos(con, client, cfg: dict, run_id: str) -> dict:
    """Fill in metadata for newly discovered videos and snapshot statistics."""
    started = utcnow()
    budget = Budget(client.governor, cfg['quota']['share_videos'], floor=1)
    stale_before = _iso_days_ago(cfg['schedule']['video_restat_days'])
    track_after = _iso_days_ago(cfg['schedule']['video_tracking_days'])

    tier_sql, tier_params = _tier_filter(cfg)
    rows = con.execute(f"""
        SELECT v.video_id
          FROM videos v
          LEFT JOIN channels c ON c.channel_id = v.channel_id
         WHERE {tier_sql.replace('COALESCE(tier, 0)', 'COALESCE(c.tier, 0)')}
           AND (v.last_stats_at IS NULL
                OR (v.published_at >= ? AND v.last_stats_at < ?))
         ORDER BY COALESCE(c.tier, 0) ASC,
                  (v.last_stats_at IS NULL) DESC, v.published_at DESC
    """, tier_params + (track_after, stale_before)).fetchall()
    todo = [r[0] for r in rows]

    now = utcnow()
    got, gone, moved, skipped = 0, 0, 0, 0

    for batch in _chunks(todo, 50):
        if not budget.ok():
            break
        try:
            page = client.videos_by_id(batch)
        except QuotaExhausted:
            break
        except (ItemUnavailable, APIError) as e:
            logger.warning(f"videos.list batch failed: {e}")
            continue

        returned = set()
        for item in page.get('items', []):
            vid = item['id']
            returned.add(vid)
            sn = item.get('snippet', {})
            st = item.get('statistics', {})
            cd = item.get('contentDetails', {})

            duration_seconds = None
            if cd.get('duration'):
                try:
                    import isodate
                    duration_seconds = int(isodate.parse_duration(cd['duration']).total_seconds())
                except Exception:
                    pass

            view_count = _int(st.get('viewCount'))
            like_count = _int(st.get('likeCount'))
            comment_count = _int(st.get('commentCount'))

            # Write the API's channelId only when it names a channel we hold.
            # A video that moved to a channel outside the frame keeps the
            # channel we found it under, and the move is recorded.
            api_channel = sn.get('channelId')
            if api_channel and not _channel_known(con, api_channel):
                _record_channel_move(con, vid, api_channel, now)
                api_channel = None
                moved += 1

            # Any other integrity failure costs this one video (it stays due
            # and is retried next run), not the stage and the comment harvest
            # queued behind it. The savepoint nests inside the batch's
            # transaction; opened outside one, its RELEASE would commit per
            # video instead of once per batch.
            if not con.in_transaction:
                con.execute("BEGIN")
            con.execute("SAVEPOINT refresh_video")
            try:
                _write_video_refresh(con, vid, item, api_channel, duration_seconds,
                                     view_count, like_count, comment_count, now)
            except sqlite3.IntegrityError as e:
                con.execute("ROLLBACK TO refresh_video")
                con.execute("RELEASE refresh_video")
                logger.error(f"video {vid}: refresh skipped, {e}")
                skipped += 1
                continue
            con.execute("RELEASE refresh_video")
            got += 1

        for vid in set(batch) - returned:
            con.execute(
                "UPDATE videos SET comments_state = 'unavailable', last_stats_at = ? "
                "WHERE video_id = ?", (now, vid))
            gone += 1
        con.commit()

    note = f"{len(todo)} queued, {gone} unavailable"
    if moved:
        note += f", {moved} moved off-frame"
    if skipped:
        note += f", {skipped} skipped on integrity error"
    log_run(con, run_id, 'refresh_videos', started, budget, got,
            f"{note} due={len(todo)}")
    return {'queued': len(todo), 'refreshed': got, 'unavailable': gone,
            'moved_off_frame': moved, 'skipped': skipped,
            'units': budget.used, 'calls': budget.calls}


def _channel_known(con, channel_id: str) -> bool:
    return con.execute("SELECT 1 FROM channels WHERE channel_id = ?",
                       (channel_id,)).fetchone() is not None


def _record_channel_move(con, video_id: str, new_channel: str, now: str) -> None:
    """Log and record a video whose API channelId is outside the frame."""
    row = con.execute("SELECT channel_id FROM videos WHERE video_id = ?",
                      (video_id,)).fetchone()
    old_channel = row[0] if row else None
    logger.warning(f"video {video_id}: videos.list channelId {new_channel} is not "
                   f"in channels; keeping {old_channel}")
    con.execute("""
        INSERT INTO video_channel_moves (video_id, old_channel_id, new_channel_id,
                                         first_seen_at, last_seen_at)
        VALUES (?, ?, ?, ?, ?)
        ON CONFLICT (video_id, new_channel_id)
        DO UPDATE SET last_seen_at = excluded.last_seen_at
    """, (video_id, old_channel, new_channel, now, now))


def _write_video_refresh(con, vid, item, channel_id, duration_seconds,
                         view_count, like_count, comment_count, now) -> None:
    """The metadata update and the statistics snapshot for one video."""
    sn = item.get('snippet', {})
    cd = item.get('contentDetails', {})
    con.execute("""
                UPDATE videos
                   SET channel_id = COALESCE(?, channel_id),
                       title = ?, description = ?, published_at = ?,
                       duration = ?, duration_seconds = ?, category_id = ?,
                       default_language = ?, default_audio_language = ?,
                       tags = ?, topic_categories = ?,
                       made_for_kids = ?, has_captions = ?,
                       thumbnail_url = ?,
                       view_count = ?, like_count = ?, comment_count = ?,
                       last_stats_at = ?, collected_at = COALESCE(collected_at, ?)
                 WHERE video_id = ?
            """, (
                channel_id, sn.get('title'), sn.get('description'),
                sn.get('publishedAt'), cd.get('duration'), duration_seconds,
                sn.get('categoryId'), sn.get('defaultLanguage'),
                sn.get('defaultAudioLanguage'),
                _jdump(sn.get('tags')),
                _jdump(item.get('topicDetails', {}).get('topicCategories')),
                item.get('status', {}).get('madeForKids'),
                cd.get('caption') == 'true',
                sn.get('thumbnails', {}).get('high', {}).get('url'),
                view_count, like_count, comment_count,
                now, now, vid,
            ))

    con.execute("""
                INSERT OR IGNORE INTO video_snapshots (
                    video_id, observed_at, view_count, like_count, comment_count
                ) VALUES (?, ?, ?, ?, ?)
            """, (vid, now, view_count, like_count, comment_count))


# ---------------------------------------------------------------------------
# stage 4: comments
# ---------------------------------------------------------------------------

# Queue orders for _comment_queue. Tier first in both; within a tier the daily
# run serves the newest videos (live conversations) and the end-of-day sweep
# the oldest (the next to leave their tracking window).
QUEUE_ORDERS = {'newest_first': 'DESC', 'oldest_first': 'ASC'}


def _comment_queue(con, cfg, order: str = 'newest_first') -> List[sqlite3.Row]:
    """
    Videos worth spending comment quota on, most deserving first.

    Two claims on the budget: videos never pulled, and videos whose comment
    count has grown materially since the last pull, meaning the conversation
    is still live. Growth is measured against the newest statistics snapshot.

    The tracking window is per tier, so a tier-2 video stops being re-polled
    after 7 days while a tier-0 video keeps going for 30.
    """
    if order not in QUEUE_ORDERS:
        raise ValueError(f"unknown queue order {order!r}; "
                         f"expected one of {', '.join(QUEUE_ORDERS)}")
    direction = QUEUE_ORDERS[order]
    growth = cfg['limits']['recomment_growth_ratio']
    tracking = cfg['schedule']['comment_tracking_days']

    allowed = collect_tiers(cfg)
    clauses, params = [], []
    for tier in allowed:
        days = _per_tier(tracking, tier, 7)
        clauses.append("(COALESCE(c.tier, 0) = ? AND v.published_at >= ?)")
        params.extend([tier, _iso_days_ago(days)])
    tracking_window = " OR ".join(clauses) if clauses else "0"

    tier_sql_raw, tier_params = _tier_filter(cfg)
    tier_sql = tier_sql_raw.replace('COALESCE(tier, 0)', 'COALESCE(c.tier, 0)')
    sql = f"""
        WITH latest AS (
            SELECT video_id, comment_count,
                   ROW_NUMBER() OVER (PARTITION BY video_id
                                      ORDER BY observed_at DESC) AS rn
              FROM video_snapshots
        )
        SELECT v.video_id, v.channel_id, v.comments_state,
               v.comment_pages_fetched, v.comment_cursor, v.last_comment_count,
               l.comment_count AS current_count, v.published_at,
               COALESCE(c.tier, 0) AS tier
          FROM videos v
          LEFT JOIN channels c ON c.channel_id = v.channel_id
          LEFT JOIN latest l ON l.video_id = v.video_id AND l.rn = 1
         WHERE {tier_sql}
           AND (v.comments_state = 'pending'
            OR (v.comments_state = 'done'
                AND ({tracking_window})
                AND l.comment_count IS NOT NULL
                AND l.comment_count > COALESCE(v.last_comment_count, 0) * ?))
         ORDER BY COALESCE(c.tier, 0) ASC,
                  v.published_at {direction}
    """
    params.append(growth)
    return con.execute(sql, list(tier_params) + params).fetchall()


def _flatten_thread(item, video_id, channel_id) -> List[Dict]:
    """
    Map one commentThreads item to our comments schema.

    Our table stores the display name directly (author_name) and the plain
    text (text); there is no salted-hash column, and 693k existing rows
    already carry names, so the ytmon privacy indirection is not ported.
    """
    rows = []
    now = utcnow()
    top = item['snippet']['topLevelComment']
    replies = item.get('replies', {}).get('comments', [])

    for comment, parent in [(top, None)] + [(rc, top['id']) for rc in replies]:
        s = comment['snippet']
        rows.append(dict(
            comment_id=comment['id'],
            video_id=video_id,
            parent_id=parent,
            author_name=s.get('authorDisplayName'),
            author_channel_id=(s.get('authorChannelId') or {}).get('value'),
            text=s.get('textOriginal') or s.get('textDisplay'),
            like_count=_int(s.get('likeCount')),
            reply_count=_int(item['snippet'].get('totalReplyCount')) if parent is None else 0,
            published_at=s.get('publishedAt'),
            updated_at=s.get('updatedAt'),
            collected_at=now,
        ))
    return rows


def _fetch_replies(client, budget, parent_id, video_id, channel_id, cfg) -> List[Dict]:
    """Pull replies beyond the handful commentThreads returns inline."""
    out, token, pages = [], None, 0
    cap = cfg['limits']['max_reply_pages_per_comment']
    now = utcnow()

    while budget.ok() and pages < cap:
        try:
            page = client.comment_replies(parent_id, page_token=token)
        except (CommentsDisabled, ItemUnavailable, QuotaExhausted, APIError):
            break
        pages += 1
        for c in page.get('items', []):
            s = c['snippet']
            out.append(dict(
                comment_id=c['id'], video_id=video_id, parent_id=parent_id,
                author_name=s.get('authorDisplayName'),
                author_channel_id=(s.get('authorChannelId') or {}).get('value'),
                text=s.get('textOriginal') or s.get('textDisplay'),
                like_count=_int(s.get('likeCount')), reply_count=0,
                published_at=s.get('publishedAt'), updated_at=s.get('updatedAt'),
                collected_at=now,
            ))
        token = page.get('nextPageToken')
        if not token:
            break
    return out


def expire_stale_pending(con, cfg: dict) -> int:
    """
    Retire pending videos that aged out of their tier's tracking window.

    A video only stays worth harvesting while its conversation is live. Once
    it is older than its tier's `comment_tracking_days` it will never be
    reached -- newer videos outrank it forever -- so leaving it `pending`
    overstates the queue and hides how much was actually covered. Marking it
    `expired` makes the miss countable.
    """
    tracking = cfg['schedule']['comment_tracking_days']
    total = 0
    for tier in collect_tiers(cfg):
        days = _per_tier(tracking, tier, 7)
        cur = con.execute(f"""
            UPDATE videos
               SET comments_state = '{COMMENT_STATE_EXPIRED}'
             WHERE comments_state = 'pending'
               AND published_at < ?
               AND video_id IN (
                   SELECT v.video_id FROM videos v
                     LEFT JOIN channels c ON c.channel_id = v.channel_id
                    WHERE COALESCE(c.tier, 0) = ?)
        """, (_iso_days_ago(days), tier))
        total += cur.rowcount
    con.commit()
    return total


# Terminal states that say nothing about coverage: the video could not be
# collected (comments off, video gone) or was parked by decision. Counting
# them as aged out would charge the pipeline for misses it could not avoid.
_UNCOLLECTABLE = ('disabled', 'unavailable', COMMENT_STATE_DEFERRED)


def comment_coverage(con, cfg: dict, tier: int = 0) -> dict:
    """
    Per-tier comment coverage, measured on videos that have left the window.

    The figure this replaces (coverage_within_window) counted only videos
    published inside the tracking window. A video is expired only once it
    ages *out* of that window, so its expired count was always 0 and its
    coverage always 1.0, however many videos were missed.

    Coverage can only be judged once a video's chance has passed, so the share
    here is taken over videos older than the tier's comment_tracking_days:

      discovered      every video known for the tier
      in_window       published within the tier's tracking window
      collected       at least one completed comment fetch: state 'done', or
                      comment pages fetched (a pending video part-way through,
                      or one later found unavailable)
      aged_out        past the window with no completed fetch, excluding
                      disabled / unavailable / deferred videos
      aged_out_collected_share
                      collected / (collected + aged_out) over videos past the
                      window; None while no video has left the window
    """
    days = _per_tier(cfg['schedule']['comment_tracking_days'], tier, 7)
    uncollectable = ', '.join(f"'{s}'" for s in _UNCOLLECTABLE)
    collected = ("(v.comments_state = 'done' "
                 "OR COALESCE(v.comment_pages_fetched, 0) > 0)")
    row = con.execute(f"""
        SELECT
          COUNT(*),
          SUM(v.published_at >= :cutoff),
          SUM({collected}),
          SUM(v.published_at < :cutoff AND {collected}),
          SUM(v.published_at < :cutoff AND NOT {collected}
              AND COALESCE(v.comments_state, '') NOT IN ({uncollectable}))
          FROM videos v
          LEFT JOIN channels c ON c.channel_id = v.channel_id
         WHERE COALESCE(c.tier, 0) = :tier
    """, {'tier': tier, 'cutoff': _iso_days_ago(days)}).fetchone()
    discovered, in_window, n_collected, collected_past, aged_out = (
        (x or 0) for x in row)
    settled = collected_past + aged_out
    return {
        'tier': tier, 'window_days': days,
        'discovered': discovered, 'in_window': in_window,
        'collected': n_collected, 'collected_past_window': collected_past,
        'aged_out': aged_out,
        'aged_out_collected_share':
            round(collected_past / settled, 4) if settled else None,
    }


def _coverage_note(covs: List[dict]) -> str:
    return "; ".join(
        f"t{c['tier']} discovered={c['discovered']} in_window={c['in_window']} "
        f"collected={c['collected']} aged_out={c['aged_out']} "
        f"aged_out_collected_share={c['aged_out_collected_share']}"
        for c in covs)


def harvest_comments(con, client, cfg: dict, run_id: str,
                     stage_name: str = 'harvest_comments',
                     queue_order: str = 'newest_first') -> dict:
    """
    Pull comment threads, resuming mid-video where a previous run stopped.

    stage_name is the run_log stage; the end-of-day sweep logs as
    sweep_comments so the healthcheck can tell it from the daily stage.
    queue_order is passed to _comment_queue.

    A QuotaExhausted refusal ends the stage: the video keeps its cursor and
    stays pending, and no further video is tried. (Until 2026-12-01 the loop
    moved on to the next video, so a key spent outside the governor cost one
    403 per queued video.)

    The page cap is per tier: tier 0 gets 50 pages (5,000 comments), tier 2
    gets 3. A video that hits its cap is marked done with its cursor kept, so
    it is a deliberate sample rather than an unfinished job.
    """
    started = utcnow()
    budget = Budget(client.governor, cfg['quota']['share_comments'], floor=1)
    order = cfg['limits']['comment_order']
    fetch_replies = bool(cfg['limits']['fetch_full_replies'])
    page_caps = cfg['limits']['max_comment_pages_per_video']

    # Retire what can no longer be reached before measuring the queue, so the
    # queue length means "work still worth doing" rather than "work ever due".
    expired = expire_stale_pending(con, cfg)

    queue = _comment_queue(con, cfg, order=queue_order)
    n_comments, n_videos = 0, 0
    quota_refused = False

    for row in queue:
        if not budget.ok():
            break
        vid = row['video_id']
        tier = row['tier']
        max_pages = _per_tier(page_caps, tier, 3)

        # Resume mid-video if a previous run stopped on budget.
        token = row['comment_cursor']
        pages_done = row['comment_pages_fetched'] or 0
        if row['comments_state'] == 'done':
            # Re-poll from the top: new comments arrive at the front.
            token, pages_done = None, 0

        pages_this_video = 0
        state = 'done'

        try:
            while budget.ok() and pages_this_video < max_pages:
                page = client.comment_threads(vid, page_token=token, order=order)
                pages_this_video += 1
                pages_done += 1

                rows = []
                for item in page.get('items', []):
                    rows += _flatten_thread(item, vid, row['channel_id'])
                    if fetch_replies:
                        total = item['snippet'].get('totalReplyCount') or 0
                        inline = len(item.get('replies', {}).get('comments', []))
                        if total > inline and budget.ok():
                            rows += _fetch_replies(
                                client, budget,
                                item['snippet']['topLevelComment']['id'],
                                vid, row['channel_id'], cfg)

                # Counts new rows only: a comment seen again is not an item.
                n_comments += insert_ignore(con, 'comments', rows)

                token = page.get('nextPageToken')
                if not token:
                    break

            if token and pages_this_video >= max_pages:
                state = 'done'      # page cap reached: a sample, cursor kept
            elif token:
                state = 'pending'   # budget ran out mid-video: resume here
        except CommentsDisabled:
            state, token = 'disabled', None
        except ItemUnavailable:
            state, token = 'unavailable', None
        except QuotaExhausted as e:
            state = 'pending'
            quota_refused = True
            logger.warning(f"{stage_name}: quota refused at {vid}, stopping: {e}")
        except APIError as e:
            logger.warning(f"commentThreads failed for {vid}: {e}")
            state = 'pending'

        con.execute("""
            UPDATE videos
               SET comments_state = ?, comment_cursor = ?,
                   comment_pages_fetched = ?,
                   last_comment_count = COALESCE(?, last_comment_count)
             WHERE video_id = ?
        """, (state, token, pages_done, row['current_count'], vid))
        con.commit()
        n_videos += 1
        if quota_refused:
            break

    covs = [comment_coverage(con, cfg, tier=t) for t in collect_tiers(cfg)]
    log_run(con, run_id, stage_name, started, budget, n_comments,
            f"{n_videos}/{len(queue)} videos, {expired} expired, "
            f"{_coverage_note(covs)} due={len(queue)}")
    return {'queued': len(queue), 'videos_done': n_videos,
            'comments': n_comments, 'expired': expired,
            'coverage': {f"tier{c['tier']}": c for c in covs},
            'units': budget.used, 'calls': budget.calls}


# ---------------------------------------------------------------------------
# orchestration
# ---------------------------------------------------------------------------

STAGES = {
    'channels': resolve_channels,
    'discovery': discover_uploads,
    'videos': refresh_videos,
    'comments': harvest_comments,
}

DEFAULT_STAGES = ('channels', 'discovery', 'videos', 'comments')


def run(con, client, cfg: dict, stages=DEFAULT_STAGES) -> dict:
    """Run the stages in order and return a report dict (one JSON log line)."""
    run_id = uuid.uuid4().hex[:12]
    report = {
        'run_id': run_id,
        'started_at': utcnow(),
        'quota_before': client.governor.spent_today(),
        'stages': {},
    }

    for name in stages:
        if name not in STAGES:
            raise ValueError(f"unknown stage {name!r}; "
                             f"expected one of {', '.join(STAGES)}")
        logger.info(f"stage {name} starting")
        report['stages'][name] = STAGES[name](con, client, cfg, run_id)
        logger.info(f"stage {name}: {report['stages'][name]}")

    report['quota_after'] = client.governor.spent_today()
    report['units_spent'] = report['quota_after'] - report['quota_before']
    report['finished_at'] = utcnow()
    return report


# ---------------------------------------------------------------------------
# end-of-day sweep
# ---------------------------------------------------------------------------

SWEEP_STAGE = 'sweep_comments'


def in_sweep_window(sweep_cfg: dict, when: datetime) -> bool:
    """
    Whether `when` falls inside sweep.start_window_pacific, read in Pacific
    local time. Both ends are whole minutes and inclusive: ["22:15", "22:59"]
    admits 22:15:00 to 22:59:59.
    """
    start, end = sweep_cfg['start_window_pacific']
    hhmm = when.astimezone(PACIFIC).strftime('%H:%M')
    return start <= hhmm <= end


def run_sweep(con, client, cfg: dict) -> dict:
    """
    Spend what is left of the Pacific day on tier 0 comments, oldest first.

    The caller builds the governor with sweep.budget as the day's budget and
    the stop rule; here the comment stage gets the whole remainder (share
    1.0), is restricted to sweep.max_tier, and logs as sweep_comments.
    Returns a report shaped like run()'s, with mode 'sweep'.
    """
    sweep = cfg['sweep']
    scfg = copy.deepcopy(cfg)
    scfg['quota']['share_comments'] = 1.0
    scfg.setdefault('limits', {})['max_tier'] = int(sweep['max_tier'])

    run_id = uuid.uuid4().hex[:12]
    report = {
        'run_id': run_id,
        'mode': 'sweep',
        'started_at': utcnow(),
        'quota_before': client.governor.spent_today(),
        'stages': {},
    }
    logger.info(f"stage {SWEEP_STAGE} starting")
    report['stages'][SWEEP_STAGE] = harvest_comments(
        con, client, scfg, run_id, stage_name=SWEEP_STAGE,
        queue_order=sweep.get('comment_queue_order', 'oldest_first'))
    logger.info(f"stage {SWEEP_STAGE}: {report['stages'][SWEEP_STAGE]}")

    stop = getattr(client.governor, 'stop_reason', lambda: None)()
    if stop:
        report['stopped_by'] = stop
    report['quota_after'] = client.governor.spent_today()
    report['units_spent'] = report['quota_after'] - report['quota_before']
    report['finished_at'] = utcnow()
    return report
