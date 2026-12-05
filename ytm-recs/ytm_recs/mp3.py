"""MP3 copies of library songs for GET /downloadsong (ffmpeg libmp3lame VBR V0 + ID3 tags and cover via mutagen).

The library keeps the original Opus/M4A. MP3 copies are made on request and cached in <temp_dir>/mp3 for a day.
"""
from __future__ import annotations

import base64
import re
import subprocess
from pathlib import Path

from mutagen.flac import Picture
from mutagen.id3 import APIC, ID3, TALB, TDRC, TIT2, TPE1, TPE2, TRCK, COMM
from mutagen.mp4 import MP4
from mutagen.oggopus import OggOpus
from mutagen.oggvorbis import OggVorbis

from .library import safe_name


def mp3_filename(artists: list[str] | None, title: str | None, fallback: str) -> str:
    """'Juice WRLD, Halsey - Life's a Mess.mp3'; Windows/browser-safe."""
    who = ", ".join(a for a in (artists or []) if a)
    name = f"{who} - {title}" if who and title else (title or fallback)
    return safe_name(name, fallback, max_len=150) + ".mp3"


def source_tags(path: Path) -> dict:
    """Tags and embedded cover of a library file: title, artists, album, albumartist, date, track, cover(bytes)."""
    ext = path.suffix.lower()
    out: dict = {}
    if ext in (".opus", ".ogg"):
        t = (OggOpus(path) if ext == ".opus" else OggVorbis(path)).tags or {}
        first = lambda k: (t.get(k) or [None])[0]  # noqa: E731
        out = {"title": first("title"), "artists": list(t.get("artist") or []), "album": first("album"),
               "albumartist": first("albumartist"), "date": first("date"), "track": first("tracknumber"),
               "comment": first("comment")}
        pics = t.get("metadata_block_picture") or []
        if pics:
            out["cover"] = Picture(base64.b64decode(pics[0])).data
    elif ext in (".m4a", ".mp4"):
        t = MP4(path).tags or {}
        first = lambda k: (t.get(k) or [None])[0]  # noqa: E731
        trkn = first("trkn")
        out = {"title": first("\xa9nam"), "artists": list(t.get("\xa9ART") or []), "album": first("\xa9alb"),
               "albumartist": first("aART"), "date": first("\xa9day"),
               "track": str(trkn[0]) if trkn else None, "comment": first("\xa9cmt")}
        if t.get("covr"):
            out["cover"] = bytes(t["covr"][0])
    if not out.get("cover"):
        jpg = path.parent / "cover.jpg"
        if jpg.exists():
            out["cover"] = jpg.read_bytes()
    return out


def write_id3(path: Path, tags: dict) -> None:
    id3 = ID3()
    if tags.get("title"):
        id3.add(TIT2(encoding=3, text=tags["title"]))
    if tags.get("artists"):
        id3.add(TPE1(encoding=3, text=tags["artists"]))
    if tags.get("album"):
        id3.add(TALB(encoding=3, text=tags["album"]))
    if tags.get("albumartist"):
        id3.add(TPE2(encoding=3, text=tags["albumartist"]))
    if tags.get("date"):
        id3.add(TDRC(encoding=3, text=str(tags["date"])))
    if tags.get("track"):
        id3.add(TRCK(encoding=3, text=str(tags["track"])))
    if tags.get("comment"):
        id3.add(COMM(encoding=3, lang="eng", desc="", text=tags["comment"]))
    if tags.get("cover"):
        mime = "image/png" if tags["cover"][:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"
        id3.add(APIC(encoding=3, mime=mime, type=3, desc="Cover", data=tags["cover"]))
    id3.save(path, v2_version=3)   # ID3v2.3: read by Windows Explorer, phones and car stereos


def to_mp3(src: Path, dst: Path, ffmpeg: str) -> None:
    """Transcode to MP3 (LAME VBR quality 0, about 245 kbps) and copy tags + cover."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".part.mp3")
    cmd = [ffmpeg or "ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-i", str(src),
           "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "libmp3lame", "-q:a", "0", str(tmp)]
    p = subprocess.run(cmd, capture_output=True, text=True, timeout=300,
                       creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if p.returncode != 0 or not tmp.exists():
        tmp.unlink(missing_ok=True)
        err = re.sub(r"\s+", " ", p.stderr or "")[-300:]
        raise RuntimeError(f"ffmpeg failed: {err}")
    write_id3(tmp, source_tags(src))
    tmp.replace(dst)
