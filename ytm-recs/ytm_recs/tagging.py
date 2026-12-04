"""Write tags + cover art with mutagen 1.48.1 (Opus/Ogg via Vorbis comments, M4A via MP4 atoms)."""
from __future__ import annotations

import base64
from pathlib import Path

from mutagen.flac import Picture
from mutagen.mp4 import MP4, MP4Cover
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis


def image_mime(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


def vorbis_tags(item: dict) -> dict[str, list[str]]:
    """Pure: Vorbis comment fields for an item (also unit-tested)."""
    tags = {
        "title": [item.get("title") or ""],
        "artist": item.get("artists") or [],
        "album": [item["album"]] if item.get("album") else [],
        "albumartist": [item["album_artist"]] if item.get("album_artist") else [],
        "date": [item["year"]] if item.get("year") else [],
        "tracknumber": [str(item["track_number"])] if item.get("track_number") else [],
        "tracktotal": [str(item["total_tracks"])] if item.get("total_tracks") else [],
        "comment": [f"youtube:{item['video_id']}"],
    }
    return {k: v for k, v in tags.items() if v}


def write_tags(path: Path, item: dict, cover_jpeg: bytes | None) -> None:
    ext = path.suffix.lower()
    if ext in (".opus", ".ogg"):
        audio = OggOpus(path) if ext == ".opus" else OggVorbis(path)
        audio.delete()
        for k, v in vorbis_tags(item).items():
            audio[k] = v
        if cover_jpeg:
            pic = Picture()
            pic.type, pic.mime, pic.desc, pic.data = 3, image_mime(cover_jpeg), "Cover", cover_jpeg
            audio["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]
        audio.save()
    elif ext in (".m4a", ".mp4"):
        audio = MP4(path)
        audio.delete()
        t = vorbis_tags(item)
        audio["\xa9nam"] = t.get("title", [""])
        audio["\xa9ART"] = t.get("artist", [])
        if "album" in t:
            audio["\xa9alb"] = t["album"]
        if "albumartist" in t:
            audio["aART"] = t["albumartist"]
        if "date" in t:
            audio["\xa9day"] = t["date"]
        if item.get("track_number"):
            audio["trkn"] = [(int(item["track_number"]), int(item.get("total_tracks") or 0))]
        audio["\xa9cmt"] = t["comment"]
        if cover_jpeg:
            fmt = MP4Cover.FORMAT_PNG if image_mime(cover_jpeg) == "image/png" else MP4Cover.FORMAT_JPEG
            audio["covr"] = [MP4Cover(cover_jpeg, imageformat=fmt)]
        audio.save()
    else:
        raise ValueError(f"cannot tag {ext} files")


def parse_track_number(value) -> int | None:
    """'5', '5/12', (5, 12), [ '05/12' ] -> 5."""
    if isinstance(value, (list, tuple)) and value:
        value = value[0]
    if isinstance(value, (list, tuple)) and value:
        value = value[0]
    try:
        n = int(str(value).split("/")[0].strip())
    except (TypeError, ValueError):
        return None
    return n or None


def read_tags(path: Path) -> dict:
    """title, artists[], album, track_number from an Opus/Ogg/M4A file (what write_tags wrote). {} if unreadable."""
    p = Path(path)
    try:
        if p.suffix.lower() == ".m4a":
            t = MP4(p).tags or {}
            return {"title": (t.get("\xa9nam") or [None])[0], "artists": list(t.get("\xa9ART") or []),
                    "album": (t.get("\xa9alb") or [None])[0], "track_number": parse_track_number(t.get("trkn"))}
        f = OggOpus(p) if p.suffix.lower() == ".opus" else OggVorbis(p)
        t = f.tags or {}
        return {"title": (t.get("title") or [None])[0], "artists": list(t.get("artist") or []),
                "album": (t.get("album") or [None])[0], "track_number": parse_track_number(t.get("tracknumber"))}
    except Exception:  # noqa: BLE001 - missing/odd file: caller falls back to the DB
        return {}
