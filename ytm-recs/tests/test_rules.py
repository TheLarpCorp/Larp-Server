import time

import pytest
from ytmusicapi.exceptions import YTMusicServerError

from ytm_recs.client import classify, is_retryable
from ytm_recs.errors import redact
from ytm_recs.rules import apply_session_rules, avoid_same_artist, filter_candidates, is_skip
from ytm_recs.store import PlayStore


def T(vid, *artists):
    return {"video_id": vid, "artists": list(artists)}


def ids(ts):
    return [t["video_id"] for t in ts]


# ------------------------------------------------------------------ skip detection
@pytest.mark.parametrize("played,dur,skip", [(5, 200, True), (29.9, 200, True), (30, 200, False),
                                             (120, 200, False), (20, 21, False), (10, 25, True), (3, None, True)])
def test_is_skip(played, dur, skip):
    assert is_skip(played, dur) is skip


# ------------------------------------------------------------------ filtering
def test_filter_keeps_order_and_drops_recent_queued_blocked():
    c = [T("a", "X"), T("b", "Y"), T("c", "Z"), T("d", "Bad"), T("e", "W"), T("f", "V")]
    out = filter_candidates(c, recent_ids={"b"}, queue_ids={"c"}, blocked_ids={"e"}, blocked_artists={"bad"})
    assert ids(out) == ["a", "f"]


def test_blocked_artist_matches_any_credited_artist_case_insensitive():
    out = filter_candidates([T("a", "Daft Punk", "Pharrell"), T("b", "Other")], blocked_artists={"pharrell"})
    assert ids(out) == ["b"]


# ------------------------------------------------------------------ same artist in a row
def test_no_same_artist_twice_minimal_move():
    c = [T("1", "A"), T("2", "A"), T("3", "B"), T("4", "C")]
    assert ids(avoid_same_artist(c)) == ["1", "3", "2", "4"]


def test_respects_previous_artist():
    c = [T("1", "A"), T("2", "B")]
    assert ids(avoid_same_artist(c, previous_artists={"a"})) == ["2", "1"]


def test_untouched_when_no_clash():
    c = [T(str(i), f"artist{i}") for i in range(6)]
    assert ids(avoid_same_artist(c)) == ids(c)


def test_unavoidable_repeats_are_kept_in_order():
    c = [T("1", "A"), T("2", "A"), T("3", "A")]
    assert ids(avoid_same_artist(c)) == ["1", "2", "3"]


def test_featured_artist_counts_as_same():
    c = [T("1", "A", "B"), T("2", "B"), T("3", "C")]
    assert ids(avoid_same_artist(c)) == ["1", "3", "2"]


def test_apply_session_rules_limits_n():
    c = [T(str(i), f"a{i}") for i in range(10)]
    out = apply_session_rules(c, recent_ids={"0"}, queue_ids=set(), blocked_ids=set(), blocked_artists=set(),
                              previous_artists=set(), n=3)
    assert ids(out) == ["1", "2", "3"]


# ------------------------------------------------------------------ SQLite skip memory
def test_store_recent_and_skips(tmp_path):
    s = PlayStore(tmp_path / "p.sqlite3")
    now = time.time()
    s.log_play("old", ["x"], 200, 200, False, at=now - 4 * 3600)
    s.log_play("new", ["x"], 200, 200, False, at=now - 60)
    assert s.recent_ids(3 * 3600, now) == {"new"}
    s.log_play("v1", ["a"], 5, 200, True, at=now)
    assert s.skipped_ids(2) == set()
    s.log_play("v1", ["a"], 5, 200, True, at=now)
    assert s.skipped_ids(2) == {"v1"}
    s.log_play("v2", ["a"], 5, 200, True, at=now)
    assert s.skipped_artists(since=now - 10, min_skips=3) == {"a"}
    assert s.skipped_artists(since=now + 10, min_skips=3) == set()  # earlier session does not count


# ------------------------------------------------------------------ error mapping / redaction
def test_classify_and_retry():
    e429 = YTMusicServerError("Server returned HTTP 429: Too Many Requests.\nslow down")
    assert classify(e429).code == "RATE_LIMITED" and is_retryable(e429)
    e503 = YTMusicServerError("Server returned HTTP 503: Service Unavailable.\n")
    assert classify(e503).code == "UPSTREAM_ERROR" and is_retryable(e503)
    e401 = YTMusicServerError("Server returned HTTP 401: Unauthorized.\n")
    assert classify(e401).code == "AUTH_EXPIRED" and not is_retryable(e401)
    assert classify(KeyError("musicShelfRenderer")).code == "UPSTREAM_CHANGED"


def test_redact_tokens_and_cookies():
    s = redact('Authorization: Bearer ya29.abc-DEF_1 {"refresh_token": "1//0gXYZ"} Cookie: SAPISID=secret123;')
    assert "ya29" not in s and "1//0gXYZ" not in s and "secret123" not in s
