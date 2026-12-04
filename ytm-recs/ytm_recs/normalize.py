"""Pure functions: turn ytmusicapi 1.12.4 results into the normalised track model.

Field names below were checked against recorded responses (tests/fixtures) from ytmusicapi 1.12.4:
- watch playlist tracks: videoId, title, length ("7:10"), thumbnail[], artists[{name,id}], album{name,id}|None,
  likeStatus, videoType. No isExplicit, no duration_seconds.
- search songs/videos, playlist tracks: videoId, title, duration_seconds, thumbnails[], artists[], album,
  isExplicit (songs/playlists), likeStatus (playlists), setVideoId (own playlists only).
- home shelf items: tracks have videoId; playlists have playlistId; albums have browseId (+audioPlaylistId).
"""
from __future__ import annotations

import re
from typing import Any, Iterable

# Videos that are not music. Episodes come back as MUSIC_VIDEO_TYPE_PODCAST_EPISODE.
NON_MUSIC_VIDEO_TYPES = {"MUSIC_VIDEO_TYPE_PODCAST_EPISODE"}
NON_MUSIC_RESULT_TYPES = {"episode", "podcast", "profile", "station"}

MIX_PATTERNS = [
    re.compile(r"^my mix\b", re.I),
    re.compile(r"\bsupermix\b", re.I),
    re.compile(r"^discover mix\b", re.I),
    re.compile(r"^new release mix\b", re.I),
    re.compile(r"^replay mix\b", re.I),
]


def parse_duration(value: Any) -> int | None:
    """'7:10' -> 430, '1:02:03' -> 3723, 245 -> 245, junk -> None."""
    if value is None:
        return None
    if isinstance(value, (int, float)):
        return int(value)
    parts = str(value).strip().split(":")
    if not parts or not all(p.isdigit() for p in parts):
        return None
    total = 0
    for p in parts:
        total = total * 60 + int(p)
    return total


def best_thumbnail(thumbs: Any) -> str | None:
    """Largest thumbnail URL from a ytmusicapi thumbnail list."""
    if not isinstance(thumbs, list) or not thumbs:
        return None
    best = max(thumbs, key=lambda t: (t.get("width") or 0) * (t.get("height") or 0))
    return best.get("url")


def _artists(raw: dict) -> list[str]:
    out = []
    for a in raw.get("artists") or []:
        name = a.get("name") if isinstance(a, dict) else None
        if name:
            out.append(name)
    return out


def normalize_track(raw: Any) -> dict | None:
    """One ytmusicapi track-like dict -> normalised track, or None if it is not playable music."""
    if not isinstance(raw, dict):
        return None
    vid = raw.get("videoId")
    if not vid:
        return None
    if raw.get("videoType") in NON_MUSIC_VIDEO_TYPES or raw.get("resultType") in NON_MUSIC_RESULT_TYPES:
        return None
    if raw.get("isAvailable") is False:
        return None
    album = raw.get("album")
    duration = raw.get("duration_seconds")
    if duration is None:
        duration = parse_duration(raw.get("length") or raw.get("duration"))
    return {
        "video_id": vid,
        "title": raw.get("title") or "",
        "artists": _artists(raw),
        "album": album.get("name") if isinstance(album, dict) else None,
        "duration_s": duration,
        "thumbnail_url": best_thumbnail(raw.get("thumbnails") or raw.get("thumbnail")),
        "is_explicit": bool(raw.get("isExplicit", False)),
        "set_video_id": raw.get("setVideoId"),
        "like_status": raw.get("likeStatus"),
    }


def normalize_tracks(raws: Iterable[Any], seen: set[str] | None = None) -> list[dict]:
    """Normalise a list, dropping non-music and duplicates (by video_id). Keeps the input order."""
    seen = set() if seen is None else seen
    out = []
    for r in raws or []:
        t = normalize_track(r)
        if t and t["video_id"] not in seen:
            seen.add(t["video_id"])
            out.append(t)
    return out


def normalize_collection(raw: Any) -> dict | None:
    """Home/mood items that are playlists or albums (not single tracks)."""
    if not isinstance(raw, dict) or raw.get("videoId"):
        return None
    if raw.get("playlistId"):
        kind, cid = "playlist", raw["playlistId"]
    elif raw.get("browseId"):
        kind, cid = ("album" if str(raw["browseId"]).startswith("MPRE") else "browse"), raw["browseId"]
    else:
        return None
    return {
        "kind": kind,
        "id": cid,
        "playlist_id": raw.get("playlistId") or raw.get("audioPlaylistId"),
        "title": raw.get("title") or "",
        "subtitle": raw.get("description") or ", ".join(_artists(raw)) or None,
        "thumbnail_url": best_thumbnail(raw.get("thumbnails")),
    }


def normalize_home(shelves: Any) -> list[dict]:
    """get_home() -> [{shelf_title, items[]}]; items are tracks or {kind: playlist|album, ...}."""
    out = []
    for shelf in shelves or []:
        if not isinstance(shelf, dict):
            continue
        items: list[dict] = []
        seen: set[str] = set()
        for raw in shelf.get("contents") or []:
            t = normalize_track(raw)
            if t:
                if t["video_id"] not in seen:
                    seen.add(t["video_id"])
                    items.append({"kind": "track", **t})
                continue
            c = normalize_collection(raw)
            if c:
                items.append(c)
        if items:
            out.append({"shelf_title": shelf.get("title") or "", "items": items})
    return out


def is_personal_mix(title: str) -> bool:
    return any(p.search(title or "") for p in MIX_PATTERNS)


def find_mixes(home: list[dict]) -> list[dict]:
    """Personal mixes ("My Mix 1", "My Supermix", "Discover Mix", ...) from a normalised home feed."""
    out, seen = [], set()
    for shelf in home:
        for item in shelf["items"]:
            if item.get("kind") == "playlist" and is_personal_mix(item["title"]) and item["id"] not in seen:
                seen.add(item["id"])
                out.append({"name": item["title"], "playlist_id": item["id"], "thumbnail_url": item["thumbnail_url"],
                            "shelf_title": shelf["shelf_title"]})
    return out


def normalize_moods(categories: Any) -> list[dict]:
    """get_mood_categories() {section: [{title, params}]} -> [{section, title, params}]."""
    out = []
    if isinstance(categories, dict):
        for section, items in categories.items():
            for i in items or []:
                if isinstance(i, dict) and i.get("params"):
                    out.append({"section": section, "title": i.get("title") or "", "params": i["params"]})
    return out


SEARCH_FILTERS = {"songs", "videos", "albums", "artists"}


def normalize_search(results: Any, filter_: str) -> list[dict]:
    """Songs/videos -> tracks. Albums/artists -> {kind, id, title, ..., video_ids hint fields}."""
    if filter_ in ("songs", "videos"):
        return normalize_tracks(results)
    out = []
    for r in results or []:
        if not isinstance(r, dict):
            continue
        if filter_ == "albums" and r.get("resultType") == "album":
            out.append({"kind": "album", "id": r.get("browseId"), "playlist_id": r.get("playlistId"),
                        "title": r.get("title") or "", "artists": _artists(r), "year": r.get("year"),
                        "is_explicit": bool(r.get("isExplicit", False)),
                        "thumbnail_url": best_thumbnail(r.get("thumbnails"))})
        elif filter_ == "artists" and r.get("resultType") == "artist":
            out.append({"kind": "artist", "id": r.get("browseId"), "title": r.get("artist") or "",
                        "radio_playlist_id": r.get("radioId"), "thumbnail_url": best_thumbnail(r.get("thumbnails"))})
    return out
