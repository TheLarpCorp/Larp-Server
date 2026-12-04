"""Pure helpers for the downloader: Windows-safe paths and download plans from ytmusicapi data.

Album fields used (checked against a recorded ytmusicapi 1.12.4 get_album response, tests/fixtures/album.json):
title, artists[{name,id}], year (str), trackCount, thumbnails[], audioPlaylistId,
tracks[{videoId, title, artists[], trackNumber, duration_seconds, isAvailable}].
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from .normalize import best_thumbnail

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def safe_name(name: str | None, fallback: str = "Unknown", max_len: int = 120) -> str:
    """A single Windows-safe path component."""
    s = re.sub(r"\s+", " ", (name or "")).strip()   # tabs/newlines -> spaces first
    s = _BAD_CHARS.sub("_", s).rstrip(". ")
    if not s:
        s = fallback
    if s.split(".")[0].upper() in _RESERVED:
        s = "_" + s
    return s[:max_len].rstrip(". ") or fallback


def track_path(root: Path, item: dict, ext: str) -> Path:
    """root/Album Artist/Album (Year)/NN - Title.ext, or root/Artist/Singles/Title.ext without an album."""
    artist = safe_name(item.get("album_artist") or (item.get("artists") or [None])[0], "Unknown Artist")
    title = safe_name(item.get("title"), item.get("video_id") or "Unknown")
    ext = ext.lstrip(".")
    if item.get("album"):
        album = safe_name(item["album"] + (f" ({item['year']})" if item.get("year") else ""), "Unknown Album")
        prefix = f"{int(item['track_number']):02d} - " if item.get("track_number") else ""
        return root / artist / album / f"{prefix}{title}.{ext}"
    return root / artist / "Singles" / f"{title}.{ext}"


def _names(artists: Any) -> list[str]:
    return [a["name"] for a in artists or [] if isinstance(a, dict) and a.get("name")]


def plan_album(album: dict, album_id: str | None = None) -> list[dict]:
    """get_album() -> one download item per available track, with full tag info."""
    album_artists = _names(album.get("artists"))
    tracks = [t for t in album.get("tracks") or [] if t.get("videoId") and t.get("isAvailable", True)]
    total = album.get("trackCount") or len(album.get("tracks") or []) or None
    items = []
    for i, t in enumerate(tracks, 1):
        items.append({
            "video_id": t["videoId"],
            "title": t.get("title") or "",
            "artists": _names(t.get("artists")) or album_artists,
            "album": album.get("title"),
            "album_id": album_id,
            "album_artist": (album_artists or _names(t.get("artists")) or [None])[0],
            "year": str(album.get("year") or "") or None,
            "track_number": t.get("trackNumber") or i,
            "total_tracks": total,
            "duration_s": t.get("duration_seconds"),
            "cover_url": best_thumbnail(album.get("thumbnails")),
        })
    return items


def plan_single(track: dict, album: dict | None = None, album_id: str | None = None) -> dict:
    """A watch/search/playlist track -> download item; uses the album (if known) for number/year/cover."""
    vid = track["videoId"]
    if album:
        items = plan_album(album, album_id)
        for item in items:
            if item["video_id"] == vid:
                return item
        # The same song can have different videoIds (search result vs album track): match by title.
        want = (track.get("title") or "").casefold().strip()
        for item in items:
            if want and item["title"].casefold().strip() == want:
                return {**item, "video_id": vid}
    alb = track.get("album")
    return {
        "video_id": vid,
        "title": track.get("title") or "",
        "artists": _names(track.get("artists")),
        "album": alb.get("name") if isinstance(alb, dict) else (alb or None),
        "album_id": album_id,
        "album_artist": (_names(track.get("artists")) or [None])[0],
        "year": str(track.get("year") or "") or None,
        "track_number": None,
        "total_tracks": None,
        "duration_s": track.get("duration_seconds"),
        "cover_url": best_thumbnail(track.get("thumbnails") or track.get("thumbnail")),
    }


# Bracketed video-only decorations: "(Official Video)", "[Official Music Video]", "(Lyrics)", "[4K]", "[Unreleased/Leaked]"
_DECOR = re.compile(
    r"\s*[\(\[](?:[^\)\]]*\b(?:official|video|audio|lyrics?|visuali[sz]er|music\s*video|mv|hd|hq|4k|"
    r"unreleased|leak(?:ed)?|explicit|clean)\b[^\)\]]*)[\)\]]", re.I)


def clean_video_title(title: str | None) -> str:
    """'ROXANNE (Official Video)' -> 'ROXANNE'; keeps '(feat. X)' and remix brackets."""
    s = _DECOR.sub("", title or "")
    return re.sub(r"\s+", " ", s).strip(" -–—|") or (title or "").strip()


def split_artist_title(title: str) -> tuple[str | None, str]:
    """'Juice WRLD - Stainless (Blown Away)' -> ('Juice WRLD', 'Stainless (Blown Away)'). No dash -> (None, title)."""
    m = re.match(r"^\s*(.+?)\s+[-–—]\s+(.+)$", title or "")
    return (m.group(1).strip(), m.group(2).strip()) if m else (None, (title or "").strip())


def _norm(s: str | None) -> str:
    return re.sub(r"[^0-9a-z]+", "", (s or "").casefold())


def match_song(candidates: list[dict], title: str, artists: list[str]) -> dict | None:
    """First search result (ytmusicapi 'songs' filter) that is the same song: same normalised title and at
    least one shared artist. Covers/karaoke by other artists never match."""
    want_t = _norm(title)
    want_a = {_norm(a) for a in artists if a}
    for c in candidates or []:
        if not c.get("videoId") or not c.get("album"):
            continue
        cand_a = {_norm(a.get("name")) for a in c.get("artists") or [] if isinstance(a, dict)}
        if _norm(clean_video_title(c.get("title"))) == want_t and (not want_a or want_a & cand_a):
            return c
    return None


def needs_song_lookup(track: dict) -> bool:
    """Music videos / uploads without album info: look for the official song version."""
    alb = track.get("album")
    has_album = bool(alb.get("id") if isinstance(alb, dict) else alb)
    return not has_album


def single_item(video_id: str, title: str, artists: list[str], year: str | None, cover_url: str | None) -> dict:
    """No album anywhere: tag it as a one-track release named after the song (Navidrome shows that instead of
    'Unknown Album'). Uploads titled 'Artist - Title' get the real artist."""
    artist, name = split_artist_title(clean_video_title(title))
    if artist:
        artists = [artist]
    return {"video_id": video_id, "title": name, "artists": artists or ["Unknown Artist"], "album": name,
            "album_id": None, "album_artist": (artists or ["Unknown Artist"])[0], "year": year,
            "track_number": 1, "total_tracks": 1, "duration_s": None, "cover_url": cover_url}


def pick_navidrome_song(songs: list[dict], item: dict) -> str | None:
    """Navidrome search3 songs -> id of the one this download produced: the file path ends with ours, else the
    same title and album (case/punctuation-insensitive)."""
    tail = Path(item["path"]).as_posix().casefold() if item.get("path") else ""
    for s in songs or []:
        p = (s.get("path") or "").replace("\\", "/").casefold()
        if p and tail and tail.endswith(p):
            return s["id"]
    for s in songs or []:
        if _norm(s.get("title")) == _norm(item.get("title")) and _norm(s.get("album")) == _norm(item.get("album")):
            return s["id"]
    return None


def classify_id(value: str) -> str:
    """'album' for MPRE browse ids, 'album_playlist' for OLAK5uy_, 'playlist' for other playlist ids,
    else 'video'."""
    v = (value or "").strip()
    if v.startswith("MPRE"):
        return "album"
    if v.startswith("OLAK5uy_"):
        return "album_playlist"
    if v.startswith(("PL", "VL", "RD", "LM", "OL")) and len(v) > 12:
        return "playlist"
    return "video"
