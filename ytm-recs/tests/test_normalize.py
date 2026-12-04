import json
from pathlib import Path

import pytest

from ytm_recs import normalize as nz
from ytm_recs.radio import continuation_token, panel_from_continuation, panel_from_first, PANEL_PATH

FIX = Path(__file__).parent / "fixtures"
TRACK_KEYS = {"video_id", "title", "artists", "album", "duration_s", "thumbnail_url", "is_explicit",
              "set_video_id", "like_status"}


def load(name):
    return json.loads((FIX / f"{name}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("value,expected", [("7:10", 430), ("1:02:03", 3723), ("0:05", 5), (245, 245),
                                            (None, None), ("", None), ("live", None)])
def test_parse_duration(value, expected):
    assert nz.parse_duration(value) == expected


def test_best_thumbnail_picks_largest():
    thumbs = [{"url": "s", "width": 60, "height": 60}, {"url": "l", "width": 544, "height": 544},
              {"url": "m", "width": 120, "height": 120}]
    assert nz.best_thumbnail(thumbs) == "l"
    assert nz.best_thumbnail([]) is None and nz.best_thumbnail(None) is None


def test_watch_radio_tracks():
    raw = load("watch_radio")["tracks"]
    tracks = nz.normalize_tracks(raw)
    assert len(tracks) == len({t["videoId"] for t in raw})
    t = tracks[0]
    assert set(t) == TRACK_KEYS
    assert t["video_id"] == raw[0]["videoId"]
    assert t["duration_s"] == nz.parse_duration(raw[0]["length"]) and t["duration_s"] > 0
    assert t["artists"] == [a["name"] for a in raw[0]["artists"]]
    assert t["thumbnail_url"].startswith("https://")
    assert t["is_explicit"] is False  # watch tracks carry no explicit flag


def test_search_songs_use_duration_seconds_and_explicit():
    raw = load("search_songs")
    tracks = nz.normalize_search(raw, "songs")
    assert [t["video_id"] for t in tracks] == [r["videoId"] for r in raw]
    assert tracks[0]["duration_s"] == raw[0]["duration_seconds"]
    assert tracks[0]["is_explicit"] == raw[0]["isExplicit"]
    assert tracks[0]["album"] == raw[0]["album"]["name"]


def test_search_videos_albums_artists():
    assert all(t["video_id"] for t in nz.normalize_search(load("search_videos"), "videos"))
    albums = nz.normalize_search(load("search_albums"), "albums")
    assert albums and all(a["kind"] == "album" and a["id"].startswith("MPRE") for a in albums)
    artists = nz.normalize_search(load("search_artists"), "artists")
    assert artists and all(a["kind"] == "artist" and a["title"] for a in artists)


def test_playlist_tracks():
    raw = load("playlist")["tracks"]
    tracks = nz.normalize_tracks(raw)
    assert tracks and tracks[0]["duration_s"] == raw[0]["duration_seconds"]
    assert tracks[0]["like_status"] == raw[0]["likeStatus"]


def test_drops_non_music_and_duplicates():
    good = load("watch_radio")["tracks"][0]
    episode = dict(good, videoId="ep1", videoType="MUSIC_VIDEO_TYPE_PODCAST_EPISODE")
    no_id = dict(good, videoId=None)
    unavailable = dict(good, videoId="gone", isAvailable=False)
    out = nz.normalize_tracks([good, episode, no_id, good, unavailable, {"resultType": "episode", "videoId": "x"}])
    assert [t["video_id"] for t in out] == [good["videoId"]]


def test_home_shelves():
    home = nz.normalize_home(load("home"))
    assert home and all(set(s) == {"shelf_title", "items"} and s["items"] for s in home)
    kinds = {i.get("kind") for s in home for i in s["items"]}
    assert "track" in kinds and "playlist" in kinds


def test_find_mixes_by_name():
    home = [{"shelf_title": "Mixed for you", "items": [
        {"kind": "playlist", "id": "RDTMAK5uy_1", "title": "My Mix 1", "thumbnail_url": None},
        {"kind": "playlist", "id": "RDTMAK5uy_2", "title": "My Supermix", "thumbnail_url": None},
        {"kind": "playlist", "id": "RDTMAK5uy_3", "title": "Discover Mix", "thumbnail_url": None},
        {"kind": "playlist", "id": "PL1", "title": "Mixtape classics", "thumbnail_url": None},
        {"kind": "track", "video_id": "v", "title": "My Mix 9"},
    ]}]
    assert [m["name"] for m in nz.find_mixes(home)] == ["My Mix 1", "My Supermix", "Discover Mix"]


def test_moods_and_mood_playlists():
    moods = nz.normalize_moods(load("mood_categories"))
    assert moods and all(m["params"] and m["title"] and m["section"] for m in moods)
    pls = [nz.normalize_collection(r) for r in load("mood_playlists")]
    assert all(p and p["kind"] == "playlist" and p["id"] for p in pls)


def test_radio_continuation_parsing():
    panel = load("raw_next_panel")
    assert continuation_token(panel)
    first = panel
    for k in reversed(PANEL_PATH):  # wrap the panel back into the full "next" response layout
        first = [first] if k == 0 else {k: first}
    assert panel_from_first(first) is panel
    cont = panel_from_continuation(load("raw_next_continuation"))
    assert cont["contents"] and continuation_token(cont)
