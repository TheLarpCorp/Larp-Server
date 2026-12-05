from mutagen.id3 import ID3

from ytm_recs.mp3 import mp3_filename, write_id3


def test_mp3_filename():
    assert mp3_filename(["Juice WRLD", "Halsey"], "Life's a Mess", "v") == "Juice WRLD, Halsey - Life's a Mess.mp3"
    assert mp3_filename([], "Song: Part 1?", "v") == "Song_ Part 1_.mp3"
    assert mp3_filename(None, None, "abc123") == "abc123.mp3"


def test_write_id3_roundtrip(tmp_path):
    p = tmp_path / "x.mp3"
    p.write_bytes(b"")
    write_id3(p, {"title": "T", "artists": ["A", "B"], "album": "Al", "date": "2020", "track": "5",
                  "cover": b"\xff\xd8\xff fake jpeg"})
    t = ID3(p)
    assert str(t["TIT2"]) == "T" and t["TPE1"].text == ["A/B"]  # ID3v2.3 joins multiple values with "/" and str(t["TRCK"]) == "5"
    assert t.getall("APIC")[0].mime == "image/jpeg"
