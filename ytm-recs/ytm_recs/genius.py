"""Artist pictures from the Genius API (https://docs.genius.com).

Verified 2026-12-05 against the live API with a client access token:
  GET https://api.genius.com/search?q=...   header Authorization: Bearer <token>
      -> response.hits[].result.{primary_artist, featured_artists[]} each {id, name, image_url, header_image_url, url}
Genius has no logos: image_url is the square profile picture, header_image_url the wide banner.
Results are cached in SQLite (genius.sqlite3) for 30 days, misses for 1 day.
"""
from __future__ import annotations

import json
import re
import sqlite3
import threading
import time
from pathlib import Path

import requests

from .errors import ApiError

API = "https://api.genius.com"
HIT_TTL_S = 30 * 86400
MISS_TTL_S = 86400


def _norm(s: str | None) -> str:
    return re.sub(r"[^0-9a-z]+", "", (s or "").casefold())


def pick_genius_artist(hits: list[dict], name: str) -> dict | None:
    """The artist called `name` among the primary and featured artists of Genius search hits.
    Search is song-based, so the first hit is often a different artist: match by normalised name only."""
    want = _norm(name)
    if not want:
        return None
    for h in hits or []:
        res = h.get("result") or {}
        for a in [res.get("primary_artist") or {}, *(res.get("featured_artists") or [])]:
            if a.get("id") and _norm(a.get("name")) == want:
                return {"name": a.get("name"), "genius_id": a["id"], "image_url": a.get("image_url"),
                        "header_image_url": a.get("header_image_url"), "url": a.get("url")}
    return None


def is_placeholder(url: str | None) -> bool:
    """Genius uses a generic 'default avatar' image for artists without a picture."""
    return not url or "default_avatar" in url or "default_cover" in url


class Genius:
    def __init__(self, token: str, db_path: Path):
        self.token = token
        self._db = str(db_path)
        self._lock = threading.Lock()
        with sqlite3.connect(self._db) as c:
            c.execute("CREATE TABLE IF NOT EXISTS artist_images (key TEXT PRIMARY KEY, data TEXT, at REAL NOT NULL)")

    def _cached(self, key: str) -> tuple[bool, dict | None]:
        with sqlite3.connect(self._db) as c:
            row = c.execute("SELECT data, at FROM artist_images WHERE key=?", (key,)).fetchone()
        if not row:
            return False, None
        data = json.loads(row[0]) if row[0] else None
        ttl = HIT_TTL_S if data else MISS_TTL_S
        return (time.time() - row[1] < ttl), data

    def _store(self, key: str, data: dict | None) -> None:
        with sqlite3.connect(self._db) as c:
            c.execute("INSERT OR REPLACE INTO artist_images VALUES (?,?,?)",
                      (key, json.dumps(data) if data else None, time.time()))

    def artist_image(self, name: str) -> dict:
        if not self.token:
            raise ApiError("LOGIN_NOT_CONFIGURED", "Genius is not configured: set GENIUS_ACCESS_TOKEN in .env")
        key = _norm(name)
        if not key:
            raise ApiError("BAD_REQUEST", "name is required")
        fresh, data = self._cached(key)
        if not fresh:
            try:
                r = requests.get(f"{API}/search", params={"q": name}, timeout=20,
                                 headers={"Authorization": f"Bearer {self.token}"})
            except requests.RequestException as e:
                raise ApiError("UPSTREAM_ERROR", f"Genius unreachable: {e}") from e
            if r.status_code == 401:
                raise ApiError("AUTH_EXPIRED", "Genius rejected the access token (401)")
            if r.status_code == 429:
                raise ApiError("RATE_LIMITED", "Genius rate limit")
            if r.status_code >= 400:
                raise ApiError("UPSTREAM_ERROR", f"Genius returned HTTP {r.status_code}")
            data = pick_genius_artist(r.json().get("response", {}).get("hits", []), name)
            if data and is_placeholder(data.get("image_url")):
                data["image_url"] = None
            if data and is_placeholder(data.get("header_image_url")):
                data["header_image_url"] = None
            with self._lock:
                self._store(key, data)
        if not data:
            raise ApiError("NOT_FOUND", f"No Genius artist named {name!r}")
        return data
