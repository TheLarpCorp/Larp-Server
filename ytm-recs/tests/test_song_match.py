from ytm_recs.library import (clean_video_title, match_song, needs_song_lookup, single_item,
                              split_artist_title, track_path)
from pathlib import Path


def test_clean_video_title():
    assert clean_video_title("ROXANNE (Official Video)") == "ROXANNE"
    assert clean_video_title("Stay High [Official Music Video]") == "Stay High"
    assert clean_video_title("Song (feat. X) (Lyrics)") == "Song (feat. X)"
    assert clean_video_title("Song (Remix)") == "Song (Remix)"
    assert clean_video_title("Juice WRLD - Thing [Unreleased]") == "Juice WRLD - Thing"


def test_split_artist_title():
    assert split_artist_title("Juice WRLD - Stainless") == ("Juice WRLD", "Stainless")
    assert split_artist_title("Stainless") == (None, "Stainless")


def _song(vid, title, artist, album="Alb"):
    return {"videoId": vid, "title": title, "artists": [{"name": artist}], "album": {"name": album, "id": "MPREx"}}


def test_match_song_requires_title_and_artist():
    cands = [_song("a", "Stay High", "Someone Else"), _song("b", "Stay High (Karaoke)", "Juice WRLD"),
             _song("c", "Stay High", "Juice WRLD", "Legends Never Die")]
    assert match_song(cands, "Stay High", ["Juice WRLD"])["videoId"] == "c"
    assert match_song(cands, "Other", ["Juice WRLD"]) is None
    assert match_song([{**_song("d", "Stay High", "Juice WRLD"), "album": None}], "Stay High", ["Juice WRLD"]) is None


def test_needs_song_lookup():
    assert needs_song_lookup({"album": None})
    assert needs_song_lookup({"album": {"name": "x", "id": None}})
    assert not needs_song_lookup({"album": {"name": "x", "id": "MPRE1"}})


def test_single_item_never_unknown_album():
    it = single_item("v", "Juice WRLD - Leak Song [Unreleased]", ["vvsAp"], None, None)
    assert it["artists"] == ["Juice WRLD"] and it["title"] == "Leak Song" and it["album"] == "Leak Song"
    p = track_path(Path("M"), it, "opus")
    assert p == Path("M/Juice WRLD/Leak Song/01 - Leak Song.opus")


def test_pick_navidrome_song():
    from ytm_recs.library import pick_navidrome_song
    songs = [{"id": "a", "title": "Stay High", "album": "Other", "path": "X/Other/Stay High.opus"},
             {"id": "b", "title": "Stay High", "album": "Legends Never Die", "path": "Juice WRLD/Legends Never Die/18 - Stay High.opus"}]
    assert pick_navidrome_song(songs, {"title": "Stay High", "album": "Legends Never Die", "path": None}) == "b"
    assert pick_navidrome_song(songs, {"title": "stay high", "album": "Other",
                                       "path": r"D:\m\X\Other\Stay High.opus"}) == "a"
    assert pick_navidrome_song(songs, {"title": "Nope", "album": "x", "path": None}) is None
