import json
import shutil
import subprocess
from pathlib import Path

import pytest

from ytm_recs.library import classify_id, plan_album, plan_single, safe_name, track_path
from ytm_recs.tagging import vorbis_tags, write_tags

FIX = Path(__file__).parent / "fixtures"
ALBUM = json.loads((FIX / "album.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("raw,expected", [
    ("AC/DC", "AC_DC"), ('What? "Now" <live>', "What_ _Now_ _live_"), ("  trailing dots... ", "trailing dots"),
    ("CON", "_CON"), ("", "Unknown"), (None, "Unknown"), ("a\tb\nc", "a b c"),
])
def test_safe_name(raw, expected):
    assert safe_name(raw) == expected


def test_safe_name_length():
    assert len(safe_name("x" * 500)) == 120


def test_plan_album_from_recorded_response():
    items = plan_album(ALBUM, "MPREb_dMHztPsrDgN")
    assert [i["video_id"] for i in items] == [t["videoId"] for t in ALBUM["tracks"]]
    first = items[0]
    assert first["album"] == "Homework" and first["album_artist"] == "Daft Punk" and first["year"] == "1997"
    assert first["track_number"] == 1 and first["total_tracks"] == 16
    assert first["cover_url"].startswith("https://")


def test_plan_single_uses_album_info():
    track = {"videoId": ALBUM["tracks"][1]["videoId"], "title": "x", "artists": [{"name": "Daft Punk"}],
             "album": {"name": "Homework", "id": "MPREb_dMHztPsrDgN"}}
    item = plan_single(track, ALBUM, "MPREb_dMHztPsrDgN")
    assert item["track_number"] == ALBUM["tracks"][1]["trackNumber"] and item["year"] == "1997"


def test_plan_single_matches_album_track_by_title_when_ids_differ():
    t2 = ALBUM["tracks"][2]
    item = plan_single({"videoId": "OTHER_ID", "title": t2["title"].upper(), "artists": []}, ALBUM, "MPRE")
    assert item["video_id"] == "OTHER_ID" and item["track_number"] == t2["trackNumber"]


def test_plan_single_without_album():
    item = plan_single({"videoId": "v1", "title": "Song", "artists": [{"name": "A"}], "album": None})
    assert item["album"] is None and item["album_artist"] == "A"


def test_track_paths(tmp_path):
    item = {"video_id": "v", "title": "Around the World", "artists": ["Daft Punk"], "album": "Homework",
            "album_artist": "Daft Punk", "year": "1997", "track_number": 7}
    assert track_path(tmp_path, item, ".opus") == tmp_path / "Daft Punk" / "Homework (1997)" / "07 - Around the World.opus"
    single = {"video_id": "v", "title": "B/side?", "artists": ["X"], "album": None}
    assert track_path(tmp_path, single, "m4a") == tmp_path / "X" / "Singles" / "B_side_.m4a"


@pytest.mark.parametrize("value,kind", [("MPREb_dMHztPsrDgN", "album"), ("OLAK5uy_lAbfrCq-BVAU2Z2y", "album_playlist"),
                                        ("PLabcdefghijklmnop", "playlist"), ("RDCLAK5uy_abcdefgh", "playlist"),
                                        ("Jb6gcoR266U", "video")])
def test_classify_id(value, kind):
    assert classify_id(value) == kind


def test_vorbis_tags():
    t = vorbis_tags({"video_id": "v", "title": "T", "artists": ["A", "B"], "album": "Al", "album_artist": "A",
                     "year": "1997", "track_number": 3, "total_tracks": 16})
    assert t == {"title": ["T"], "artist": ["A", "B"], "album": ["Al"], "albumartist": ["A"], "date": ["1997"],
                 "tracknumber": ["3"], "tracktotal": ["16"], "comment": ["youtube:v"]}


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="ffmpeg not on PATH")
def test_write_tags_on_real_opus(tmp_path):
    from mutagen.oggopus import OggOpus
    f = tmp_path / "t.opus"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:duration=1", "-c:a", "libopus",
                    str(f)], check=True)
    png = b"\x89PNG\r\n\x1a\n" + b"0" * 32
    write_tags(f, {"video_id": "v", "title": "T", "artists": ["A"], "album": "Al", "album_artist": "A",
                   "year": "2001", "track_number": 2, "total_tracks": 9}, png)
    a = OggOpus(f)
    assert a["title"] == ["T"] and a["album"] == ["Al"] and a["tracknumber"] == ["2"]
    assert "metadata_block_picture" in a
