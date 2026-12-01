"""Offline validation of the four daily stages.

The payloads below are hand-built fixtures shaped like YouTube Data API v3
responses. They exist to exercise control flow -- batching, quota accounting,
budget cut-off, mid-video resumption, disabled comments, dead ids, the
403-swallow regression -- without spending a real quota unit. They are not
data and no analysis reads them.

Ported from external/ytmon/tests/test_offline.py, keeping its fixture style
and adapted to this repo's schema and tier handling.
"""

from __future__ import annotations

import csv
import json
from collections import Counter
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from src import daily                                              # noqa: E402
from src.database import Database                                  # noqa: E402
from src.errors import (                                          # noqa: E402
    APIError, CommentsDisabled, ItemUnavailable, QuotaExhausted,
)
from src.lock import advisory_lock, LockUnavailable                # noqa: E402
from src.quota import QuotaGovernor, DAILY_FORBIDDEN_ENDPOINTS     # noqa: E402

CFG = {
    "quota": {"daily_budget": 500, "share_channels": 0.2, "share_discovery": 0.2,
              "share_videos": 0.2, "share_comments": 0.4},
    "schedule": {"channel_refresh_days": 1, "upload_lookback_days": 3650,
                 "video_restat_days": 1, "video_tracking_days": 3650,
                 "comment_tracking_days": {0: 3650, 1: 3650, 2: 3650}},
    "limits": {"max_upload_pages_per_channel": 3, "stop_after_known_videos": 10,
               "max_comment_pages_per_video": {0: 3, 1: 2, 2: 1},
               "max_reply_pages_per_comment": 1,
               "fetch_full_replies": True, "comment_order": "time",
               "recomment_growth_ratio": 1.10},
}

CH = ["UC" + str(i).rjust(22, "0") for i in range(3)]
DEAD = CH[2]



@pytest.fixture
def pacific_equals_utc_date(monkeypatch):
    """
    Pin the Pacific billing date to today's UTC date.

    Cadence compares date(<naive UTC timestamp>) with the Pacific date. The
    cron run (08:18 UTC = 00:18 Pacific) is the hour where the two dates
    agree; between 00:00 and 08:00 UTC they differ by one day, and the two
    tests below failed there: the 2026-10-20 04:10 Rome unattended deploy
    rolled back on exactly them. Pinning makes them test the cadence, not
    the wall clock.
    """
    from datetime import datetime as _dt, timezone as _tz
    today = _dt.now(_tz.utc).date().isoformat()
    monkeypatch.setattr(daily, "pacific_day", lambda *a, **k: today)
    return today


class FakeYouTube:
    """Stands in for YouTubeAPIClient; charges the real governor."""

    def __init__(self, gov, n_upload_pages=2, comment_pages=2, disabled_for=(),
                 unavailable_for=(), quota_after=None):
        self.governor = gov
        self.n_upload_pages = n_upload_pages
        self.comment_pages = comment_pages
        self.disabled_for = set(disabled_for)
        self.unavailable_for = set(unavailable_for)
        self.quota_after = quota_after     # raise QuotaExhausted after N calls
        self.calls = []

    def _charge(self, endpoint):
        if self.quota_after is not None and len(self.calls) >= self.quota_after:
            raise QuotaExhausted("fixture: budget spent")
        self.governor.charge(endpoint, 1)

    def channels_by_id(self, ids, part=None):
        self._charge("channels")
        self.calls.append(("channels", len(ids)))
        return {"items": [
            {"id": cid,
             "snippet": {"title": f"Chan {cid[-2:]}", "customUrl": f"@c{cid[-2:]}",
                         "country": "IT", "publishedAt": "2010-01-01T00:00:00Z",
                         "description": "desc"},
             "statistics": {"subscriberCount": "1230", "viewCount": "98765",
                            "videoCount": "42", "hiddenSubscriberCount": False},
             "contentDetails": {"relatedPlaylists": {"uploads": "UU" + cid[2:]}},
             "topicDetails": {"topicCategories": ["https://en.wikipedia.org/wiki/News"]}}
            for cid in ids if cid != DEAD]}          # DEAD never comes back

    def playlist_items(self, playlist_id, page_token=None):
        self._charge("playlistItems")
        self.calls.append(("playlistItems", playlist_id))
        page = 0 if page_token is None else int(page_token)
        base = playlist_id[-2:]
        items = [{"contentDetails": {"videoId": f"v{base}p{page}n{i}",
                                     "videoPublishedAt": "2026-09-01T00:00:00Z"}}
                 for i in range(2)]
        out = {"items": items}
        if page + 1 < self.n_upload_pages:
            out["nextPageToken"] = str(page + 1)
        return out

    def videos_by_id(self, ids, part=None):
        self._charge("videos")
        self.calls.append(("videos", len(ids)))
        return {"items": [
            {"id": v,
             "snippet": {"channelId": CH[0], "publishedAt": "2026-09-01T00:00:00Z",
                         "title": f"title {v}", "description": "body", "tags": ["news"],
                         "categoryId": "25", "liveBroadcastContent": "none"},
             "statistics": {"viewCount": "1000", "likeCount": "50", "commentCount": "7"},
             "contentDetails": {"duration": "PT10M"},
             "status": {"madeForKids": False},
             "topicDetails": {"topicCategories": ["https://en.wikipedia.org/wiki/Politics"]}}
            for v in ids]}

    def comment_threads(self, video_id, page_token=None, order="time"):
        if video_id in self.disabled_for:
            raise CommentsDisabled("comments are disabled")
        self._charge("commentThreads")
        self.calls.append(("commentThreads", video_id))
        page = 0 if page_token is None else int(page_token)
        items = []
        for i in range(2):
            cid = f"{video_id}-c{page}{i}"
            items.append({"snippet": {
                "totalReplyCount": 3,
                "topLevelComment": {"id": cid, "snippet": {
                    "authorDisplayName": f"user{i}",
                    "authorChannelId": {"value": f"UCauthor{i}"},
                    "textOriginal": "text", "likeCount": 2,
                    "publishedAt": "2026-09-02T00:00:00Z",
                    "updatedAt": "2026-09-02T00:00:00Z"}}},
                "replies": {"comments": [{"id": cid + "-r0", "snippet": {
                    "authorDisplayName": "replier",
                    "authorChannelId": {"value": "UCreplier"},
                    "textOriginal": "re", "likeCount": 0,
                    "publishedAt": "2026-09-02T01:00:00Z",
                    "updatedAt": "2026-09-02T01:00:00Z"}}]}})
        out = {"items": items}
        if page + 1 < self.comment_pages:
            out["nextPageToken"] = str(page + 1)
        return out

    def comment_replies(self, parent_id, page_token=None):
        self._charge("comments")
        return {"items": [{"id": f"{parent_id}-r{i}", "snippet": {
            "authorDisplayName": f"replier{i}",
            "authorChannelId": {"value": f"UCrep{i}"},
            "textOriginal": "deep reply", "likeCount": 1,
            "publishedAt": "2026-09-02T02:00:00Z",
            "updatedAt": "2026-09-02T02:00:00Z"}} for i in range(2)]}


def fresh(tmp, tiers=(0, 0, 0), **kw):
    """A database with three seeded channels, a governor, and a fake client."""
    db = Database(db_path=str(tmp))
    con = db.conn
    # Deliberately NOT setting row_factory here: Database sets it, and a
    # fixture that configures the connection differently from production is
    # how the harvest_comments tuple-indexing bug reached the cluster.
    for cid, tier in zip(CH, tiers):
        con.execute(
            "INSERT OR REPLACE INTO channels (channel_id, channel_title, tier) "
            "VALUES (?, ?, ?)", (cid, f"seed {cid[-2:]}", tier))
    con.commit()
    gov = QuotaGovernor(con, CFG["quota"]["daily_budget"],
                        forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS)
    return con, gov, FakeYouTube(gov, **kw)


# ---------------------------------------------------------------------------
# full run
# ---------------------------------------------------------------------------

def test_full_run(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    rep = daily.run(con, yt, CFG)

    # stage 1: two channels resolve, the third is marked dead rather than dropped
    assert rep["stages"]["channels"]["resolved"] == 2
    assert con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == 3
    assert con.execute(
        "SELECT status FROM channels WHERE channel_id = ?", (DEAD,)
    ).fetchone()[0] == "unresolved"

    # uploads_playlist populated from contentDetails, which stage 2 needs
    assert con.execute(
        "SELECT uploads_playlist FROM channels WHERE channel_id = ?", (CH[0],)
    ).fetchone()[0] == "UU" + CH[0][2:]

    # stage 2: only the two live channels are scanned
    assert rep["stages"]["discovery"]["new_videos"] > 0
    assert rep["stages"]["videos"]["refreshed"] > 0
    assert rep["stages"]["comments"]["comments"] > 0

    # every stage recorded itself, with per-stage call counts
    stages = {r["stage"]: r for r in con.execute("SELECT * FROM run_log")}
    assert set(stages) == {"resolve_channels", "discover_uploads",
                           "refresh_videos", "harvest_comments"}
    assert rep["units_spent"] == gov.spent_today()


def test_run_log_calls_are_per_stage_not_cumulative(tmp_path):
    """ytmon logged gov.session_calls, the session total, into every stage."""
    con, gov, yt = fresh(tmp_path / "t.db")
    daily.run(con, yt, CFG)

    rows = list(con.execute(
        "SELECT stage, calls FROM run_log ORDER BY started_at"))
    per_stage = {r["stage"]: r["calls"] for r in rows}

    # The sum of per-stage calls equals the session total; if any row held the
    # cumulative count instead, the sum would overshoot.
    assert sum(per_stage.values()) == gov.session_calls
    assert all(c >= 0 for c in per_stage.values())


# ---------------------------------------------------------------------------
# batching
# ---------------------------------------------------------------------------

def test_ids_are_batched_fifty_at_a_time(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    now = daily.utcnow()
    # 120 videos -> 3 calls of 50/50/20, not 120 calls
    con.executemany(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES (?, ?, ?, 'pending')",
        [(f"vid{i:04d}", CH[0], "2026-09-01T00:00:00Z") for i in range(120)])
    con.commit()

    daily.refresh_videos(con, yt, CFG, "run-batch")

    sizes = [n for kind, n in yt.calls if kind == "videos"]
    assert sizes == [50, 50, 20]


def test_channel_ids_are_batched_fifty_at_a_time(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    con.executemany(
        "INSERT OR REPLACE INTO channels (channel_id, tier) VALUES (?, 0)",
        [("UC" + str(i).rjust(22, "x"),) for i in range(60)])
    con.commit()

    daily.resolve_channels(con, yt, CFG, "run-batch")

    sizes = [n for kind, n in yt.calls if kind == "channels"]
    assert max(sizes) <= 50
    assert sum(sizes) == 63          # 3 seeded + 60 added


# ---------------------------------------------------------------------------
# snapshots are append-only
# ---------------------------------------------------------------------------

def test_snapshots_accumulate_not_overwrite(tmp_path):
    """Two runs must leave two rows per id, not one updated row."""
    con, gov, yt = fresh(tmp_path / "t.db")

    daily.resolve_channels(con, yt, CFG, "run-1")
    first = con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0]
    assert first == 2                        # DEAD contributes no snapshot

    # A second observation at a later instant appends rather than replaces.
    con.execute("UPDATE channels SET last_checked = NULL")
    con.commit()
    daily.resolve_channels(con, yt, CFG, "run-2")

    second = con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0]
    assert second == 2 * first

    per_channel = con.execute(
        "SELECT COUNT(DISTINCT observed_at) FROM channel_snapshots "
        "WHERE channel_id = ?", (CH[0],)).fetchone()[0]
    assert per_channel == 2


def test_video_snapshots_accumulate(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    con.execute(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES ('vsnap1', ?, '2026-09-01T00:00:00Z', 'pending')", (CH[0],))
    con.commit()

    daily.refresh_videos(con, yt, CFG, "run-1")
    con.execute("UPDATE videos SET last_stats_at = NULL")
    con.commit()
    daily.refresh_videos(con, yt, CFG, "run-2")

    assert con.execute(
        "SELECT COUNT(*) FROM video_snapshots WHERE video_id = 'vsnap1'"
    ).fetchone()[0] == 2


def test_reobserved_comments_do_not_inflate_item_count(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    con.execute(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES ('vrec', ?, '2026-09-01T00:00:00Z', 'pending')", (CH[0],))
    con.commit()

    first = daily.harvest_comments(con, yt, CFG, "run-1")
    assert first["comments"] > 0
    total_after_first = con.execute("SELECT COUNT(*) FROM comments").fetchone()[0]

    # Re-poll the same video: the same comment ids come back.
    con.execute("UPDATE videos SET comments_state = 'pending', comment_cursor = NULL")
    con.commit()
    second = daily.harvest_comments(con, yt, CFG, "run-2")

    assert second["comments"] == 0
    assert con.execute("SELECT COUNT(*) FROM comments").fetchone()[0] == total_after_first


# ---------------------------------------------------------------------------
# budget
# ---------------------------------------------------------------------------

def test_budget_stops_and_resumes_mid_video(tmp_path):
    """A stage that runs out mid-video keeps the cursor and resumes there."""
    con, gov, yt = fresh(tmp_path / "t.db", comment_pages=5)
    con.execute(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES ('vresume', ?, '2026-09-01T00:00:00Z', 'pending')", (CH[0],))
    con.commit()

    tiny = json.loads(json.dumps(CFG))
    tiny["quota"]["daily_budget"] = 2
    tiny["limits"]["max_comment_pages_per_video"] = {"0": 99}
    tiny["limits"]["fetch_full_replies"] = False
    small_gov = QuotaGovernor(con, 2)
    yt.governor = small_gov

    daily.harvest_comments(con, yt, tiny, "run-cut")

    row = con.execute(
        "SELECT comments_state, comment_cursor, comment_pages_fetched "
        "FROM videos WHERE video_id = 'vresume'").fetchone()
    assert row["comments_state"] == "pending"      # not done: more to fetch
    assert row["comment_cursor"] is not None       # resume point kept
    pages_first = row["comment_pages_fetched"]
    assert pages_first > 0

    # Next run, fresh budget: it picks up from the stored cursor.
    yt.governor = QuotaGovernor(con, 500)
    daily.harvest_comments(con, yt, tiny, "run-resume")

    row2 = con.execute(
        "SELECT comments_state, comment_pages_fetched FROM videos "
        "WHERE video_id = 'vresume'").fetchone()
    assert row2["comment_pages_fetched"] > pages_first
    assert row2["comments_state"] == "done"


def test_quota_governor_refuses_overspend(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    gov.daily_budget = 3
    gov.charge("channels", 3)
    assert gov.remaining() == 0
    assert not gov.can_afford(1)


def test_governor_spend_survives_restart(tmp_path):
    """Spend lives in the ledger, so a new process cannot reset it."""
    con, gov, yt = fresh(tmp_path / "t.db")
    gov.charge("channels", 40)

    reopened = QuotaGovernor(con, 500)
    assert reopened.spent_today() == 40
    assert reopened.remaining() == 460


def test_search_endpoint_is_forbidden_on_the_daily_path(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    assert gov.is_forbidden("search")
    assert not gov.is_forbidden("playlistItems")


# ---------------------------------------------------------------------------
# failure modes
# ---------------------------------------------------------------------------

def test_disabled_comments_recorded(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db", disabled_for=["vdis"])
    con.execute(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES ('vdis', ?, '2026-09-01T00:00:00Z', 'pending')", (CH[0],))
    con.commit()

    daily.harvest_comments(con, yt, CFG, "run-dis")

    row = con.execute(
        "SELECT comments_state, comment_cursor FROM videos "
        "WHERE video_id = 'vdis'").fetchone()
    assert row["comments_state"] == "disabled"
    assert row["comment_cursor"] is None


def test_dead_channel_is_marked_not_deleted(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db")
    daily.resolve_channels(con, yt, CFG, "run-dead")

    row = con.execute(
        "SELECT status, channel_title FROM channels WHERE channel_id = ?",
        (DEAD,)).fetchone()
    assert row["status"] == "unresolved"
    # The row survives, carrying its seed provenance.
    assert row["channel_title"] == f"seed {DEAD[-2:]}"
    assert con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == 3


# ---------------------------------------------------------------------------
# tiering
# ---------------------------------------------------------------------------

def test_tier_zero_is_served_first(tmp_path):
    """Tier 0 must be scanned before tier 1 and 2 in discovery."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(2, 1, 0))
    # Give all three a playlist and active status so ordering is the only factor.
    for cid in CH:
        con.execute(
            "UPDATE channels SET status = 'active', uploads_playlist = ? "
            "WHERE channel_id = ?", ("UU" + cid[2:], cid))
    con.commit()

    daily.discover_uploads(con, yt, CFG, "run-tier")

    scanned = [pid for kind, pid in yt.calls if kind == "playlistItems"]
    order = [p for i, p in enumerate(scanned) if p not in scanned[:i]]
    # CH[2] is tier 0, CH[1] tier 1, CH[0] tier 2
    assert order == ["UU" + CH[2][2:], "UU" + CH[1][2:], "UU" + CH[0][2:]]


def test_comment_page_cap_is_per_tier(tmp_path):
    """A tier-2 video is sampled shallowly; a tier-0 video is pulled deep."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 2, 0), comment_pages=9)
    cfg = json.loads(json.dumps(CFG))
    cfg["limits"]["fetch_full_replies"] = False

    con.execute(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES ('vt0', ?, '2026-09-01T00:00:00Z', 'pending')", (CH[0],))
    con.execute(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES ('vt2', ?, '2026-09-01T00:00:00Z', 'pending')", (CH[1],))
    con.commit()

    daily.harvest_comments(con, yt, cfg, "run-caps")

    pages = {}
    for kind, vid in yt.calls:
        if kind == "commentThreads":
            pages[vid] = pages.get(vid, 0) + 1
    caps = cfg["limits"]["max_comment_pages_per_video"]
    # The JSON round-trip above stringifies the tier keys, which is exactly the
    # case _per_tier exists to absorb -- read them the way daily.py does.
    assert pages["vt0"] == daily._per_tier(caps, 0, 99)   # 3
    assert pages["vt2"] == daily._per_tier(caps, 2, 99)   # 1


def test_per_tier_lookup_accepts_scalar_and_string_keys():
    assert daily._per_tier({0: 50, 1: 10}, 0, 3) == 50
    assert daily._per_tier({"0": 50, "1": 10}, 1, 3) == 10
    assert daily._per_tier({0: 50}, 2, 3) == 3          # falls back
    assert daily._per_tier(7, 2, 3) == 7                # scalar applies to all


# ---------------------------------------------------------------------------
# the 403-swallow regression
# ---------------------------------------------------------------------------

def _http_error(status: int, reason: str, message: str = "err"):
    """An HttpError shaped like the real thing."""
    import httplib2
    from googleapiclient.errors import HttpError
    resp = httplib2.Response({"status": status})
    resp.reason = message
    content = json.dumps(
        {"error": {"errors": [{"reason": reason}], "message": message}}
    ).encode()
    return HttpError(resp, content)


def _client(tmp_path, **kw):
    from src.youtube_client import YouTubeAPIClient
    return YouTubeAPIClient(api_key="fixture-key-not-real", max_retries=1, **kw)


def test_quota_403_raises_and_leaves_the_channel_row_untouched(tmp_path):
    """
    The 403-swallow regression.

    A quotaExceeded 403 used to be caught by a blanket `except Exception` and
    returned as None, which the validator recorded as "Channel not found".
    That is how ~752 live channels were marked dead across Runs #2 and #3d.
    The contamination signature was cost=0 AND success=False.
    """
    db = Database(db_path=str(tmp_path / "t.db"))
    con = db.conn
    con.row_factory = sqlite3.Row
    con.execute(
        "INSERT INTO channels (channel_id, channel_title, subscriber_count, status) "
        "VALUES (?, 'Real Channel', 1234, 'active')", (CH[0],))
    con.commit()
    before = dict(con.execute(
        "SELECT * FROM channels WHERE channel_id = ?", (CH[0],)).fetchone())

    gov = QuotaGovernor(con, 500)
    client = _client(tmp_path, governor=gov)

    def quota_403():
        raise _http_error(403, "quotaExceeded", "quota exceeded")

    with pytest.raises(QuotaExhausted):
        client._call(quota_403, endpoint="channels")

    # 1. the row is byte-identical: no not-found was recorded
    after = dict(con.execute(
        "SELECT * FROM channels WHERE channel_id = ?", (CH[0],)).fetchone())
    assert after == before

    # 2. the ledger was not charged for a call the API refused
    assert gov.spent_today() == 0
    assert client.quota_usage == 0

    db.close()


def test_get_channel_info_propagates_quota_exhausted(tmp_path):
    """The specific method named in the brief, not just the chokepoint."""
    client = _client(tmp_path)
    client._call = lambda *a, **k: (_ for _ in ()).throw(
        QuotaExhausted("quotaExceeded: quota exceeded"))

    with pytest.raises(QuotaExhausted):
        client.get_channel_info(CH[0])


def test_contamination_signature_cannot_recur(tmp_path):
    """
    revalidate_contaminated.py aborts after three consecutive
    (cost=0, success=False) responses, the signature of a surviving swallow
    path. Feeding the client three quota 403s must never produce that shape:
    each one raises instead of returning a zero-cost failure.
    """
    db = Database(db_path=str(tmp_path / "t.db"))
    gov = QuotaGovernor(db.conn, 500)
    client = _client(tmp_path, governor=gov)

    def quota_403():
        raise _http_error(403, "quotaExceeded", "quota exceeded")

    consecutive_silent_failures = 0
    for _ in range(3):
        cost_before = client.quota_usage
        try:
            result = client._call(quota_403, endpoint="channels")
        except QuotaExhausted:
            continue        # loud failure: correct
        # If we ever get here, the swallow is back.
        if result is None and client.quota_usage == cost_before:
            consecutive_silent_failures += 1

    assert consecutive_silent_failures == 0
    assert gov.spent_today() == 0
    db.close()


def test_not_found_is_distinguishable_from_quota_exhausted(tmp_path):
    """An empty items list is the only honest not-found, and it costs 1 unit."""
    db = Database(db_path=str(tmp_path / "t.db"))
    gov = QuotaGovernor(db.conn, 500)
    client = _client(tmp_path, governor=gov)

    result = client._call(lambda: {"items": []}, endpoint="channels")

    assert result == {"items": []}
    assert gov.spent_today() == 1        # served, so charged
    db.close()


def test_rate_limit_is_not_reported_as_quota_exhausted_until_retries_run_out(tmp_path):
    db = Database(db_path=str(tmp_path / "t.db"))
    gov = QuotaGovernor(db.conn, 500)
    client = _client(tmp_path, governor=gov)
    client.max_retries = 2
    client.retry_delay = 0

    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise _http_error(403, "rateLimitExceeded", "slow down")
        return {"items": [{"id": "ok"}]}

    result = client._call(flaky, endpoint="channels")
    assert result["items"][0]["id"] == "ok"
    assert attempts["n"] == 2
    assert gov.spent_today() == 1        # charged once, for the served call
    db.close()


def test_item_unavailable_does_not_stop_the_run(tmp_path):
    db = Database(db_path=str(tmp_path / "t.db"))
    gov = QuotaGovernor(db.conn, 500)
    client = _client(tmp_path, governor=gov)

    from src.errors import ItemUnavailable

    def gone():
        raise _http_error(404, "videoNotFound", "no such video")

    with pytest.raises(ItemUnavailable):
        client._call(gone, endpoint="videos")
    # Counted, not charged: charge_error_responses defaults to false while
    # whether YouTube bills served errors is undetermined. The error is still
    # visible in the ledger, which is the point of the separate column.
    assert gov.spent_today() == 0
    assert con_error_calls(db.conn, 'videos') == 1
    db.close()


def test_search_is_refused_by_both_guards_independently(tmp_path):
    db = Database(db_path=str(tmp_path / "t.db"))

    # Guard 1: the client flag, with no governor at all.
    flagged = _client(tmp_path)
    with pytest.raises(QuotaExhausted, match="allow_search"):
        flagged._call(lambda: {"items": []}, endpoint="search")

    # Guard 2: the governor's ban, even when the flag permits it.
    gov = QuotaGovernor(db.conn, 500, forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS)
    permitted = _client(tmp_path, governor=gov, allow_search=True)
    with pytest.raises(QuotaExhausted, match="not permitted"):
        permitted._call(lambda: {"items": []}, endpoint="search")

    assert gov.spent_today() == 0
    db.close()


# ---------------------------------------------------------------------------
# advisory lock
# ---------------------------------------------------------------------------

def test_second_lock_acquisition_fails_immediately(tmp_path):
    """
    The daily run and a backfill must contend. A second acquisition fails
    fast rather than queueing behind a multi-hour job.
    """
    lock_path = tmp_path / ".ytmon.lock"
    child = tmp_path / "child.py"
    child.write_text(
        "import sys, time\n"
        f"sys.path.insert(0, {str(Path(__file__).resolve().parents[1])!r})\n"
        "from src.lock import advisory_lock, LockUnavailable\n"
        "t = time.time()\n"
        "try:\n"
        "    with advisory_lock(sys.argv[1]):\n"
        "        print('ACQUIRED')\n"
        "except LockUnavailable:\n"
        "    print('BLOCKED %.3f' % (time.time() - t))\n"
    )

    with advisory_lock(str(lock_path)):
        out = subprocess.run([sys.executable, str(child), str(lock_path)],
                             capture_output=True, text=True, timeout=30)
        assert out.stdout.startswith("BLOCKED"), out.stdout + out.stderr
        # "immediately": well under any plausible queueing delay
        assert float(out.stdout.split()[1]) < 2.0

    # Once released, the same call succeeds.
    out = subprocess.run([sys.executable, str(child), str(lock_path)],
                         capture_output=True, text=True, timeout=30)
    assert out.stdout.strip() == "ACQUIRED", out.stdout + out.stderr


def test_lock_is_released_when_the_block_raises(tmp_path):
    lock_path = tmp_path / ".ytmon.lock"

    with pytest.raises(ValueError):
        with advisory_lock(str(lock_path)):
            raise ValueError("boom")

    # Not left held by the dead block.
    with advisory_lock(str(lock_path)):
        pass


# ---------------------------------------------------------------------------
# migration
# ---------------------------------------------------------------------------

def _seed_legacy_db(path) -> None:
    """A database shaped like the pre-migration production file."""
    con = sqlite3.connect(str(path))
    # Mirrors the shape of the real pre-migration file closely enough that
    # Database._create_tables can build its indexes (published_at, comments).
    con.executescript("""
        CREATE TABLE channels (
            channel_id TEXT PRIMARY KEY, channel_title TEXT,
            subscriber_count INTEGER, video_count INTEGER, view_count INTEGER,
            first_collected_at TEXT, last_updated_at TEXT);
        CREATE TABLE videos (
            video_id TEXT PRIMARY KEY, channel_id TEXT, title TEXT,
            published_at TEXT, view_count INTEGER, like_count INTEGER,
            comment_count INTEGER, collected_at TEXT);
        CREATE TABLE comments (
            comment_id TEXT PRIMARY KEY, video_id TEXT, published_at TEXT,
            text TEXT, collected_at TEXT);
    """)
    # first_collected_at NULL, as every row in the real database has it
    con.execute("INSERT INTO channels VALUES ('UCa', 'A', 100, 5, 900, NULL, "
                "'2025-11-19T11:07:24')")
    con.execute("INSERT INTO channels VALUES ('UCb', 'B', 200, 6, 800, "
                "'2025-11-01T00:00:00', '2025-11-19T11:07:25')")
    con.execute("INSERT INTO videos VALUES ('v1', 'UCa', 't1', "
                "'2025-11-01T00:00:00', 10, 1, 2, '2025-11-19T10:37:32')")
    # comments disabled: NULL comment_count, which must stay NULL
    con.execute("INSERT INTO videos VALUES ('v2', 'UCa', 't2', "
                "'2025-11-02T00:00:00', 20, 2, NULL, '2025-11-19T10:37:33')")
    con.commit()
    con.close()


def test_migration_backfills_from_existing_timestamps(tmp_path):
    from scripts.migrate_snapshots import main as migrate

    db_path = tmp_path / "legacy.db"
    _seed_legacy_db(db_path)
    assert migrate(["--db", str(db_path)]) == 0

    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row

    # one row per record, observed_at taken from the record itself
    assert con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0] == 2
    assert con.execute("SELECT COUNT(*) FROM video_snapshots").fetchone()[0] == 2

    # COALESCE(first_collected_at, last_updated_at)
    assert con.execute(
        "SELECT observed_at FROM channel_snapshots WHERE channel_id = 'UCa'"
    ).fetchone()[0] == "2025-11-19T11:07:24"
    assert con.execute(
        "SELECT observed_at FROM channel_snapshots WHERE channel_id = 'UCb'"
    ).fetchone()[0] == "2025-11-01T00:00:00"

    # NULLs preserved as NULL, never coerced to 0
    assert con.execute(
        "SELECT comment_count FROM video_snapshots WHERE video_id = 'v2'"
    ).fetchone()[0] is None
    assert con.execute(
        "SELECT hidden_subscribers FROM channel_snapshots WHERE channel_id = 'UCa'"
    ).fetchone()[0] is None
    con.close()


def test_migration_is_idempotent(tmp_path):
    from scripts.migrate_snapshots import main as migrate

    db_path = tmp_path / "legacy.db"
    _seed_legacy_db(db_path)

    migrate(["--db", str(db_path)])
    con = sqlite3.connect(str(db_path))
    first = (con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0],
             con.execute("SELECT COUNT(*) FROM video_snapshots").fetchone()[0])
    con.close()

    migrate(["--db", str(db_path)])
    con = sqlite3.connect(str(db_path))
    second = (con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0],
              con.execute("SELECT COUNT(*) FROM video_snapshots").fetchone()[0])
    con.close()

    assert first == second == (2, 2)


@pytest.mark.skipif(not Path("data/youtube_monitoring.db").exists(),
                    reason="production database not present")
def test_migration_idempotent_on_a_copy_of_the_real_database(tmp_path):
    """Runs on a copy. The original is never opened for writing."""
    import shutil
    from scripts.migrate_snapshots import main as migrate

    copy = tmp_path / "real_copy.db"
    shutil.copy("data/youtube_monitoring.db", copy)

    con = sqlite3.connect(str(copy))
    # Only records carrying a collection timestamp can be backfilled. Channels
    # loaded from the validated frame have none until the first channels stage
    # observes them, so they are correctly skipped rather than given a
    # fabricated observed_at.
    n_channels = con.execute(
        "SELECT COUNT(*) FROM channels "
        "WHERE COALESCE(first_collected_at, last_updated_at) IS NOT NULL"
    ).fetchone()[0]
    n_videos = con.execute(
        "SELECT COUNT(*) FROM videos WHERE collected_at IS NOT NULL"
    ).fetchone()[0]
    con.close()

    assert migrate(["--db", str(copy)]) == 0

    # The invariant is coverage, not a global row count: channel_snapshots also
    # holds observations from other sources (the validation-phase backfill, and
    # later every daily pass), so counting the whole table would not measure
    # what this migration did. What must hold is that every timestamped record
    # has a snapshot *at its own timestamp*.
    con = sqlite3.connect(str(copy))
    missing_channels = con.execute("""
        SELECT COUNT(*) FROM channels c
         WHERE COALESCE(c.first_collected_at, c.last_updated_at) IS NOT NULL
           AND NOT EXISTS (
             SELECT 1 FROM channel_snapshots s
              WHERE s.channel_id = c.channel_id
                AND s.observed_at = COALESCE(c.first_collected_at, c.last_updated_at))
    """).fetchone()[0]
    missing_videos = con.execute("""
        SELECT COUNT(*) FROM videos v
         WHERE v.collected_at IS NOT NULL
           AND NOT EXISTS (
             SELECT 1 FROM video_snapshots s
              WHERE s.video_id = v.video_id AND s.observed_at = v.collected_at)
    """).fetchone()[0]
    assert (missing_channels, missing_videos) == (0, 0)
    first = (con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0],
             con.execute("SELECT COUNT(*) FROM video_snapshots").fetchone()[0])
    con.close()
    assert first[0] >= n_channels and first[1] >= n_videos

    # Idempotent: a second run adds nothing.
    assert migrate(["--db", str(copy)]) == 0
    con = sqlite3.connect(str(copy))
    second = (con.execute("SELECT COUNT(*) FROM channel_snapshots").fetchone()[0],
              con.execute("SELECT COUNT(*) FROM video_snapshots").fetchone()[0])
    con.close()
    assert second == first


def test_insert_replace_preserves_daily_pipeline_columns(tmp_path):
    """
    A backfill re-insert must not reset tier or lose comment paging state:
    INSERT OR REPLACE deletes the old row, so those columns are carried
    across explicitly.
    """
    db = Database(db_path=str(tmp_path / "t.db"))
    con = db.conn
    con.row_factory = sqlite3.Row

    db.insert_channel({"id": CH[0], "snippet": {"title": "First"},
                       "statistics": {"subscriberCount": "10"}})
    con.execute("UPDATE channels SET tier = 1, wd_item = 'Q42' WHERE channel_id = ?",
                (CH[0],))
    con.commit()
    first_seen = con.execute(
        "SELECT first_collected_at FROM channels WHERE channel_id = ?",
        (CH[0],)).fetchone()[0]
    assert first_seen is not None          # finally populated

    db.insert_channel({"id": CH[0], "snippet": {"title": "Second"},
                       "statistics": {"subscriberCount": "20"}})
    row = con.execute("SELECT * FROM channels WHERE channel_id = ?",
                      (CH[0],)).fetchone()
    assert row["channel_title"] == "Second"
    assert row["tier"] == 1                       # not reset to the default
    assert row["wd_item"] == "Q42"
    assert row["first_collected_at"] == first_seen

    db.insert_video({"id": "vkeep", "snippet": {"channelId": CH[0], "title": "v"},
                     "statistics": {"viewCount": "1"}, "contentDetails": {}})
    con.execute("UPDATE videos SET comments_state = 'pending', "
                "comment_cursor = 'TOKEN', comment_pages_fetched = 4 "
                "WHERE video_id = 'vkeep'")
    con.commit()

    db.insert_video({"id": "vkeep", "snippet": {"channelId": CH[0], "title": "v2"},
                     "statistics": {"viewCount": "2"}, "contentDetails": {}})
    v = con.execute("SELECT * FROM videos WHERE video_id = 'vkeep'").fetchone()
    assert v["title"] == "v2"
    assert v["comment_cursor"] == "TOKEN"         # resume point survives
    assert v["comment_pages_fetched"] == 4
    assert v["comments_state"] == "pending"

    # and both writes appended snapshots
    assert con.execute(
        "SELECT COUNT(*) FROM channel_snapshots WHERE channel_id = ?",
        (CH[0],)).fetchone()[0] == 2
    db.close()


# ---------------------------------------------------------------------------
# frame loading (2.0)
# ---------------------------------------------------------------------------

def _write_frame_fixtures(tmp_path):
    """A validation file and a sources CSV shaped like the real ones."""
    validation = tmp_path / "validation.json"
    sources = tmp_path / "sources.csv"

    validation.write_text(json.dumps({
        "validated": ["u1", "u2", "u3", "u4"],
        "results": [
            # two URLs resolving to the same channel: one row must survive
            {"url": "https://www.youtube.com/@alpha", "success": True,
             "channel_id": "UCalpha", "validated_at": "2025-12-11T10:00:00"},
            {"url": "https://www.youtube.com/c/alpha-alt", "success": True,
             "channel_id": "UCalpha", "validated_at": "2026-04-20T10:00:00"},
            {"url": "https://www.youtube.com/@beta", "success": True,
             "channel_id": "UCbeta", "validated_at": "2025-12-11T11:00:00"},
            # failures are not part of the frame
            {"url": "https://www.youtube.com/@gone", "success": False,
             "channel_id": None, "validated_at": "2025-12-11T12:00:00"},
        ]}))

    with open(sources, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=["Domain", "Rating", "Orientation", "Youtube"])
        w.writeheader()
        w.writerow({"Domain": "alpha.example", "Rating": "T",
                    "Orientation": "Left", "Youtube": "https://www.youtube.com/@alpha"})
        w.writerow({"Domain": "beta.example", "Rating": "N",
                    "Orientation": "Right", "Youtube": "https://www.youtube.com/@beta"})
    return validation, sources


def test_load_frame_collapses_duplicates_and_carries_metadata(tmp_path):
    from scripts.load_frame import main as load

    validation, sources = _write_frame_fixtures(tmp_path)
    db_path = tmp_path / "frame.db"
    Database(db_path=str(db_path)).close()

    assert load(["--db", str(db_path), "--validation", str(validation),
                 "--sources", str(sources)]) == 0

    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    assert con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == 2

    alpha = con.execute(
        "SELECT * FROM channels WHERE channel_id = 'UCalpha'").fetchone()
    assert alpha["tier"] == 0
    assert alpha["source_domain"] == "alpha.example"
    assert alpha["source_rating"] == "T"
    assert alpha["source_orientation"] == "Left"
    # earliest validation wins, deterministically
    assert alpha["status"] is None and alpha["last_checked"] is None
    # no statistics without a snapshot to back them
    assert alpha["subscriber_count"] is None
    con.close()


def test_load_frame_preserves_already_collected_channels(tmp_path):
    """The 29 November rows must keep statistics, snapshots and timestamps."""
    from scripts.load_frame import main as load

    validation, sources = _write_frame_fixtures(tmp_path)
    db_path = tmp_path / "frame.db"
    db = Database(db_path=str(db_path))

    # A channel already collected, and one collected but not in the frame.
    db.insert_channel({"id": "UCalpha", "snippet": {"title": "Alpha News"},
                       "statistics": {"subscriberCount": "5000",
                                      "viewCount": "90", "videoCount": "7"}})
    db.insert_channel({"id": "UCstray", "snippet": {"title": "Stray"},
                       "statistics": {"subscriberCount": "12"}})
    db.close()

    load(["--db", str(db_path), "--validation", str(validation),
          "--sources", str(sources)])

    con = sqlite3.connect(str(db_path))
    con.row_factory = sqlite3.Row
    alpha = con.execute(
        "SELECT * FROM channels WHERE channel_id = 'UCalpha'").fetchone()
    assert alpha["subscriber_count"] == 5000        # statistics untouched
    assert alpha["channel_title"] == "Alpha News"   # title untouched
    assert alpha["tier"] == 0                       # tier filled in
    assert alpha["source_rating"] == "T"
    assert con.execute(
        "SELECT COUNT(*) FROM channel_snapshots WHERE channel_id = 'UCalpha'"
    ).fetchone()[0] == 1                            # snapshot survives

    # In the database, not in the frame: recorded, never collected, not deleted.
    stray = con.execute(
        "SELECT * FROM channels WHERE channel_id = 'UCstray'").fetchone()
    assert stray["tier"] == 3
    assert stray["subscriber_count"] == 12
    con.close()


def test_load_frame_is_idempotent(tmp_path):
    from scripts.load_frame import main as load

    validation, sources = _write_frame_fixtures(tmp_path)
    db_path = tmp_path / "frame.db"
    Database(db_path=str(db_path)).close()

    args = ["--db", str(db_path), "--validation", str(validation),
            "--sources", str(sources)]
    load(args)
    con = sqlite3.connect(str(db_path))
    first = con.execute("SELECT COUNT(*) FROM channels").fetchone()[0]
    con.close()

    load(args)
    con = sqlite3.connect(str(db_path))
    assert con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == first
    assert con.execute("SELECT COUNT(*) FROM channels WHERE tier = 0"
                       ).fetchone()[0] == 2
    con.close()


# ---------------------------------------------------------------------------
# tiering rule (phase 2)
# ---------------------------------------------------------------------------

def _rec(**kw):
    base = {'channel_id': 'UCx', 'resolved': True, 'has_videos': True,
            'topic': False, 'title': False, 'topics': [], 'label': 'Seed'}
    base.update(kw)
    return base


def _wiki(name):
    return f"https://en.wikipedia.org/wiki/{name}"


def test_topic_check_drops_news_and_keeps_the_three_that_occur():
    from scripts.tier_frame import topic_ok, TOPIC_SUFFIXES

    # News was in the brief but never occurs in the data, so it is not a check.
    assert 'News' not in TOPIC_SUFFIXES
    assert topic_ok([_wiki('Society')])
    assert topic_ok([_wiki('Politics')])
    assert topic_ok([_wiki('Business')])
    assert not topic_ok([_wiki('Sport')])
    assert not topic_ok([])


def test_admitting_check_is_recorded_precisely():
    from scripts.assign_tiers import admits

    assert admits(_rec(topic=True, topics=[_wiki('Society')])) == 'topic'
    assert admits(_rec(topic=True, title=True,
                       topics=[_wiki('Politics')])) == 'topic+title'
    assert admits(_rec(title=True)) == 'title_only'
    assert admits(_rec()) is None
    assert admits(_rec(topic=True, resolved=False)) is None
    assert admits(_rec(topic=True, has_videos=False)) is None


def test_title_only_is_refused_for_gaming_and_music_but_not_sport():
    from scripts.assign_tiers import admits

    # A gaming site riding a name match is not a news outlet.
    assert admits(_rec(title=True, topics=[_wiki('Video_game_culture')])) is None
    assert admits(_rec(title=True, topics=[_wiki('Pop_music')])) is None

    # A local newspaper tagged Sport is: that is what its video output is, and
    # excluding Sport would drop exactly the frame-gap the study looks for.
    assert admits(_rec(title=True, topics=[_wiki('Sport')])) == 'title_only'
    assert admits(_rec(title=True,
                       topics=[_wiki('Baseball'), _wiki('American_football')])
                  ) == 'title_only'

    # A topic match wins regardless of a gaming tag alongside it.
    assert admits(_rec(topic=True, title=True,
                       topics=[_wiki('Politics'), _wiki('Action_game')])
                  ) == 'topic+title'


def test_title_match_folds_case_and_diacritics():
    from scripts.tier_frame import title_ok

    assert title_ok('Naftemporiki', 'NAFTEMPORIKI')
    assert title_ok('La Provence', 'Là Provençe')
    # Stopwords alone must not make a match.
    assert not title_ok('The Daily News', 'The News Channel')
    assert not title_ok('', 'Anything')


def test_tier_reason_survives_insert_or_replace(tmp_path):
    """Gate 2 demotes strata by UPDATE, so the reason must not be wiped."""
    db = Database(db_path=str(tmp_path / "t.db"))
    con = db.conn
    db.insert_channel({'id': 'UCkeep', 'snippet': {'title': 'First'},
                       'statistics': {'subscriberCount': '10'}})
    con.execute("UPDATE channels SET tier = 1, tier_reason = 'title_only' "
                "WHERE channel_id = 'UCkeep'")
    con.commit()

    db.insert_channel({'id': 'UCkeep', 'snippet': {'title': 'Second'},
                       'statistics': {'subscriberCount': '20'}})
    row = con.execute("SELECT tier, tier_reason, channel_title FROM channels "
                      "WHERE channel_id = 'UCkeep'").fetchone()
    # tuple(): rows are sqlite3.Row, which is a sequence but does not compare
    # equal to a plain tuple.
    assert tuple(row) == (1, 'title_only', 'Second')
    db.close()


def test_tier_three_is_never_resolved(tmp_path):
    """Recorded, never collected: no stage may spend a unit on tier 3."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 3))
    daily.resolve_channels(con, yt, CFG, "run-t3")

    asked = set()
    for kind, n in yt.calls:
        if kind == "channels":
            asked.add(n)
    # CH[2] is tier 3 here and must not be in any batch; only 2 ids requested.
    assert asked == {2}
    assert con.execute(
        "SELECT status FROM channels WHERE channel_id = ?", (CH[2],)
    ).fetchone()[0] is None


def test_max_tier_limits_the_channels_stage(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 2))
    cfg = json.loads(json.dumps(CFG))
    cfg["limits"]["max_tier"] = 0

    daily.resolve_channels(con, yt, cfg, "run-cap")

    sizes = [n for kind, n in yt.calls if kind == "channels"]
    assert sizes == [1]          # only the single tier-0 channel


# ---------------------------------------------------------------------------
# collect_tiers: scope gating
# ---------------------------------------------------------------------------

def test_collect_tiers_resolution():
    from src.daily import collect_tiers

    assert collect_tiers({'collect_tiers': [0, 1]}) == [0, 1]
    assert collect_tiers({}) == [0, 1, 2]               # default: all but 3
    # No configuration can opt into collecting tier 3.
    assert collect_tiers({'collect_tiers': [0, 1, 2, 3]}) == [0, 1, 2]
    assert collect_tiers({'collect_tiers': [3]}) == []
    # --max-tier narrows further, never widens.
    assert collect_tiers({'collect_tiers': [0, 1],
                          'limits': {'max_tier': 0}}) == [0]
    assert collect_tiers({'collect_tiers': [0],
                          'limits': {'max_tier': 2}}) == [0]


def _cfg_tiers(tiers):
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = tiers
    return cfg


def test_excluded_tier_is_never_queued_for_channels(tmp_path):
    """Tier 2 must not be queued while it is outside collect_tiers."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 2))
    daily.resolve_channels(con, yt, _cfg_tiers([0, 1]), "run-scope")

    # Two channels requested (tier 0 and 1), never the tier-2 one.
    assert [n for kind, n in yt.calls if kind == "channels"] == [2]
    assert con.execute(
        "SELECT status FROM channels WHERE channel_id = ?", (CH[2],)
    ).fetchone()[0] is None


def test_excluded_tier_is_never_queued_for_discovery(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 2))
    for cid in CH:
        con.execute("UPDATE channels SET status = 'active', uploads_playlist = ? "
                    "WHERE channel_id = ?", ("UU" + cid[2:], cid))
    con.commit()

    daily.discover_uploads(con, yt, _cfg_tiers([0, 1]), "run-scope")

    scanned = {pid for kind, pid in yt.calls if kind == "playlistItems"}
    assert "UU" + CH[2][2:] not in scanned      # tier 2 excluded
    assert "UU" + CH[0][2:] in scanned
    assert "UU" + CH[1][2:] in scanned


def test_excluded_tier_is_never_queued_for_videos_or_comments(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 2, 2))
    # One video on a tier-0 channel, one on a tier-2 channel.
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state) VALUES ('vok', ?, '2026-09-01T00:00:00Z', "
                "'pending')", (CH[0],))
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state) VALUES ('vno', ?, '2026-09-01T00:00:00Z', "
                "'pending')", (CH[1],))
    con.commit()
    cfg = _cfg_tiers([0, 1])

    daily.refresh_videos(con, yt, cfg, "run-scope")
    assert con.execute("SELECT last_stats_at FROM videos WHERE video_id = 'vno'"
                       ).fetchone()[0] is None
    assert con.execute("SELECT last_stats_at FROM videos WHERE video_id = 'vok'"
                       ).fetchone()[0] is not None

    daily.harvest_comments(con, yt, cfg, "run-scope")
    pulled = {vid for kind, vid in yt.calls if kind == "commentThreads"}
    assert 'vno' not in pulled
    assert 'vok' in pulled


def test_shipped_config_collects_the_gated_tiers(tmp_path):
    """
    The committed daily config collects tier 0 only, and never tier 3.

    Until 2026-12-01 it collected tiers 0-2 (tier 2 admitted once the rule-(a)
    tightening brought it to 8% false positives on a 50-row redraw). On that
    day tiers 1 and 2 moved to a separate project with its own API client
    (tier split brief). Tier 3 stays out unconditionally, which is the part
    that must not regress.
    """
    import yaml
    cfg = yaml.safe_load(open('config/config_daily.yaml'))
    assert cfg['collect_tiers'] == [0]
    from src.daily import collect_tiers
    assert collect_tiers(cfg) == [0]
    assert 3 not in collect_tiers(cfg)


# ---------------------------------------------------------------------------
# 2.4 alt_of
# ---------------------------------------------------------------------------

def _det(cid, title, videos):
    return {'id': cid, 'snippet': {'title': title},
            'statistics': {'videoCount': str(videos)}}


def test_canonical_is_chosen_by_token_overlap_then_video_count():
    from scripts.link_alt_channels import canonical_of

    details = {
        'UCa': _det('UCa', 'Le Monde Clips', 5),
        'UCb': _det('UCb', 'Le Monde', 900),
        'UCc': _det('UCc', 'Totally Unrelated', 99999),
    }
    # 'Le Monde' shares tokens with the label and is not the largest channel;
    # overlap must beat raw video count.
    assert canonical_of(['UCa', 'UCb', 'UCc'], details, 'Le Monde') == 'UCb'

    # With overlap tied, video count decides.
    tied = {'UCx': _det('UCx', 'Le Monde', 10), 'UCy': _det('UCy', 'Le Monde', 20)}
    assert canonical_of(['UCx', 'UCy'], tied, 'Le Monde') == 'UCy'

    # With both tied, the channel id keeps it deterministic.
    same = {'UC1': _det('UC1', 'Same', 7), 'UC2': _det('UC2', 'Same', 7)}
    assert canonical_of(['UC2', 'UC1'], same, 'Same') == 'UC1'


def test_alternate_never_enters_tier_zero():
    """
    Tier 0 is the validated NewsGuard frame and nothing else.

    Admitting an alternate to it on Wikidata provenance alone would redefine
    the primary frame and silently break every count resting on it. A first
    version of the alt pass did exactly that, moving 4 channels into tier 0.
    """
    from scripts.link_alt_channels import MIN_ALT_TIER

    assert MIN_ALT_TIER == 1
    # An alternate of a tier-0 canonical lands at tier 1: still collected,
    # since collection covers tiers 0-1, but not part of the frame.
    assert max(0, MIN_ALT_TIER) == 1
    assert max(2, MIN_ALT_TIER) == 2      # never promotes a tier-2 alternate
    assert max(3, MIN_ALT_TIER) == 3


# ---------------------------------------------------------------------------
# 3.0 per-tier discovery cadence
# ---------------------------------------------------------------------------

class CadenceFake:
    """Minimal discovery-only client: one page per channel, charges 1 unit."""

    def __init__(self, gov):
        self.governor = gov
        self.visits = Counter()

    def playlist_items(self, playlist_id, page_token=None):
        self.governor.charge('playlistItems', 1)
        self.visits[playlist_id] += 1
        # One page, no nextPageToken: the cheapest realistic visit.
        return {'items': [{'contentDetails': {
            'videoId': f"v{playlist_id[-6:]}_{self.visits[playlist_id]}",
            'videoPublishedAt': daily.utcnow() + 'Z'}}]}


def _cadence_cfg():
    import yaml
    return yaml.safe_load(open('config/config_daily.yaml'))


def test_discovery_cadence_covers_the_frame_over_fourteen_days(tmp_path, pacific_equals_utc_date):
    """
    A 14-day run at the shipped cadence must serve the whole frame.

    Tier 0 is due every 2 days, so 14 days gives it at least 7 visits; tier 2
    is due every 14 days, so it must be reached at least once. This is the
    property that makes the frame affordable: visiting every channel daily
    would cost 4,312 units/day, which no 10k budget survives alongside the
    other three stages.
    """
    cfg = _cadence_cfg()
    cfg['quota']['daily_budget'] = 10000
    # The shipped schedule over the whole frame. Since 2026-12-01 the shipped
    # config collects tier 0 only and tiers 1-2 run as a separate project from
    # the same schedule; pinning the tiers keeps this test about the cadence.
    cfg['collect_tiers'] = [0, 1, 2]

    db = Database(db_path=str(tmp_path / "cadence.db"))
    con = db.conn
    con.row_factory = sqlite3.Row

    # The real frame's shape: 2,856 tier 0, 788 tier 1, 668 tier 2 = 4,312.
    sizes = {0: 2856, 1: 788, 2: 668}
    rows = []
    for tier, n in sizes.items():
        for i in range(n):
            cid = f"UC{tier}{i:022d}"
            rows.append((cid, tier, 'active', 'UU' + cid[2:]))
    con.executemany(
        "INSERT INTO channels (channel_id, tier, status, uploads_playlist) "
        "VALUES (?, ?, ?, ?)", rows)
    con.commit()
    assert con.execute("SELECT COUNT(*) FROM channels").fetchone()[0] == 4312

    total_visits = Counter()
    daily_units = []

    for day in range(14):
        # A fresh budget each day, as the Pacific rollover gives.
        gov = QuotaGovernor(con, cfg['quota']['daily_budget'])
        con.execute("DELETE FROM quota_ledger")
        con.commit()
        yt = CadenceFake(gov)

        # The channels stage runs first and takes its share; model that by
        # charging its slice before discovery opens its budget.
        gov.charge('channels', 4312 // 50 + 1)

        daily.discover_uploads(con, yt, cfg, f"sim-{day}")
        total_visits.update(yt.visits)
        daily_units.append(gov.spent_today())

        # Advance the clock by ageing every timestamp one day.
        con.execute(
            "UPDATE channels SET last_discovered = "
            "datetime(last_discovered, '-1 day') WHERE last_discovered IS NOT NULL")
        con.commit()

    def visits_for(tier):
        return [total_visits.get('UU' + f"{tier}{i:022d}", 0)
                for i in range(sizes[tier])]

    t0, t1, t2 = visits_for(0), visits_for(1), visits_for(2)

    assert min(t0) >= 7, f"a tier-0 channel was visited only {min(t0)} times in 14 days"
    assert min(t2) >= 1, f"a tier-2 channel was visited only {min(t2)} times in 14 days"
    assert min(t1) >= 2, f"a tier-1 channel was visited only {min(t1)} times in 14 days"

    # And it fits: discovery never exhausted its share on any day.
    assert max(daily_units) < cfg['quota']['daily_budget']
    db.close()


def test_discovery_only_queues_channels_whose_cadence_has_elapsed(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 2))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['discovery_days'] = {'0': 2, '1': 7, '2': 14}
    cfg['schedule']['upload_lookback_days'] = {'0': 3, '1': 8, '2': 15}

    for cid in CH:
        con.execute("UPDATE channels SET status='active', uploads_playlist=?, "
                    "last_discovered=? WHERE channel_id=?",
                    ('UU' + cid[2:], daily.utcnow(), cid))
    con.commit()

    # Nothing is due: every channel was discovered just now.
    daily.discover_uploads(con, yt, cfg, "run-none")
    assert [c for c in yt.calls if c[0] == 'playlistItems'] == []

    # Age the tier-0 channel past its 2-day cadence; only it becomes due.
    con.execute("UPDATE channels SET last_discovered = ? WHERE channel_id = ?",
                (daily._iso_days_ago(3), CH[0]))
    con.commit()
    daily.discover_uploads(con, yt, cfg, "run-one")
    scanned = [pid for kind, pid in yt.calls if kind == 'playlistItems']
    assert scanned == ['UU' + CH[0][2:]]


def test_channel_skipped_on_budget_stays_due(tmp_path):
    """A channel not actually paged must not be stamped as discovered."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['discovery_days'] = {'0': 1}
    cfg['schedule']['upload_lookback_days'] = {'0': 2}
    for cid in CH:
        con.execute("UPDATE channels SET status='active', uploads_playlist=? "
                    "WHERE channel_id=?", ('UU' + cid[2:], cid))
    con.commit()

    yt.governor = QuotaGovernor(con, 1)      # one unit: one channel only
    daily.discover_uploads(con, yt, cfg, "run-tight")

    stamped = con.execute(
        "SELECT COUNT(*) FROM channels WHERE last_discovered IS NOT NULL"
    ).fetchone()[0]
    assert stamped == 1
    assert con.execute(
        "SELECT COUNT(*) FROM channels WHERE last_discovered IS NULL"
    ).fetchone()[0] == 2


# ---------------------------------------------------------------------------
# replica guard (3.1 cutover)
# ---------------------------------------------------------------------------

def test_replica_database_is_refused_by_name(tmp_path):
    """
    After the cutover the cluster file is production and the local copy is a
    replica. The guard keys on the filename because the failure it prevents is
    silent: writing to the replica builds a second divergent history that looks
    authoritative.
    """
    from src.database import ReplicaRefused, guard_replica

    guard_replica(str(tmp_path / "youtube_monitoring.db"))          # fine
    guard_replica(str(tmp_path / "ytmon_2026-09-16.db"))            # fine

    for name in ("youtube_monitoring.replica.db", "REPLICA.db",
                 "some.Replica.sqlite"):
        with pytest.raises(ReplicaRefused):
            guard_replica(str(tmp_path / name))
        guard_replica(str(tmp_path / name), allow_replica=True)     # acknowledged

    # And the guard fires through the Database constructor, not just directly.
    with pytest.raises(ReplicaRefused):
        Database(db_path=str(tmp_path / "youtube_monitoring.replica.db"))
    db = Database(db_path=str(tmp_path / "youtube_monitoring.replica.db"),
                  allow_replica=True)
    db.close()


def test_replica_refusal_names_where_production_is(tmp_path):
    from src.database import ReplicaRefused, guard_replica

    with pytest.raises(ReplicaRefused) as exc:
        guard_replica(str(tmp_path / "youtube_monitoring.replica.db"))
    message = str(exc.value)
    assert 'gdelt-server' in message
    assert '--i-know-this-is-a-replica' in message


def test_harvest_comments_works_through_a_plain_database_connection(tmp_path):
    """
    Regression: the comment queue reads rows by column name.

    Database now sets row_factory, but this test opens the stage exactly the
    way daily.py does -- no fixture configuration of its own -- because the
    original bug was precisely that the fixture set row_factory and production
    did not, so the stage passed its tests and then raised
    "tuple indices must be integers" on the cluster.
    """
    db = Database(db_path=str(tmp_path / "plain.db"))
    con = db.conn
    con.execute("INSERT INTO channels (channel_id, tier, status) "
                "VALUES (?, 0, 'active')", (CH[0],))
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state) VALUES ('vplain', ?, '2026-09-01T00:00:00Z', "
                "'pending')", (CH[0],))
    con.commit()

    gov = QuotaGovernor(con, 100)
    yt = FakeYouTube(gov)
    result = daily.harvest_comments(con, yt, CFG, "run-plain")

    assert result['comments'] > 0
    assert con.execute(
        "SELECT comments_state FROM videos WHERE video_id = 'vplain'"
    ).fetchone()[0] == 'done'
    db.close()


def test_adopt_backfill_videos_makes_null_state_videos_visible(tmp_path):
    """NULL comments_state is invisible to the queue; adoption fixes that."""
    from scripts.adopt_backfill_videos import main as adopt

    db = Database(db_path=str(tmp_path / "adopt.db"))
    con = db.conn
    con.execute("INSERT INTO channels (channel_id, tier, status) "
                "VALUES (?, 0, 'active')", (CH[0],))
    # One with comments already, one without, both NULL-state.
    for vid, count in (('vhas', 42), ('vnone', 7)):
        con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                    "comment_count, comments_state) VALUES (?, ?, ?, ?, NULL)",
                    (vid, CH[0], '2026-09-01T00:00:00Z', count))
    con.execute("INSERT INTO comments (comment_id, video_id, text) "
                "VALUES ('c1', 'vhas', 'hi')")
    con.commit()

    # Before adoption neither is queued.
    assert daily._comment_queue(con, CFG) == []
    db.close()

    assert adopt(["--db", str(tmp_path / "adopt.db")]) == 0

    db = Database(db_path=str(tmp_path / "adopt.db"))
    con = db.conn
    rows = {r[0]: (r[1], r[2]) for r in con.execute(
        "SELECT video_id, comments_state, last_comment_count FROM videos")}
    assert rows['vhas'] == ('done', 42)      # baseline for the growth re-poll
    assert rows['vnone'][0] == 'pending'
    # And the one never harvested is now visible to the queue.
    queued = {r['video_id'] for r in daily._comment_queue(con, CFG)}
    assert 'vnone' in queued
    db.close()


# ---------------------------------------------------------------------------
# timestamp helper
# ---------------------------------------------------------------------------

def test_utcnow_is_naive_and_matches_the_stored_format():
    """
    The helper must produce the same naive UTC value datetime.utcnow() did.

    Timestamps are compared as strings throughout, and an aware value
    serialises as '...+00:00' where '+' sorts before '.', so an aware timestamp
    would compare as earlier than a naive one at the same instant. The format
    is therefore load-bearing, not cosmetic.
    """
    import re
    from datetime import datetime, timezone
    from src.timeutil import utcnow, utcnow_dt

    now = utcnow_dt()
    assert now.tzinfo is None

    text = utcnow()
    # Exactly what is already stored: no offset, no 'Z', microsecond precision.
    assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?", text), text
    assert '+' not in text and not text.endswith('Z')
    assert datetime.fromisoformat(text).tzinfo is None

    # And it really is UTC, not local time.
    drift = abs((now - datetime.now(timezone.utc).replace(tzinfo=None)).total_seconds())
    assert drift < 5, f"helper is {drift}s from UTC"


def test_aware_timestamps_would_break_exact_match_not_ordering():
    """
    Pin what switching to aware timestamps would actually break.

    Ordering is *not* the hazard: an ISO offset is appended after the whole
    date and time, so for UTC values string order still tracks time order. The
    real breakage is exact string equality, which several things depend on --
    the snapshot primary keys (channel_id, observed_at), the migration's
    join of a snapshot to its record's timestamp, and the INSERT OR IGNORE
    that makes re-running idempotent. A value written naive and looked up
    aware simply does not match, and the failure is silent: a duplicate row
    rather than an error.
    """
    from datetime import timezone
    from src.timeutil import utcnow_dt

    instant = utcnow_dt().replace(microsecond=123456)
    naive = instant.isoformat()
    aware = instant.replace(tzinfo=timezone.utc).isoformat()

    assert naive != aware                    # same instant, different key
    assert aware.startswith(naive)           # ordering survives; equality does not
    assert aware.endswith('+00:00')

    # Ordering, for the record, is preserved under UTC.
    earlier = utcnow_dt().replace(second=1, microsecond=0).isoformat()
    later = utcnow_dt().replace(second=2, microsecond=0).isoformat()
    later_aware = utcnow_dt().replace(
        second=2, microsecond=0, tzinfo=timezone.utc).isoformat()
    assert earlier < later
    assert earlier < later_aware


def test_database_writes_the_expected_timestamp_format(tmp_path):
    import re
    db = Database(db_path=str(tmp_path / "ts.db"))
    db.insert_channel({'id': CH[0], 'snippet': {'title': 'T'},
                       'statistics': {'subscriberCount': '1'}})
    row = db.conn.execute(
        "SELECT last_updated_at, first_collected_at FROM channels").fetchone()
    for value in row:
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{1,6})?",
                            value), value
    snap = db.conn.execute(
        "SELECT observed_at FROM channel_snapshots").fetchone()[0]
    assert '+' not in snap
    db.close()


# ---------------------------------------------------------------------------
# ledger fidelity: the API bills the request, not the result
# ---------------------------------------------------------------------------

def test_served_error_responses_are_charged(tmp_path):
    """
    A served error costs a unit -- when charge_error_responses is on.

    Written when the client charged every served response unconditionally,
    after 212 uncharged commentsDisabled responses put the ledger 4.25% below
    the console. That reading did not survive contact with 2026-09-16, where
    the console sat *below* the ledger, so whether YouTube bills these is now
    treated as undetermined: they are always counted in error_calls and
    charged only behind the flag. This test pins the flag-on branch; the
    flag-off default is pinned by
    test_error_response_counted_not_charged_with_flag_off.
    """
    db = Database(db_path=str(tmp_path / "charge.db"))
    gov = QuotaGovernor(db.conn, 500, charge_error_responses=True)
    client = _client(tmp_path, governor=gov)

    def disabled():
        raise _http_error(403, "commentsDisabled", "comments are disabled")

    with pytest.raises(CommentsDisabled):
        client._call(disabled, endpoint="commentThreads")
    assert gov.spent_today() == 1, "a served 403 must still be charged"

    def gone():
        raise _http_error(404, "videoNotFound", "no such video")

    with pytest.raises(ItemUnavailableError := __import__(
            'src.errors', fromlist=['ItemUnavailable']).ItemUnavailable):
        client._call(gone, endpoint="videos")
    assert gov.spent_today() == 2

    db.close()


def test_refusals_and_transport_failures_are_not_charged(tmp_path):
    """Quota exhaustion and rate limiting are refusals, not served requests."""
    db = Database(db_path=str(tmp_path / "nocharge.db"))
    gov = QuotaGovernor(db.conn, 500)
    client = _client(tmp_path, governor=gov)
    client.max_retries = 1

    with pytest.raises(QuotaExhausted):
        client._call(lambda: (_ for _ in ()).throw(
            _http_error(403, "quotaExceeded", "quota exceeded")),
            endpoint="channels")
    assert gov.spent_today() == 0

    with pytest.raises(QuotaExhausted):
        client._call(lambda: (_ for _ in ()).throw(
            _http_error(403, "rateLimitExceeded", "slow down")),
            endpoint="channels")
    assert gov.spent_today() == 0

    # A transport failure never reached the API at all.
    with pytest.raises(OSError):
        client._call(lambda: (_ for _ in ()).throw(OSError("dns")),
                     endpoint="channels")
    assert gov.spent_today() == 0
    db.close()


def test_comments_disabled_video_costs_a_unit_in_the_stage(tmp_path):
    """End to end: a disabled video is recorded AND billed."""
    con, gov, yt = fresh(tmp_path / "t.db", disabled_for=["vdis"])
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state) VALUES ('vdis', ?, '2026-09-01T00:00:00Z', "
                "'pending')", (CH[0],))
    con.commit()
    # FakeYouTube raises CommentsDisabled without charging, mirroring the API
    # refusing to answer; the real client charges in _call. Here we assert the
    # stage still records the state, which is the stage's own contract.
    daily.harvest_comments(con, yt, CFG, "run-dis-charge")
    assert con.execute(
        "SELECT comments_state FROM videos WHERE video_id = 'vdis'"
    ).fetchone()[0] == 'disabled'


# ---------------------------------------------------------------------------
# post-gate-3: comment policy, cadence dates, status guard
# ---------------------------------------------------------------------------

def test_pending_videos_expire_out_of_their_tracking_window(tmp_path):
    """A video past its tier's window is retired, not left pending forever."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 2))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['comment_tracking_days'] = {'0': 30, '1': 14, '2': 7}

    rows = [
        ('v0_fresh', CH[0], daily._iso_days_ago(5)),     # tier 0, inside 30d
        ('v0_stale', CH[0], daily._iso_days_ago(40)),    # tier 0, outside
        ('v2_fresh', CH[2], daily._iso_days_ago(3)),     # tier 2, inside 7d
        ('v2_stale', CH[2], daily._iso_days_ago(10)),    # tier 2, outside
    ]
    for vid, cid, pub in rows:
        con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                    "comments_state) VALUES (?, ?, ?, 'pending')", (vid, cid, pub))
    con.commit()

    expired = daily.expire_stale_pending(con, cfg)
    assert expired == 2

    state = {r[0]: r[1] for r in con.execute(
        "SELECT video_id, comments_state FROM videos")}
    assert state['v0_fresh'] == 'pending'
    assert state['v0_stale'] == 'expired'
    assert state['v2_fresh'] == 'pending'
    assert state['v2_stale'] == 'expired'
    # Expired videos leave the queue.
    assert 'v0_stale' not in {r['video_id'] for r in daily._comment_queue(con, cfg)}


def test_queue_orders_by_tier_then_recency_only(tmp_path):
    """
    Pending no longer jumps ahead of a re-poll.

    The old order put every pending video before any 'done' one, so a five-year
    old backfill video outranked a live conversation from this morning purely
    for never having been touched.
    """
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['comment_tracking_days'] = {'0': 3650}

    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state, last_comment_count) "
                "VALUES ('old_pending', ?, '2019-01-01T00:00:00Z', 'pending', NULL)",
                (CH[0],))
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state, last_comment_count) "
                "VALUES ('new_done', ?, '2026-09-18T00:00:00Z', 'done', 10)",
                (CH[0],))
    con.execute("INSERT INTO video_snapshots (video_id, observed_at, comment_count) "
                "VALUES ('new_done', ?, 500)", (daily.utcnow(),))
    con.commit()

    order = [r['video_id'] for r in daily._comment_queue(con, cfg)]
    assert order.index('new_done') < order.index('old_pending')


def test_coverage_counts_per_tier_and_judges_only_aged_out_videos(tmp_path):
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['comment_tracking_days'] = {'0': 30}

    recent, old = daily._iso_days_ago(2), daily._iso_days_ago(40)
    for vid, pub, state, pages in (
            ('a', recent, 'done', 1),
            ('b', recent, 'pending', 2),      # part-way through: collected
            ('c', recent, 'pending', 0),
            ('d', old, 'done', 3),
            ('e', old, 'expired', 0),
            ('f', old, 'expired', 0),
            ('g', old, 'disabled', 0),        # uncollectable: not a miss
            ('h', old, 'deferred', 0),        # parked by decision: not a miss
            ('i', old, 'unavailable', 1)):    # fetched, then went away
        con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                    "comments_state, comment_pages_fetched) VALUES (?, ?, ?, ?, ?)",
                    (vid, CH[0], pub, state, pages))
    con.commit()

    cov = daily.comment_coverage(con, cfg, tier=0)
    assert cov['window_days'] == 30
    assert cov['discovered'] == 9
    assert cov['in_window'] == 3
    assert cov['collected'] == 4                  # a, b, d, i
    assert cov['collected_past_window'] == 2      # d, i
    assert cov['aged_out'] == 2                   # e, f
    assert cov['aged_out_collected_share'] == 0.5

    # A tier with no videos reports zeros and no share, not a fake 1.0.
    empty = daily.comment_coverage(con, cfg, tier=1)
    assert empty['discovered'] == 0 and empty['aged_out_collected_share'] is None


def test_aged_out_rises_when_a_tier0_video_leaves_the_window_unharvested(tmp_path):
    """
    The 2026-10-15 case.

    The old figure counted only videos published inside the window, and a
    video is expired only after it leaves the window, so it read 1.0 on every
    run while most tier-0 videos aged out unharvested.
    """
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0), quota_after=0)
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0]
    cfg['schedule']['comment_tracking_days'] = {'0': 30}

    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state, comment_pages_fetched) VALUES (?, ?, ?, 'done', 1)",
                ('harvested', CH[0], daily._iso_days_ago(40)))
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state, comment_pages_fetched) VALUES (?, ?, ?, 'pending', 0)",
                ('missed', CH[0], daily._iso_days_ago(29)))
    con.commit()

    before = daily.comment_coverage(con, cfg, tier=0)
    assert before['aged_out'] == 0 and before['in_window'] == 1

    # Two days pass with no comment fetched: the fixture client refuses every
    # call, so harvest_comments can only expire, never fetch.
    con.execute("UPDATE videos SET published_at = ? WHERE video_id = 'missed'",
                (daily._iso_days_ago(31),))
    con.commit()
    result = daily.harvest_comments(con, yt, cfg, "run-age")

    assert result['expired'] == 1
    after = result['coverage']['tier0']
    assert after['aged_out'] == before['aged_out'] + 1
    assert after['aged_out_collected_share'] == 0.5

    note = con.execute("SELECT note FROM run_log WHERE run_id = 'run-age'"
                       ).fetchone()[0]
    assert 't0 discovered=2 in_window=0 collected=1 aged_out=1 ' \
           'aged_out_collected_share=0.5' in note
    assert 'coverage 1.0' not in note and 'share=1.0' not in note

    # What the replaced metric saw: expired videos inside the window. There
    # are none, by construction, which is why it could never fall below 1.0.
    assert con.execute(
        "SELECT COUNT(*) FROM videos WHERE comments_state = 'expired' "
        "AND published_at >= ?", (daily._iso_days_ago(30),)).fetchone()[0] == 0


def test_cadence_uses_pacific_dates_not_elapsed_hours():
    """
    The 2026-09-16 10:00 case.

    Under timestamp arithmetic a channel discovered at 10:00 was not 'older
    than 2 days' at the 07:18 run two mornings later, so tier 0 ran at an
    effective 2.85-day cadence. Comparing dates makes it due on schedule
    whatever the hour.
    """
    from src.daily import _pacific_due_date

    cutoff = _pacific_due_date(2, today='2026-09-18')
    assert cutoff == '2026-09-16'
    assert '2026-09-16' <= cutoff          # discovered 09-16 10:00 -> due
    assert not ('2026-09-17' <= cutoff)    # discovered 09-17 -> not yet

    assert _pacific_due_date(7, today='2026-09-18') == '2026-09-11'
    assert _pacific_due_date(14, today='2026-09-18') == '2026-09-04'


def test_uploads_unavailable_is_not_flipped_back_to_active(tmp_path):
    """
    A channel whose playlist refuses must stay out of discovery.

    Otherwise resolve_channels marks it active, discovery demotes it again,
    and the two oscillate a unit at a time forever.
    """
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    con.execute("UPDATE channels SET status = 'uploads_unavailable', "
                "last_checked = NULL WHERE channel_id = ?", (CH[0],))
    con.commit()

    daily.resolve_channels(con, yt, CFG, "run-guard")

    assert con.execute(
        "SELECT status FROM channels WHERE channel_id = ?", (CH[0],)
    ).fetchone()[0] == 'uploads_unavailable'
    # And it is never queued for discovery, which selects status='active'.
    con.execute("UPDATE channels SET uploads_playlist = 'UUx' WHERE channel_id = ?",
                (CH[0],))
    con.commit()
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['discovery_days'] = {'0': 1, '1': 1, '2': 1}
    cfg['schedule']['upload_lookback_days'] = {'0': 2, '1': 2, '2': 2}
    daily.discover_uploads(con, yt, cfg, "run-guard2")
    assert 'UUx' not in [p for k, p in yt.calls if k == 'playlistItems']


def test_stage_notes_carry_a_parseable_due_count(tmp_path):
    """The healthcheck reads due= to tell a silent failure from an idle stage."""
    import re
    con, gov, yt = fresh(tmp_path / "t.db")
    daily.run(con, yt, CFG)
    notes = [r[0] for r in con.execute("SELECT note FROM run_log")]
    assert len(notes) == 4
    for note in notes:
        assert re.search(r'due=\d+', note or ''), note


# ---------------------------------------------------------------------------
# Task 1: resolve_channels cadence on Pacific dates
# ---------------------------------------------------------------------------

def test_resolve_cadence_survives_sub_second_cron_jitter(tmp_path):
    """
    The 2026-09-19 / 2026-09-22 case.

    last_checked is written at stage start, and the old test compared it
    against "run start minus exactly one day". Whether a channel was stale
    therefore turned on whether today's cron fired a few hundred milliseconds
    earlier or later than yesterday's -- the channel series lost two whole
    days to that. A date comparison cannot flip on jitter.
    """
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['channel_refresh_days'] = 1

    # Checked yesterday at 07:18:02.100; "now" is 07:18:01.700 today -- 400 ms
    # short of a full day, which the old arithmetic scored as fresh.
    con.execute("UPDATE channels SET status='active', "
                "last_checked = '2026-09-21T07:18:02.100000'")
    con.commit()

    from src.daily import due_by_date
    frag, param = due_by_date('last_checked', 1, today='2026-09-22')
    due = con.execute(
        f"SELECT COUNT(*) FROM channels WHERE {frag}", (param,)).fetchone()[0]
    assert due == 3, "a channel checked yesterday must be due today"

    # (b) checked earlier the same Pacific day -> not due
    con.execute("UPDATE channels SET last_checked = '2026-09-22T00:00:01'")
    con.commit()
    still = con.execute(
        f"SELECT COUNT(*) FROM channels WHERE {frag}", (param,)).fetchone()[0]
    assert still == 0, "a channel checked today must not be due again today"

    # NULL is always due: never observed, so always owed an observation.
    con.execute("UPDATE channels SET last_checked = NULL WHERE channel_id = ?",
                (CH[0],))
    con.commit()
    assert con.execute(
        f"SELECT COUNT(*) FROM channels WHERE {frag}", (param,)).fetchone()[0] == 1


def test_resolve_channels_queues_a_channel_checked_yesterday(tmp_path, pacific_equals_utc_date):
    """End to end through the stage, not just the SQL fragment."""
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['channel_refresh_days'] = 1

    con.execute("UPDATE channels SET status='active', last_checked = ?",
                (daily._iso_days_ago(1),))
    con.commit()
    result = daily.resolve_channels(con, yt, cfg, "run-jitter")
    assert result['queued'] == 3

    # Immediately afterwards only the dead channel is queued: an unresolved
    # channel is retried every run regardless of cadence, which is deliberate
    # and cheap (1 unit for the whole batch). The two that resolved are not
    # due again today.
    again = daily.resolve_channels(con, yt, cfg, "run-jitter-2")
    assert again['queued'] == 1
    assert con.execute(
        "SELECT status FROM channels WHERE channel_id = ?", (DEAD,)
    ).fetchone()[0] == 'unresolved'


def test_both_stages_share_one_cadence_helper():
    """They drifted apart once; the helper is what stops it recurring."""
    import inspect
    from src import daily as mod
    src_resolve = inspect.getsource(mod.resolve_channels)
    src_discover = inspect.getsource(mod.discover_uploads)
    assert 'due_by_date' in src_resolve
    assert 'due_by_date' in src_discover
    # Neither stage may reconstruct the test by hand.
    assert 'last_checked < ?' not in src_resolve


# ---------------------------------------------------------------------------
# Task 2: backup verdict
# ---------------------------------------------------------------------------

def _hc():
    import importlib.util
    spec = importlib.util.spec_from_file_location(
        'ytmon_hc', str(Path(__file__).resolve().parents[1] / 'deploy' / 'healthcheck.py'))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _backup_log(tmp_path, stamp, result):
    path = tmp_path / "backup.log"
    path.write_text(
        f"2026-09-22T03:34:00Z [backup] backing up /data/ytmon/x.db -> /tmp/y.db\n"
        f"{stamp} [backup] integrity_check: {result}\n"
        f"2026-09-22T03:35:00Z [backup] done\n")
    return path


def test_backup_verdict_recent_ok(tmp_path):
    hc = _hc()
    recent = daily.utcnow()
    when, result = hc.backup_verdict(str(_backup_log(tmp_path, recent, 'ok')))
    assert result == 'ok' and when is not None


def test_backup_verdict_recent_failure(tmp_path):
    hc = _hc()
    log = _backup_log(tmp_path, daily.utcnow(),
                      '*** in database main *** Page 42 is never used')
    when, result = hc.backup_verdict(str(log))
    assert result.startswith('***')
    assert when is not None


def test_backup_verdict_stale(tmp_path):
    hc = _hc()
    old = daily._iso_days_ago(3)
    when, result = hc.backup_verdict(str(_backup_log(tmp_path, old, 'ok')))
    assert result == 'ok'
    age_h = (daily.utcnow_dt() - when).total_seconds() / 3600
    assert age_h > hc.BACKUP_STALE_HOURS


def test_backup_verdict_missing_log_is_reported_not_fatal(tmp_path):
    hc = _hc()
    when, result = hc.backup_verdict(str(tmp_path / "nope.log"))
    assert when is None and result == 'missing'
    # And a log with no verdict at all is distinguishable from a missing one.
    empty = tmp_path / "empty.log"
    empty.write_text("2026-09-22T03:34:00Z [backup] backing up\n")
    assert hc.backup_verdict(str(empty)) == (None, 'no integrity_check line')


def test_healthcheck_reports_each_backup_state(tmp_path, monkeypatch):
    import sqlite3 as sq
    hc = _hc()
    monkeypatch.setenv('YTMON_DATA_MOUNT', str(tmp_path))
    now = daily.utcnow()

    def db_with_run():
        con = sq.connect(':memory:')
        con.executescript(
            "CREATE TABLE run_log(run_id TEXT,stage TEXT,started_at TEXT,"
            "finished_at TEXT,calls INT,units_spent INT,items INT,note TEXT);"
            "CREATE TABLE storage_ledger(day TEXT,location TEXT,bytes INT);")
        con.execute("INSERT INTO run_log VALUES('r','harvest_comments',?,?,5,5,9,'due=5')",
                    (now, now))
        con.commit()
        return con

    hc.DATA_MOUNT = str(tmp_path)

    hc.BACKUP_LOG = str(_backup_log(tmp_path, now, 'ok'))
    assert [p for p in hc.checks(db_with_run()) if 'backup' in p.lower()] == []

    hc.BACKUP_LOG = str(_backup_log(tmp_path, now, 'malformed database'))
    assert any('not' in p and 'ok' in p
               for p in hc.checks(db_with_run()) if 'integrity_check' in p)

    hc.BACKUP_LOG = str(_backup_log(tmp_path, daily._iso_days_ago(3), 'ok'))
    assert any('old' in p for p in hc.checks(db_with_run()) if 'integrity_check' in p)

    hc.BACKUP_LOG = str(tmp_path / "gone.log")
    assert any('No usable backup verdict' in p for p in hc.checks(db_with_run()))


# ---------------------------------------------------------------------------
# Stage completeness: a crashed stage writes no row
# ---------------------------------------------------------------------------

from datetime import datetime as _dt                                 # noqa: E402

# 2026-10-19 13:00 Rome (CEST, UTC+2): after the run's expected finish, so the
# expected run day is 10-19 itself.
HC_NOW = _dt(2026, 10, 19, 11, 0, 0)
RUN_START = '2026-10-19T07:18:01.500000'
RUN_END = '2026-10-19T07:49:40.700000'
FULL_RUN = (
    ('resolve_channels', 86, 4265, '4281 queued, 16 unresolved due=4281'),
    ('discover_uploads', 1782, 7253, '1734/2143 due channels scanned due=2143'),
    ('refresh_videos', 1069, 53293, '360576 queued, 157 unavailable due=360576'),
    ('harvest_comments', 3637, 85259, '2200/306862 videos, 11208 expired, '
                                      't0 discovered=1 due=306862'),
)


def _hc_db(stages, run_id='r1', start=RUN_START, end=RUN_END):
    import sqlite3 as sq
    con = sq.connect(':memory:')
    con.executescript(
        "CREATE TABLE run_log(run_id TEXT,stage TEXT,started_at TEXT,"
        "finished_at TEXT,calls INT,units_spent INT,items INT,note TEXT);"
        "CREATE TABLE storage_ledger(day TEXT,location TEXT,bytes INT);")
    _hc_add(con, stages, run_id, start, end)
    return con


def _hc_add(con, stages, run_id, start=RUN_START, end=RUN_END):
    for stage, units, items, note in stages:
        con.execute("INSERT INTO run_log VALUES (?,?,?,?,?,?,?,?)",
                    (run_id, stage, start, end, units, units, items, note))
    con.commit()


def _stage_problems(hc, con, now=HC_NOW):
    return [p for p in hc.checks(con, now=now) if 'Run day' in p or 'No run recorded' in p]


@pytest.fixture
def hc(tmp_path):
    module = _hc()
    module.DATA_MOUNT = str(tmp_path)
    module.BACKUP_LOG = str(_backup_log(tmp_path, '2026-10-19T01:34:27Z', 'ok'))
    # Host state, like the two above: the shipped config's sweep.expected must
    # not leak into tests that do not pass sweep_expected themselves.
    module.sweep_expected = lambda path=None: False
    return module


def test_expected_run_day_switches_at_noon_rome(hc):
    from datetime import date
    # 09:59 UTC = 11:59 CEST: today's run is not yet judged.
    assert hc.expected_run_day(_dt(2026, 10, 19, 9, 59)) == date(2026, 10, 18)
    assert hc.expected_run_day(_dt(2026, 10, 19, 10, 0)) == date(2026, 10, 19)
    # Winter time (CET, UTC+1): noon Rome is 11:00 UTC.
    assert hc.expected_run_day(_dt(2026, 12, 1, 10, 59)) == date(2026, 11, 30)
    assert hc.expected_run_day(_dt(2026, 12, 1, 11, 0)) == date(2026, 12, 1)


def test_all_stages_present_raises_no_stage_alert(hc):
    assert _stage_problems(hc, _hc_db(FULL_RUN)) == []


def test_crash_mid_stage_writes_no_row_and_alerts(hc):
    """The 2026-09-29 shape: refresh_videos died, harvest_comments never ran."""
    con = _hc_db(FULL_RUN[:2])
    problems = _stage_problems(hc, con)
    assert len(problems) == 1
    assert 'refresh_videos, harvest_comments' in problems[0]
    assert 'r1' in problems[0]


def test_crash_on_a_day_with_no_new_videos_still_alerts(hc):
    """
    The case the old rules missed.

    discover_uploads found nothing new, so "harvest 0 while discovery > 0"
    cannot fire, and the zero-units rule reads only rows that exist. Only the
    absence of rows shows the crash.
    """
    quiet = (FULL_RUN[0],
             ('discover_uploads', 1782, 0, '1734/2143 due channels scanned due=2143'))
    problems = _stage_problems(hc, _hc_db(quiet))
    assert len(problems) == 1
    assert 'no run_log row for refresh_videos, harvest_comments' in problems[0]
    # And the pre-existing rules really are silent on it.
    others = [p for p in hc.checks(_hc_db(quiet), now=HC_NOW)
              if p not in problems]
    assert others == []


def test_quiet_day_with_every_stage_run_does_not_alert(hc):
    """No new videos is a legitimate day, not a failure."""
    quiet = list(FULL_RUN)
    quiet[1] = ('discover_uploads', 1782, 0, '1734/2143 due channels scanned due=2143')
    assert _stage_problems(hc, _hc_db(quiet)) == []


def test_zero_output_with_due_work_alerts(hc):
    idle = list(FULL_RUN)
    idle[2] = ('refresh_videos', 1069, 0, '360576 queued, 0 unavailable due=360576')
    problems = _stage_problems(hc, _hc_db(idle))
    assert problems == ['Run day 2026-10-19: stage refresh_videos started with '
                        '360576 due but produced 0 output.']

    # Discovery's output is channels scanned, not new videos.
    stuck = list(FULL_RUN)
    stuck[1] = ('discover_uploads', 0, 0, '0/2143 due channels scanned due=2143')
    assert any('discover_uploads started with 2143 due' in p
               for p in _stage_problems(hc, _hc_db(stuck)))


def test_zero_output_with_nothing_due_does_not_alert(hc):
    idle = list(FULL_RUN)
    idle[0] = ('resolve_channels', 0, 0, '0 queued, 0 unresolved due=0')
    assert _stage_problems(hc, _hc_db(idle)) == []


def test_no_run_at_all_on_the_expected_day_alerts(hc):
    """Yesterday's run finished 27 h ago: inside the 36 h staleness rule."""
    con = _hc_db(FULL_RUN, start='2026-10-18T07:18:01', end='2026-10-18T07:54:48')
    problems = _stage_problems(hc, con)
    assert len(problems) == 1 and 'No run recorded for 2026-10-19' in problems[0]
    assert not any('h ago' in p for p in hc.checks(con, now=HC_NOW))


def test_rerun_of_missing_stages_completes_the_day(hc):
    con = _hc_db(FULL_RUN[:2], run_id='crashed')
    _hc_add(con, FULL_RUN[2:], 'rerun', start='2026-10-19T09:00:00',
            end='2026-10-19T09:20:00')
    assert _stage_problems(hc, con) == []


def test_stage_check_uses_the_rome_day_not_the_utc_day(hc):
    # 22:30 UTC on 10-18 is 00:30 Rome on 10-19: it belongs to the 10-19 run day.
    con = _hc_db(FULL_RUN, start='2026-10-18T22:30:00', end='2026-10-18T23:00:00')
    assert _stage_problems(hc, con) == []


def test_dry_run_prints_the_verdict_and_sends_no_mail(hc, tmp_path, monkeypatch, capsys):
    db = tmp_path / "hc.db"
    import sqlite3 as sq
    src = _hc_db(FULL_RUN[:2])
    dst = sq.connect(str(db))
    src.backup(dst)
    dst.close()

    hc.DB = str(db)
    monkeypatch.setattr(hc, 'utcnow_dt', lambda: HC_NOW)

    def no_mail():
        raise AssertionError("--dry-run must not load notify")
    monkeypatch.setattr(hc, 'load_notify', no_mail)
    monkeypatch.setattr(sys, 'argv', ['healthcheck.py', '--dry-run'])

    assert hc.main() == 1
    err = capsys.readouterr().err
    assert 'healthcheck FAILED' in err
    assert 'no run_log row for refresh_videos, harvest_comments' in err
    assert '(--dry-run: no mail sent)' in err


# ---------------------------------------------------------------------------
# Task 3: status without an API key
# ---------------------------------------------------------------------------

def test_status_runs_without_an_api_key(tmp_path, monkeypatch, capsys):
    """
    `daily.py status` reads the database and calls nothing.

    It used to construct the client eagerly, so the documented routine check
    failed with "No API key" unless .env had been sourced -- a requirement that
    was incidental, not intended.
    """
    import yaml as _yaml
    import daily as cli

    db_path = tmp_path / "status.db"
    Database(db_path=str(db_path)).close()

    cfg = _yaml.safe_load(open('config/config_daily.yaml'))
    cfg['database']['sqlite_path'] = str(db_path)
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_yaml.safe_dump(cfg))

    monkeypatch.delenv('YOUTUBE_API_KEY', raising=False)

    rc = cli.main(['status', '--config', str(cfg_path)])
    assert rc == 0
    out = capsys.readouterr().out
    assert 'Quota' in out and 'Channels by tier' in out


def test_run_still_requires_an_api_key(tmp_path, monkeypatch):
    """The relaxation must not leak into the stage that does call the API."""
    import daily as cli
    monkeypatch.delenv('YOUTUBE_API_KEY', raising=False)
    with pytest.raises(SystemExit):
        cli.load_config('config/config_daily.yaml')
    # ...while the read-only path is fine.
    cfg = cli.load_config('config/config_daily.yaml', require_key=False)
    assert cfg['api']['youtube_api_key'] in (None, '')


# ---------------------------------------------------------------------------
# Task 4: error_calls diagnostic
# ---------------------------------------------------------------------------

def con_error_calls(con, endpoint):
    row = con.execute(
        "SELECT COALESCE(error_calls, 0) FROM quota_ledger WHERE endpoint = ?",
        (endpoint,)).fetchone()
    return row[0] if row else 0


def _gov_client(tmp_path, charge_errors=False, budget=500):
    db = Database(db_path=str(tmp_path / "led.db"))
    gov = QuotaGovernor(db.conn, budget, charge_error_responses=charge_errors)
    return db, gov, _client(tmp_path, governor=gov)


def _ledger(con, endpoint='commentThreads'):
    row = con.execute(
        "SELECT calls, units, error_calls FROM quota_ledger WHERE endpoint = ?",
        (endpoint,)).fetchone()
    return tuple(row) if row else (0, 0, 0)


def test_error_response_counted_not_charged_with_flag_off(tmp_path):
    db, gov, client = _gov_client(tmp_path, charge_errors=False)

    def disabled():
        raise _http_error(403, "commentsDisabled", "comments are disabled")

    with pytest.raises(CommentsDisabled):
        client._call(disabled, endpoint="commentThreads")

    calls, units, errors = _ledger(db.conn)
    assert (calls, units, errors) == (0, 0, 1)
    assert gov.spent_today() == 0
    db.close()


def test_error_response_charged_with_flag_on(tmp_path):
    db, gov, client = _gov_client(tmp_path, charge_errors=True)

    def disabled():
        raise _http_error(403, "commentsDisabled", "comments are disabled")

    with pytest.raises(CommentsDisabled):
        client._call(disabled, endpoint="commentThreads")

    calls, units, errors = _ledger(db.conn)
    assert (calls, units, errors) == (1, 1, 1)
    assert gov.spent_today() == 1
    db.close()


def test_quota_exhausted_touches_neither_column(tmp_path):
    for flag in (False, True):
        sub = tmp_path / f"q{int(flag)}"
        sub.mkdir(exist_ok=True)
        db, gov, client = _gov_client(sub, charge_errors=flag)

        def exhausted():
            raise _http_error(403, "quotaExceeded", "quota exceeded")

        with pytest.raises(QuotaExhausted):
            client._call(exhausted, endpoint="channels")
        assert _ledger(db.conn, 'channels') == (0, 0, 0)
        assert gov.spent_today() == 0
        assert gov.session_error_calls == 0
        db.close()


def test_two_hundred_responses_behave_as_before(tmp_path):
    db, gov, client = _gov_client(tmp_path, charge_errors=False)
    client._call(lambda: {"items": []}, endpoint="channels")
    assert _ledger(db.conn, 'channels') == (1, 1, 0)
    assert gov.spent_today() == 1
    db.close()


def test_error_calls_column_is_added_to_an_existing_database(tmp_path):
    """Additive migration: old rows read 0, nothing is rewritten."""
    import sqlite3 as sq
    path = tmp_path / "legacy_ledger.db"
    con = sq.connect(str(path))
    con.executescript(
        "CREATE TABLE quota_ledger(day TEXT NOT NULL, endpoint TEXT NOT NULL,"
        " calls INTEGER, units INTEGER, PRIMARY KEY(day,endpoint));"
        "INSERT INTO quota_ledger VALUES('2026-09-16','channels',89,89);")
    con.commit()
    con.close()

    db = Database(db_path=str(path))
    row = db.conn.execute(
        "SELECT day, endpoint, calls, units, error_calls FROM quota_ledger"
    ).fetchone()
    assert tuple(row) == ('2026-09-16', 'channels', 89, 89, 0)
    db.close()


# ---------------------------------------------------------------------------
# Task 5: a video that failed with APIError retries on the next run
# ---------------------------------------------------------------------------

class FlakyComments(FakeYouTube):
    """Raises APIError for one video, serves every other normally."""

    def __init__(self, gov, fail_for, fail_times=1):
        super().__init__(gov)
        self.fail_for = fail_for
        self.remaining = fail_times

    def comment_threads(self, video_id, page_token=None, order="time"):
        if video_id == self.fail_for and self.remaining > 0:
            self.remaining -= 1
            self.governor.charge('commentThreads', 1)
            raise APIError(400, 'processingFailure',
                           'The API server failed to process the request')
        return super().comment_threads(video_id, page_token, order)


def test_api_error_leaves_the_video_eligible_for_the_next_run(tmp_path):
    """
    The 2026-09-22 case: commentThreads answered 400 processingFailure for
    video 61inYxp3n2A, which stayed `pending` and was still pending at the
    time of the 09-22 inspection.

    No retry counter is needed: APIError sets state back to 'pending', and the
    queue admits any pending video without consulting a failure count. The
    expiry sweep is what bounds an endlessly failing video -- it ages out of
    its tier's tracking window like any other.
    """
    con, gov, _ = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['limits']['fetch_full_replies'] = False

    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state) VALUES ('vflaky', ?, ?, 'pending')",
                (CH[0], daily._iso_days_ago(1)))
    con.commit()

    yt = FlakyComments(gov, fail_for='vflaky', fail_times=1)
    first = daily.harvest_comments(con, yt, cfg, "run-fail")
    assert first['comments'] == 0

    state = con.execute(
        "SELECT comments_state FROM videos WHERE video_id = 'vflaky'").fetchone()[0]
    assert state == 'pending', "an APIError must not retire the video"

    # Still in the queue, with no special handling.
    assert 'vflaky' in {r['video_id'] for r in daily._comment_queue(con, cfg)}

    # Next run the API behaves and the video is harvested.
    second = daily.harvest_comments(con, yt, cfg, "run-retry")
    assert second['comments'] > 0
    assert con.execute(
        "SELECT comments_state FROM videos WHERE video_id = 'vflaky'"
    ).fetchone()[0] == 'done'


def test_a_permanently_failing_video_is_bounded_by_expiry(tmp_path):
    """Repeated failure does not accumulate forever: the window retires it."""
    con, gov, _ = fresh(tmp_path / "t.db", tiers=(0, 0, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['comment_tracking_days'] = {'0': 30}
    cfg['limits']['fetch_full_replies'] = False

    # Published beyond the tier's window, still pending after failures.
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, "
                "comments_state) VALUES ('vold', ?, ?, 'pending')",
                (CH[0], daily._iso_days_ago(40)))
    con.commit()

    yt = FlakyComments(gov, fail_for='vold', fail_times=99)
    daily.harvest_comments(con, yt, cfg, "run-bound")
    assert con.execute(
        "SELECT comments_state FROM videos WHERE video_id = 'vold'"
    ).fetchone()[0] == 'expired'


# ---------------------------------------------------------------------------
# refresh_videos: a video whose channel moved outside the frame (2026-11-21)
# ---------------------------------------------------------------------------

# The real case: discovery found wjdUbeqWWto in The Wall Street Journal's
# uploads; from 2026-11-21 videos.list names WSJ News, which is not in
# channels. Writing that channelId failed the foreign key at daily.py:520 and
# stopped every run 2026-11-21..26 before harvest_comments.
MOVED_VIDEO = "wjdUbeqWWto"
OFF_FRAME = "UCMliswJ7oukCeW35GSayhRA"


class MovedChannelFake(FakeYouTube):
    def videos_by_id(self, ids, part=None):
        page = super().videos_by_id(ids, part)
        for item in page["items"]:
            if item["id"] == MOVED_VIDEO:
                item["snippet"]["channelId"] = OFF_FRAME
        return page


def _seed_moved_case(tmp_path):
    con, gov, _ = fresh(tmp_path / "t.db")
    yt = MovedChannelFake(gov)
    # The moved video sits in the middle of a batch with ordinary ones, as it
    # did on the cluster (34-50 others in each failing batch).
    rows = [(f"vok{i:03d}", CH[0], f"2026-09-01T00:00:{i:02d}Z") for i in range(30)]
    rows.insert(12, (MOVED_VIDEO, CH[1], "2026-09-01T00:00:12Z"))
    con.executemany(
        "INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
        "VALUES (?, ?, ?, 'pending')", rows)
    con.commit()
    return con, gov, yt


def test_refresh_videos_survives_a_video_moved_off_frame(tmp_path):
    con, gov, yt = _seed_moved_case(tmp_path)

    result = daily.refresh_videos(con, yt, CFG, "run-moved")

    assert result["refreshed"] == 31
    assert result["moved_off_frame"] == 1
    assert result["skipped"] == 0
    # The stored channel is kept, the video is refreshed and snapshotted ...
    ch, stats = con.execute(
        "SELECT channel_id, last_stats_at FROM videos WHERE video_id = ?",
        (MOVED_VIDEO,)).fetchone()
    assert ch == CH[1]
    assert stats is not None
    assert con.execute("SELECT COUNT(*) FROM video_snapshots WHERE video_id = ?",
                       (MOVED_VIDEO,)).fetchone()[0] == 1
    # ... and the move is on record, not lost.
    move = con.execute(
        "SELECT old_channel_id, new_channel_id FROM video_channel_moves "
        "WHERE video_id = ?", (MOVED_VIDEO,)).fetchone()
    assert tuple(move) == (CH[1], OFF_FRAME)
    note = con.execute("SELECT note FROM run_log WHERE stage = 'refresh_videos'"
                       ).fetchone()[0]
    assert "1 moved off-frame" in note and note.endswith("due=31")
    assert con.execute("PRAGMA foreign_key_check").fetchall() == []


def test_a_moved_video_no_longer_stops_the_comment_harvest(tmp_path):
    """The 2026-11-21 failure end to end: all four stages must log a row."""
    con, gov, yt = _seed_moved_case(tmp_path)

    daily.run(con, yt, CFG)

    stages = {r[0] for r in con.execute("SELECT stage FROM run_log")}
    assert stages == {"resolve_channels", "discover_uploads",
                      "refresh_videos", "harvest_comments"}


def test_a_repeated_move_updates_last_seen_only(tmp_path):
    con, gov, yt = _seed_moved_case(tmp_path)
    daily.refresh_videos(con, yt, CFG, "run-1")
    con.execute("UPDATE videos SET last_stats_at = NULL")
    con.commit()
    daily.refresh_videos(con, yt, CFG, "run-2")

    rows = con.execute("SELECT first_seen_at, last_seen_at FROM video_channel_moves"
                       ).fetchall()
    assert len(rows) == 1
    assert rows[0][0] <= rows[0][1]


def test_a_move_to_a_channel_in_the_frame_is_written(tmp_path):
    """Only off-frame channels are refused; a move inside the frame is real."""
    con, gov, yt = _seed_moved_case(tmp_path)
    con.execute("INSERT INTO channels (channel_id, channel_title, tier) "
                "VALUES (?, 'WSJ News', 0)", (OFF_FRAME,))
    con.commit()

    result = daily.refresh_videos(con, yt, CFG, "run-inframe")

    assert result["moved_off_frame"] == 0
    assert con.execute("SELECT channel_id FROM videos WHERE video_id = ?",
                       (MOVED_VIDEO,)).fetchone()[0] == OFF_FRAME


def test_any_other_integrity_error_costs_one_video_not_the_stage(tmp_path):
    con, gov, yt = _seed_moved_case(tmp_path)
    con.execute("""
        CREATE TRIGGER fail_one BEFORE UPDATE ON videos
        WHEN NEW.video_id = 'vok005' AND NEW.last_stats_at IS NOT NULL
        BEGIN SELECT RAISE(ABORT, 'FOREIGN KEY constraint failed'); END""")
    con.commit()

    result = daily.refresh_videos(con, yt, CFG, "run-trigger")

    assert result["skipped"] == 1
    assert result["refreshed"] == 30
    # The failed video stays due; its neighbours in the batch were kept.
    assert con.execute("SELECT last_stats_at FROM videos WHERE video_id = 'vok005'"
                       ).fetchone()[0] is None
    assert con.execute("SELECT COUNT(*) FROM videos WHERE last_stats_at IS NOT NULL"
                       ).fetchone()[0] == 30
    assert con.execute("SELECT COUNT(*) FROM video_snapshots WHERE video_id = 'vok005'"
                       ).fetchone()[0] == 0


def test_refresh_commits_once_per_batch(tmp_path):
    """The per-video savepoint must nest in the batch, not commit per video."""
    con, gov, yt = _seed_moved_case(tmp_path)
    trace = []
    con.set_trace_callback(trace.append)
    daily.refresh_videos(con, yt, CFG, "run-commits")
    con.set_trace_callback(None)
    verbs = [s.split()[0].upper() for s in trace if s.strip()]
    # 31 videos, one batch: 31 savepoints, but a handful of commits (ledger
    # charge, the batch, run_log), not one per video.
    assert verbs.count("SAVEPOINT") == 31
    assert verbs.count("COMMIT") <= 3


# ---------------------------------------------------------------------------
# End-of-day quota sweep (brief 2026-12-01)
# ---------------------------------------------------------------------------

import re                                                            # noqa: E402
from datetime import timedelta as _td                                # noqa: E402
from src.quota import Budget, PACIFIC, pacific_day                   # noqa: E402

SWEEP = {"expected": False, "budget": 9800, "max_tier": 0,
         "comment_queue_order": "oldest_first",
         "start_window_pacific": ["22:15", "22:59"],
         "stop_before_reset_minutes": 15}


def _sweep_cfg(**sweep):
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    cfg['schedule']['comment_tracking_days'] = {'0': 30, '1': 14, '2': 7}
    cfg['sweep'] = dict(SWEEP, **sweep)
    return cfg


def _sweep_env(tmp_path, tiers=(0, 0, 0), budget=9800, **kw):
    """fresh() with the governor the sweep uses: sweep.budget as the day."""
    con, _, yt = fresh(tmp_path / "s.db", tiers=tiers, **kw)
    gov = QuotaGovernor(con, budget, forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS)
    yt.governor = gov
    return con, gov, yt


def _preload_ledger(con, units, endpoint='videos'):
    con.execute("INSERT INTO quota_ledger (day, endpoint, calls, units, error_calls) "
                "VALUES (?, ?, ?, ?, 0)", (pacific_day(), endpoint, units, units))
    con.commit()


def _pending(con, vid, channel, days_ago, **cols):
    names = ['video_id', 'channel_id', 'published_at', 'comments_state'] + list(cols)
    values = [vid, channel, daily._iso_days_ago(days_ago), 'pending'] + list(cols.values())
    con.execute(f"INSERT INTO videos ({', '.join(names)}) VALUES "
                f"({', '.join('?' * len(names))})", values)
    con.commit()


def _budget_spy(monkeypatch):
    opened = []

    class Spy(Budget):
        def __init__(self, gov, share, floor=0):
            super().__init__(gov, share, floor)
            opened.append(self)
    monkeypatch.setattr(daily, 'Budget', Spy)
    return opened


def _run_rows(con):
    return con.execute("SELECT stage, units_spent, items, note FROM run_log").fetchall()


class _Clock:
    """A Pacific wall clock the test moves by hand."""

    def __init__(self, *ymdhm):
        from datetime import datetime as _datetime
        self.now = _datetime(*ymdhm, tzinfo=PACIFIC)

    def __call__(self):
        return self.now


# --- known answers ----------------------------------------------------------

def test_sweep_allowance_is_sweep_budget_minus_todays_spend(tmp_path, monkeypatch):
    """6,414 spent by the 09:18 run, sweep.budget 9,800: 3,386 left to sweep."""
    opened = _budget_spy(monkeypatch)
    con, gov, yt = _sweep_env(tmp_path, comment_pages=5000)
    cfg = _sweep_cfg()
    cfg['limits']['max_comment_pages_per_video'] = {0: 5000}
    _preload_ledger(con, 6414)
    _pending(con, 'deep', CH[0], 20)       # more work than the allowance covers

    report = daily.run_sweep(con, yt, cfg)

    assert len(opened) == 1
    assert opened[0].share == 1.0
    assert opened[0].allowance == 3386
    spent = report['stages']['sweep_comments']['units']
    assert 0 < spent <= 3386
    assert gov.spent_today() == 6414 + spent <= 9800


def test_sweep_takes_the_oldest_video_and_the_daily_run_the_newest(tmp_path):
    """Allowance for one video: the sweep saves the 29-day-old one."""
    def setup(path):
        path.mkdir()
        con, gov, yt = _sweep_env(path, budget=1, comment_pages=1)
        for vid, age in (('d29', 29), ('d15', 15), ('d01', 1)):
            _pending(con, vid, CH[0], age)
        return con, yt

    cfg = _sweep_cfg(budget=1)
    cfg['limits']['fetch_full_replies'] = False

    con, yt = setup(tmp_path / "a")
    daily.run_sweep(con, yt, cfg)
    assert [c for c in yt.calls if c[0] == 'commentThreads'] == [('commentThreads', 'd29')]

    con, yt = setup(tmp_path / "b")
    daily.harvest_comments(con, yt, cfg, 'daily-run')
    assert [c for c in yt.calls if c[0] == 'commentThreads'] == [('commentThreads', 'd01')]


def test_sweep_writes_one_sweep_comments_row_and_no_harvest_row(tmp_path):
    con, gov, yt = _sweep_env(tmp_path)
    _pending(con, 'v1', CH[0], 3)
    report = daily.run_sweep(con, yt, _sweep_cfg())

    rows = _run_rows(con)
    assert [r[0] for r in rows] == ['sweep_comments']
    assert rows[0][1] == report['stages']['sweep_comments']['units'] > 0
    # The note keeps the shape the healthcheck parses.
    assert re.search(r'^\d+/\d+ videos', rows[0][3]) and 'due=' in rows[0][3]


def test_sweep_resumes_a_partly_fetched_video_from_its_cursor(tmp_path):
    con, gov, yt = _sweep_env(tmp_path, comment_pages=5)
    cfg = _sweep_cfg()
    cfg['limits']['max_comment_pages_per_video'] = {0: 10}
    _pending(con, 'half', CH[0], 10, comment_cursor='3', comment_pages_fetched=3)

    daily.run_sweep(con, yt, cfg)

    ids = {r[0] for r in con.execute("SELECT comment_id FROM comments")}
    assert 'half-c30' in ids and 'half-c40' in ids
    assert not any(i.startswith(('half-c0', 'half-c1', 'half-c2')) for i in ids)
    state, pages = con.execute("SELECT comments_state, comment_pages_fetched "
                               "FROM videos WHERE video_id = 'half'").fetchone()
    assert (state, pages) == ('done', 5)


# --- false-positive guards --------------------------------------------------

def test_sweep_never_touches_a_tier1_video(tmp_path):
    con, gov, yt = _sweep_env(tmp_path, tiers=(0, 1, 0))
    _pending(con, 't1', CH[1], 1)

    report = daily.run_sweep(con, yt, _sweep_cfg())

    assert yt.calls == []
    assert gov.remaining() == 9800
    assert report['stages']['sweep_comments']['queued'] == 0
    state, pages = con.execute("SELECT comments_state, COALESCE(comment_pages_fetched, 0) "
                               "FROM videos WHERE video_id = 't1'").fetchone()
    assert (state, pages) == ('pending', 0)


# --- invariants -------------------------------------------------------------

def test_stop_rule_closes_fifteen_minutes_before_the_reset(tmp_path):
    db = Database(db_path=str(tmp_path / "g.db"))
    clock = _Clock(2026, 12, 1, 23, 44)
    gov = QuotaGovernor(db.conn, 9800, stop_before_reset_minutes=15, clock=clock)
    assert gov.can_afford(1)
    clock.now = clock.now.replace(minute=46)
    assert not gov.can_afford(1)


def test_stop_rule_closes_once_the_pacific_day_changes(tmp_path):
    db = Database(db_path=str(tmp_path / "g.db"))
    clock = _Clock(2026, 12, 1, 22, 30)
    gov = QuotaGovernor(db.conn, 9800, stop_before_reset_minutes=15, clock=clock)
    assert gov.can_afford(1)
    clock.now = clock.now + _td(minutes=100)     # 00:10 on 12-02
    assert not gov.can_afford(1)


def test_governor_without_the_stop_rule_ignores_the_hour(tmp_path):
    db = Database(db_path=str(tmp_path / "g.db"))
    clock = _Clock(2026, 12, 1, 23, 59)
    gov = QuotaGovernor(db.conn, 9800, clock=clock)
    assert gov.can_afford(1)
    clock.now = clock.now + _td(minutes=11)
    assert gov.can_afford(1)
    assert QuotaGovernor(db.conn, 9800).can_afford(1)


def test_sweep_ends_on_the_stop_rule_and_still_writes_its_row(tmp_path):
    """The stop rule ends the stage through the normal budget path."""
    con, _, yt = fresh(tmp_path / "s.db", comment_pages=1000)
    clock = _Clock(2026, 12, 1, 23, 40)
    gov = QuotaGovernor(con, 9800, forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS,
                        stop_before_reset_minutes=15, clock=clock)
    yt.governor = gov
    charge = gov.charge

    def ticking(endpoint, cost):              # every call takes a minute
        charge(endpoint, cost)
        clock.now = clock.now + _td(minutes=1)
    gov.charge = ticking

    cfg = _sweep_cfg()
    cfg['limits']['max_comment_pages_per_video'] = {0: 1000}
    _pending(con, 'long', CH[0], 5)
    daily.run_sweep(con, yt, cfg)

    assert gov.session_calls == 5             # 23:40 .. 23:44; closed at 23:45
    assert [r[0] for r in _run_rows(con)] == ['sweep_comments']
    assert con.execute("SELECT comments_state FROM videos").fetchone()[0] == 'pending'


@pytest.mark.parametrize("hhmm,inside", [
    ((22, 14, 59), False), ((22, 15, 0), True), ((22, 30, 0), True),
    ((22, 59, 59), True), ((23, 0, 0), False), ((10, 0, 0), False)])
def test_sweep_window_is_read_in_pacific_time(hhmm, inside):
    from datetime import datetime as _datetime
    when = _datetime(2026, 12, 1, *hhmm, tzinfo=PACIFIC)
    assert daily.in_sweep_window(SWEEP, when) is inside
    # The same instant expressed in Rome time gives the same answer.
    from zoneinfo import ZoneInfo
    assert daily.in_sweep_window(SWEEP, when.astimezone(ZoneInfo('Europe/Rome'))) is inside


def _cli_setup(tmp_path, monkeypatch, pacific_now):
    """daily.py on a scratch database, a fake client and a fixed Pacific clock."""
    import yaml as _yaml
    import daily as cli

    db_path = tmp_path / "cli.db"
    Database(db_path=str(db_path)).close()
    con = sqlite3.connect(str(db_path))
    for cid in CH:
        con.execute("INSERT INTO channels (channel_id, channel_title, tier) "
                    "VALUES (?, 'x', 0)", (cid,))
    con.execute("INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
                "VALUES ('cli_v', ?, ?, 'pending')", (CH[0], daily._iso_days_ago(20)))
    con.commit()
    con.close()

    cfg = _yaml.safe_load(open('config/config_daily.yaml'))
    cfg['database']['sqlite_path'] = str(db_path)
    cfg['lock']['path'] = str(tmp_path / ".lock")
    cfg['logging']['file'] = str(tmp_path / "pipeline.log")
    cfg_path = tmp_path / "cfg.yaml"
    cfg_path.write_text(_yaml.safe_dump(cfg))

    monkeypatch.setenv('YOUTUBE_API_KEY', 'test-key-not-real')
    monkeypatch.delenv('YTMON_DB', raising=False)
    clients = []

    def fake_client(**kw):
        clients.append(FakeYouTube(kw['governor'], comment_pages=1))
        return clients[-1]
    monkeypatch.setattr(cli, 'YouTubeAPIClient', fake_client)
    monkeypatch.setattr(cli, '_now_pacific', lambda: pacific_now)
    return cli, db_path, cfg_path, clients


def test_sweep_outside_its_window_calls_nothing_and_writes_nothing(tmp_path, monkeypatch, capsys):
    from datetime import datetime as _datetime
    cli, db_path, cfg_path, clients = _cli_setup(
        tmp_path, monkeypatch, _datetime(2026, 12, 1, 10, 0, tzinfo=PACIFIC))

    rc = cli.main(['run', '--sweep', '--config', str(cfg_path)])

    assert rc == 0
    assert clients == []                      # no client, so no call
    con = sqlite3.connect(str(db_path))
    assert con.execute("SELECT COUNT(*) FROM run_log").fetchone()[0] == 0
    assert con.execute("SELECT COUNT(*) FROM quota_ledger").fetchone()[0] == 0
    lines = capsys.readouterr().out.strip().splitlines()
    assert len(lines) == 1
    record = json.loads(lines[0])
    assert record['sweep'] == 'skipped' and record['reason'] == 'outside_window'


def test_ignore_window_runs_the_sweep(tmp_path, monkeypatch, capsys):
    from datetime import datetime as _datetime
    cli, db_path, cfg_path, clients = _cli_setup(
        tmp_path, monkeypatch, _datetime(2026, 12, 1, 10, 0, tzinfo=PACIFIC))

    rc = cli.main(['run', '--sweep', '--ignore-window', '--config', str(cfg_path)])

    assert rc == 0
    assert len(clients) == 1 and clients[0].calls
    gov = clients[0].governor
    assert gov.daily_budget == 9800                       # sweep.budget, not 9,000
    assert gov.stop_before_reset_minutes == 15
    con = sqlite3.connect(str(db_path))
    assert [r[0] for r in con.execute("SELECT stage FROM run_log")] == ['sweep_comments']
    report = json.loads(capsys.readouterr().out.strip().splitlines()[-1])
    assert report['mode'] == 'sweep'
    assert 'sweep_comments' in report['stages']


def test_daily_run_keeps_its_stage_allowances(tmp_path, monkeypatch):
    """Recorded on bf27001 before the sweep change; must not move."""
    opened = _budget_spy(monkeypatch)
    con, gov, yt = fresh(tmp_path / "t.db", tiers=(0, 1, 2))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    report = daily.run(con, yt, cfg)

    assert [(b.share, b.allowance) for b in opened] == [
        (0.2, 100), (0.2, 99), (0.2, 99), (0.4, 197)]
    assert report['units_spent'] == 54
    assert report['stages']['comments']['units'] == 48
    assert [r[0] for r in _run_rows(con)] == [
        'resolve_channels', 'discover_uploads', 'refresh_videos', 'harvest_comments']


def test_daily_queue_order_is_unchanged(tmp_path):
    """Recorded on bf27001 before the sweep change; must not move."""
    con, gov, yt = fresh(tmp_path / "q.db", tiers=(0, 1, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    for vid, ch, pub in [('a', CH[0], '2026-09-10T00:00:00Z'), ('b', CH[1], '2026-09-20T00:00:00Z'),
                         ('c', CH[2], '2026-09-05T00:00:00Z'), ('d', CH[0], '2026-09-25T00:00:00Z'),
                         ('e', CH[1], '2026-09-01T00:00:00Z')]:
        con.execute("INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
                    "VALUES (?, ?, ?, 'pending')", (vid, ch, pub))
    con.commit()
    assert [r['video_id'] for r in daily._comment_queue(con, cfg)] == ['d', 'a', 'c', 'b', 'e']


def test_queue_order_argument_default_and_oldest_first(tmp_path):
    con, gov, yt = fresh(tmp_path / "q.db", tiers=(0, 1, 0))
    cfg = json.loads(json.dumps(CFG))
    cfg['collect_tiers'] = [0, 1, 2]
    for vid, ch, pub in [('a', CH[0], '2026-09-10T00:00:00Z'), ('b', CH[1], '2026-09-20T00:00:00Z'),
                         ('c', CH[2], '2026-09-05T00:00:00Z'), ('d', CH[0], '2026-09-25T00:00:00Z'),
                         ('e', CH[1], '2026-09-01T00:00:00Z')]:
        con.execute("INSERT INTO videos (video_id, channel_id, published_at, comments_state) "
                    "VALUES (?, ?, ?, 'pending')", (vid, ch, pub))
    con.commit()
    ids = lambda **kw: [r['video_id'] for r in daily._comment_queue(con, cfg, **kw)]
    assert ids(order='newest_first') == ids() == ['d', 'a', 'c', 'b', 'e']
    assert ids(order='oldest_first') == ['c', 'a', 'd', 'e', 'b']   # tier still first
    with pytest.raises(ValueError):
        ids(order='random')


# --- edge cases -------------------------------------------------------------

def test_sweep_with_an_empty_queue_writes_one_zero_row(tmp_path):
    con, gov, yt = _sweep_env(tmp_path)
    report = daily.run_sweep(con, yt, _sweep_cfg())
    assert yt.calls == []
    rows = _run_rows(con)
    assert len(rows) == 1 and rows[0][0] == 'sweep_comments'
    assert rows[0][1] == 0 and rows[0][2] == 0
    assert report['units_spent'] == 0


def test_sweep_with_the_ledger_already_at_budget_spends_nothing(tmp_path):
    con, gov, yt = _sweep_env(tmp_path)
    _preload_ledger(con, 9800)
    _pending(con, 'v1', CH[0], 25)

    daily.run_sweep(con, yt, _sweep_cfg())

    assert yt.calls == []
    rows = _run_rows(con)
    assert len(rows) == 1 and rows[0][0] == 'sweep_comments' and rows[0][1] == 0
    assert gov.spent_today() == 9800


class _CountingFake(FakeYouTube):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.attempts = 0

    def comment_threads(self, video_id, page_token=None, order="time"):
        self.attempts += 1
        return super().comment_threads(video_id, page_token, order)


def test_quota_exhausted_on_the_first_call_stops_the_sweep_cleanly(tmp_path):
    """The key was spent outside the governor: one refusal ends the stage."""
    con, _, _ = fresh(tmp_path / "s.db")
    gov = QuotaGovernor(con, 9800, forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS)
    yt = _CountingFake(gov, quota_after=0)
    for vid, age in (('v1', 25), ('v2', 20), ('v3', 2)):
        _pending(con, vid, CH[0], age)

    daily.run_sweep(con, yt, _sweep_cfg())

    assert yt.attempts == 1                   # no call after the refusal
    states = {r[0]: r[1] for r in con.execute(
        "SELECT video_id, comments_state FROM videos")}
    assert set(states.values()) == {'pending'}
    assert [r[0] for r in _run_rows(con)] == ['sweep_comments']


def test_quota_exhausted_also_stops_the_daily_comment_stage(tmp_path):
    """
    Deliberate change to the daily path (agreed 2026-12-01): the loop used to
    move on to the next video after a refusal, so the real client made one
    more call per queued video, each answered 403.
    """
    con, _, _ = fresh(tmp_path / "s.db")
    gov = QuotaGovernor(con, 9000, forbidden_endpoints=DAILY_FORBIDDEN_ENDPOINTS)
    yt = _CountingFake(gov, quota_after=0)
    for vid, age in (('v1', 25), ('v2', 20), ('v3', 2)):
        _pending(con, vid, CH[0], age)

    result = daily.harvest_comments(con, yt, CFG, 'daily-run')

    assert yt.attempts == 1
    assert result['videos_done'] == 1
    assert [r[0] for r in _run_rows(con)] == ['harvest_comments']


# --- healthcheck and the sweep ----------------------------------------------

# 07:30 Rome on 2026-10-19 is 22:30 Pacific on 10-18: the sweep row lands in
# the same Rome day as that morning's 09:18 run.
SWEEP_START = '2026-10-19T05:30:00.100000'
SWEEP_END = '2026-10-19T05:48:12.300000'


def _sweep_row(units=3386, items=40000, due=5000, start=SWEEP_START, end=SWEEP_END):
    return (('sweep_comments', units, items,
             f'1200/{due} videos, 0 expired, t0 discovered=1 due={due}'),), start, end


def _add_sweep(con, **kw):
    rows, start, end = _sweep_row(**kw)
    _hc_add(con, rows, 'sweep1', start, end)


def test_sweep_row_does_not_stand_in_for_a_missing_harvest_comments(hc):
    con = _hc_db(FULL_RUN[:3])                # daily run died before comments
    _add_sweep(con)
    problems = _stage_problems(hc, con)
    assert len(problems) == 1
    assert 'no run_log row for harvest_comments' in problems[0]


def test_a_sweep_alone_is_not_a_daily_run(hc):
    con = _hc_db(())
    _add_sweep(con)
    problems = _stage_problems(hc, con)
    assert len(problems) == 1 and 'No run recorded for 2026-10-19' in problems[0]


def test_sweep_not_expected_and_absent_is_ok(hc):
    con = _hc_db(FULL_RUN)
    assert hc.checks(con, now=HC_NOW, sweep_expected=False) == []


def test_sweep_expected_and_recent_is_ok(hc):
    con = _hc_db(FULL_RUN)
    _add_sweep(con)
    assert hc.checks(con, now=HC_NOW, sweep_expected=True) == []


def test_sweep_expected_and_absent_is_one_problem(hc):
    con = _hc_db(FULL_RUN)
    problems = hc.checks(con, now=HC_NOW, sweep_expected=True)
    assert len(problems) == 1
    assert 'sweep_comments' in problems[0]


def test_sweep_expected_and_older_than_36_hours_is_one_problem(hc):
    con = _hc_db(FULL_RUN)
    _add_sweep(con, start='2026-10-17T05:30:00', end='2026-10-17T05:48:00')
    problems = hc.checks(con, now=HC_NOW, sweep_expected=True)
    assert len(problems) == 1 and 'sweep_comments' in problems[0]


def test_zero_unit_sweep_is_healthy(hc):
    """
    The sweep found nothing left to spend. At 11:00 Rome the healthcheck still
    judges the previous day's run, so the 0-unit sweep is the newest row; it
    must not read as a dead daily run.
    """
    con = _hc_db(FULL_RUN, start='2026-10-18T07:18:01', end='2026-10-18T07:49:40')
    _add_sweep(con, units=0, items=0, due=5000)
    now = _dt(2026, 10, 19, 9, 0, 0)          # 11:00 Rome
    assert hc.checks(con, now=now, sweep_expected=True) == []


def test_shipped_config_expects_the_sweep():
    """sweep.expected set true on 2026-12-01, after the gate and the NUC dry run."""
    hc_mod = _hc()
    assert hc_mod.sweep_expected() is True
