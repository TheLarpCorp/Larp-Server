"""Download queue: yt-dlp (Python package, pinned) -> tag with mutagen -> D:\\media\\data\\music -> Navidrome scan.

One worker thread, one track at a time; items of "now" jobs (single songs the user clicked) go before any
other queued item, the item in progress always finishes. Finished files are recorded in SQLite (video_id -> path) so the same
track is never downloaded twice and the player can ask "is this in the library?".
"""
from __future__ import annotations

import hashlib
import logging
import os
import random
import secrets
import shutil
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import requests

from .errors import ApiError
from .library import (classify_id, clean_video_title, match_song, needs_song_lookup, plan_album, plan_single,
                      pick_navidrome_song, single_item, split_artist_title, track_path)
from .normalize import best_thumbnail
from .tagging import read_tags, write_tags

log = logging.getLogger("ytm_recs.download")

SCHEMA = """
CREATE TABLE IF NOT EXISTS downloads (
    video_id TEXT PRIMARY KEY,
    path TEXT NOT NULL,
    title TEXT, artist TEXT, album TEXT,
    added_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS navidrome (
    video_id TEXT PRIMARY KEY,
    song_id TEXT NOT NULL
);
"""


@dataclass
class Job:
    source: str
    kind: str
    items: list[dict]
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    created: float = field(default_factory=time.time)
    finished: float | None = None
    priority: str = "normal"          # "now" | "normal"
    covers: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        states = [i["state"] for i in self.items]
        done = all(s in ("done", "skipped", "failed") for s in states)
        return {"job_id": self.id, "source": self.source, "kind": self.kind, "priority": self.priority,
                "state": "finished" if done else ("running" if any(s in ("downloading", "importing") for s in states) else "queued"),
                "counts": {s: states.count(s) for s in sorted(set(states))},
                "created": self.created, "finished": self.finished,
                "items": [{k: i.get(k) for k in ("video_id", "title", "artists", "album", "track_number", "state",
                                                  "path", "navidrome_id", "error")} for i in self.items]}


class Downloader:
    def __init__(self, cfg, call: Callable, on_finished: Callable[[], None] | None = None,
                 find_song: Callable[[dict], str | None] | None = None, import_timeout_s: float = 90):
        """cfg: Config; call: Client.call (ytmusicapi access with retries); find_song: item -> Navidrome song id."""
        self.cfg = cfg
        self.call = call
        self.on_finished = on_finished
        self.find_song = find_song
        self.import_timeout_s = import_timeout_s
        self.music_dir = Path(cfg.music_dir)
        self.temp_dir = Path(cfg.download_temp_dir)
        self.jobs: dict[str, Job] = {}
        self._pending: list[Job] = []     # jobs with queued items, FIFO within each priority
        self._cv = threading.Condition()
        self._db = str(cfg.config_dir / "downloads.sqlite3")
        Path(self._db).parent.mkdir(parents=True, exist_ok=True)
        with sqlite3.connect(self._db) as c:
            c.executescript(SCHEMA)
        self._worker = threading.Thread(target=self._run, name="downloader", daemon=True)
        self._worker.start()

    # ------------------------------------------------------------------ library index
    def in_library(self, video_id: str) -> str | None:
        with sqlite3.connect(self._db) as c:
            row = c.execute("SELECT path FROM downloads WHERE video_id=?", (video_id,)).fetchone()
        return row[0] if row and Path(row[0]).exists() else None

    def _record(self, item: dict, path: Path, alias: str | None = None) -> None:
        """Index the file under the downloaded videoId and the requested one (music video -> song swap)."""
        with sqlite3.connect(self._db) as c:
            for vid in {item["video_id"], alias} - {None}:
                c.execute("INSERT OR REPLACE INTO downloads VALUES (?,?,?,?,?,?)",
                          (vid, str(path), item.get("title"), ", ".join(item.get("artists") or []),
                           item.get("album"), time.time()))

    def _row(self, video_id: str) -> tuple | None:
        with sqlite3.connect(self._db) as c:
            return c.execute("SELECT title, artist, album FROM downloads WHERE video_id=?", (video_id,)).fetchone()

    def _stored_song_id(self, *video_ids: str | None) -> str | None:
        with sqlite3.connect(self._db) as c:
            for v in video_ids:
                if v:
                    row = c.execute("SELECT song_id FROM navidrome WHERE video_id=?", (v,)).fetchone()
                    if row:
                        return row[0]
        return None

    def _store_song_id(self, song_id: str, *video_ids: str | None) -> None:
        with sqlite3.connect(self._db) as c:
            for v in {v for v in video_ids if v}:
                c.execute("INSERT OR REPLACE INTO navidrome VALUES (?,?)", (v, song_id))

    def _fill_skipped(self, item: dict) -> None:
        """Skipped item: title/artists/album/track_number from the file's tags, else the download record."""
        tags = read_tags(Path(item["path"])) if item.get("path") else {}
        row = self._row(item.get("requested_id") or item["video_id"]) or self._row(item["video_id"])
        db = {"title": row[0], "artists": [a for a in (row[1] or "").split(", ") if a], "album": row[2]} if row else {}
        for k in ("title", "artists", "album", "track_number"):
            if not item.get(k):
                item[k] = tags.get(k) or db.get(k) or item.get(k)

    # ------------------------------------------------------------------ planning (uses ytmusicapi)
    def _album(self, browse_id: str) -> dict:
        return self.call(lambda yt: yt.get_album(browse_id))

    def plan(self, source: str) -> tuple[str, list[dict]]:
        kind = classify_id(source)
        if kind == "album_playlist":
            browse = self.call(lambda yt: yt.get_album_browse_id(source))
            if not browse:
                raise ApiError("NOT_FOUND", f"No album for {source}")
            source, kind = browse, "album"
        if kind == "album":
            items = plan_album(self._album(source), source)
        elif kind == "playlist":
            pl = self.call(lambda yt: yt.get_playlist(source, limit=None))
            albums: dict[str, dict] = {}
            items = []
            for t in pl.get("tracks") or []:
                if not t.get("videoId") or t.get("isAvailable") is False:
                    continue
                aid = (t.get("album") or {}).get("id") if isinstance(t.get("album"), dict) else None
                if aid and aid not in albums:
                    try:
                        albums[aid] = self._album(aid)
                    except ApiError:
                        albums[aid] = None
                items.append(plan_single(t, albums.get(aid) if aid else None, aid))
        else:
            # single videos are planned by the worker (no ytmusicapi calls while the client waits)
            items = [{"video_id": source, "requested_id": source, "title": None, "artists": [], "album": None,
                      "track_number": None, "lazy": True}]
        if not items:
            raise ApiError("NOT_FOUND", "Nothing downloadable found")
        return kind, items

    def plan_video(self, video_id: str) -> dict:
        """One videoId -> download item. Music videos / uploads without an album are swapped for the official
        song version (same title + artist in a 'songs' search) when YouTube Music has one."""
        w = self.call(lambda yt: yt.get_watch_playlist(videoId=video_id, limit=1))
        track = next((t for t in w.get("tracks") or [] if t.get("videoId") == video_id), None)
        if not track:
            raise ApiError("NOT_FOUND", f"YouTube Music has no track {video_id}")
        if needs_song_lookup(track):
            artists = [a["name"] for a in track.get("artists") or [] if a.get("name")]
            up_artist, name = split_artist_title(clean_video_title(track.get("title")))
            want_artists = [up_artist] if up_artist else artists
            query = f"{name} {want_artists[0] if want_artists else ''}".strip()
            try:
                found = self.call(lambda yt: yt.search(query, filter="songs", limit=5))
            except ApiError:
                found = []
            song = match_song(found, name, want_artists)
            if song:
                log.info("%s is a video without album; using song %s (%s)", video_id, song["videoId"],
                         (song.get("album") or {}).get("name"))
                track = {**song, "album": song.get("album")}
            else:
                return single_item(video_id, track.get("title"), artists, track.get("year"),
                                   best_thumbnail(track.get("thumbnail") or track.get("thumbnails")))
        aid = (track.get("album") or {}).get("id") if isinstance(track.get("album"), dict) else None
        album = None
        if aid:
            try:
                album = self._album(aid)
            except ApiError as e:
                log.warning("album %s unavailable (%s); downloading as a single", aid, e.message)
        return plan_single(track, album, aid)

    def submit(self, source: str, priority: str | None = None) -> dict:
        kind, items = self.plan(source)
        return self._enqueue(source, kind, items, priority)

    def submit_many(self, video_ids: list[str], label: str = "queue", priority: str | None = None) -> dict:
        """Queue several videoIds as one job, downloaded one after another in this order."""
        seen: set[str] = set()
        items = []
        for v in video_ids:
            v = (v or "").strip()
            if v and v not in seen:
                seen.add(v)
                items.append({"video_id": v, "requested_id": v, "title": None, "artists": [], "album": None,
                              "track_number": None, "lazy": True})
        if not items:
            raise ApiError("BAD_REQUEST", "no video_ids")
        return self._enqueue(label, "queue", items, priority)

    def _enqueue(self, source: str, kind: str, items: list[dict], priority: str | None = None) -> dict:
        """priority: "now" | "normal"; default "now" for a one-song job, else "normal"."""
        if priority not in (None, "now", "normal"):
            raise ApiError("BAD_REQUEST", "priority must be \"now\" or \"normal\"")
        for i in items:
            i["state"], i["path"], i["error"], i["navidrome_id"] = "queued", None, None, None
        job = Job(source=source, kind=kind, items=items, priority=priority or ("now" if len(items) == 1 else "normal"))
        with self._cv:
            self.jobs[job.id] = job
            while len(self.jobs) > 200:
                del self.jobs[next(iter(self.jobs))]
            self._pending.append(job)
            self._cv.notify()
        return job.as_dict()

    def _next_item(self) -> tuple[Job, dict]:
        """Blocks until something is queued: first queued item of the oldest "now" job, else of the oldest job."""
        with self._cv:
            while True:
                for want in ("now", "normal"):
                    for job in self._pending:
                        if job.priority == want:
                            item = next((i for i in job.items if i["state"] == "queued"), None)
                            if item:
                                item["state"] = "downloading"   # claimed; _one sets it again when it starts
                                return job, item
                self._cv.wait()

    def _job_step_done(self, job: Job) -> None:
        if any(i["state"] in ("queued", "downloading", "importing") for i in job.items):
            return
        with self._cv:
            if job in self._pending:
                self._pending.remove(job)
        job.finished = time.time()
        if self.on_finished and any(i["state"] == "done" for i in job.items):
            try:
                self.on_finished()
            except Exception as e:  # noqa: BLE001
                log.warning("post-download hook failed: %s", e)

    # ------------------------------------------------------------------ worker
    def _run(self) -> None:
        while True:
            job, item = self._next_item()
            downloaded = False
            try:
                self._one(item, job.covers)
                downloaded = item["state"] == "done"
                if item["state"] in ("done", "skipped"):
                    self._await_import(item)
            except Exception as e:  # noqa: BLE001 - never let the worker die
                log.exception("download item %s of job %s crashed", item.get("video_id"), job.id)
                item["state"], item["error"] = "failed", f"{type(e).__name__}: {str(e)[:300]}"
            finally:
                self._job_step_done(job)
            if downloaded:
                time.sleep(random.uniform(1.0, 3.0))  # be gentle with YouTube

    def _await_import(self, item: dict) -> None:
        """A new file is "importing" until Navidrome has it; then "done" with navidrome_id, so a client can use
        the song (playlists, albums, stream) the moment the job says done."""
        if not self.find_song:
            return
        final_state = item["state"]
        ids = (item.get("requested_id"), item["video_id"])
        if final_state == "skipped":
            self._fill_skipped(item)
            stored = self._stored_song_id(*ids)
            if stored:
                item["navidrome_id"], item["error"] = stored, None
                return
        item["state"] = "importing"
        deadline = time.time() + self.import_timeout_s
        nudged = False
        while True:
            try:
                item["navidrome_id"] = self.find_song(item)
            except Exception as e:  # noqa: BLE001
                log.warning("navidrome lookup failed: %s", e)
                item["navidrome_id"] = None
            if item["navidrome_id"]:
                item["error"] = None
                self._store_song_id(item["navidrome_id"], *ids)
                break
            if time.time() >= deadline:
                break
            if not nudged and self.on_finished:   # the watcher usually beats this; startScan is the fallback
                nudged = True
                try:
                    self.on_finished()
                except Exception as e:  # noqa: BLE001
                    log.warning("navidrome scan failed: %s", e)
            time.sleep(2)
        if not item["navidrome_id"]:
            item["error"] = "file saved, but Navidrome has not imported it yet"
            log.warning("%s: %s (%s)", item["video_id"], item["error"], item.get("path"))
        item["state"] = final_state

    def _cover(self, url: str | None, cache: dict) -> bytes | None:
        if not url:
            return None
        if url not in cache:
            try:
                r = requests.get(url, timeout=20)
                r.raise_for_status()
                cache[url] = r.content
            except requests.RequestException as e:
                log.warning("cover download failed: %s", e)
                cache[url] = None
        return cache[url]

    def _one(self, item: dict, covers: dict) -> None:
        requested = item.get("requested_id") or item["video_id"]
        existing = self.in_library(requested) or self.in_library(item["video_id"])
        if existing:
            item["state"], item["path"] = "skipped", existing
            return
        if item.pop("lazy", False):
            try:
                planned = self.plan_video(requested)
            except Exception as e:  # noqa: BLE001
                item["state"], item["error"] = "failed", f"lookup: {getattr(e, 'message', e)}"
                log.error("download %s failed: %s", requested, item["error"])
                return
            item.update(planned)
            item["requested_id"] = requested
            existing = self.in_library(item["video_id"])
            if existing:
                self._record(item, Path(existing), alias=requested)
                item["state"], item["path"] = "skipped", existing
                return
        # Same album/track already on disk (e.g. downloaded under another videoId of the same song)?
        for ext in (".opus", ".m4a", ".ogg", ".mp3", ".flac"):
            same = track_path(self.music_dir, item, ext)
            if same.exists():
                self._record(item, same, alias=item.get("requested_id"))
                item["state"], item["path"] = "skipped", str(same)
                return
        item["state"] = "downloading"
        work = self.temp_dir / uuid.uuid4().hex[:8]
        try:
            work.mkdir(parents=True, exist_ok=True)
            src = self._ytdlp_retry(item["video_id"], work)
            final = track_path(self.music_dir, item, src.suffix)
            cover = self._cover(item.get("cover_url"), covers)
            write_tags(src, item, cover)
            final.parent.mkdir(parents=True, exist_ok=True)
            if final.exists():
                final = final.with_name(f"{final.stem} [{item['video_id']}]{final.suffix}")
            shutil.move(str(src), final)
            if cover and item.get("album") and not (final.parent / "cover.jpg").exists():
                (final.parent / "cover.jpg").write_bytes(cover)
            self._record(item, final, alias=item.get("requested_id"))
            item["state"], item["path"] = "done", str(final)
            log.info("downloaded %s -> %s", item["video_id"], final)
        except Exception as e:  # noqa: BLE001
            item["state"], item["error"] = "failed", f"{type(e).__name__}: {str(e)[:300]}"
            log.error("download %s failed: %s", item["video_id"], item["error"])
        finally:
            shutil.rmtree(work, ignore_errors=True)

    def _ytdlp_retry(self, video_id: str, workdir: Path) -> Path:
        """yt-dlp with 3 attempts (YouTube throttling / transient network errors are common)."""
        for attempt, delay in enumerate((5, 15, None), 1):
            try:
                return self._ytdlp(video_id, workdir)
            except Exception as e:  # noqa: BLE001
                if delay is None:
                    raise
                log.warning("yt-dlp attempt %d for %s failed (%s); retrying in %ds", attempt, video_id,
                            str(e).splitlines()[0][:200], delay)
                for p in workdir.iterdir():
                    p.unlink(missing_ok=True)
                time.sleep(delay)
        raise AssertionError("unreachable")

    def _ytdlp(self, video_id: str, workdir: Path) -> Path:
        import yt_dlp  # imported lazily: only the download feature needs it

        opts = {
            "format": "bestaudio/best",
            "outtmpl": str(workdir / "%(id)s.%(ext)s"),
            "quiet": True,
            "noprogress": True,
            "noplaylist": True,
            "postprocessors": [{"key": "FFmpegExtractAudio", "preferredcodec": "best"}],
        }
        if self.cfg.ffmpeg_path:
            opts["ffmpeg_location"] = self.cfg.ffmpeg_path
        if self.cfg.node_path:
            opts["js_runtimes"] = {"node": {"path": self.cfg.node_path}}
        with yt_dlp.YoutubeDL(opts) as y:
            info = y.extract_info(f"https://music.youtube.com/watch?v={video_id}", download=True)
        files = [Path(d["filepath"]) for d in info.get("requested_downloads") or [] if d.get("filepath")]
        files = [f for f in files if f.exists()] or [p for p in workdir.iterdir() if p.is_file()]
        if not files:
            raise RuntimeError("yt-dlp produced no file")
        return files[0]


def _subsonic(url: str, user: str, password: str, endpoint: str, **params) -> dict:
    salt = secrets.token_hex(6)
    params.update(u=user, t=hashlib.md5((password + salt).encode()).hexdigest(), s=salt, v="1.16.1",
                  c="ytm_recs", f="json")
    r = requests.get(url.rstrip("/") + "/rest/" + endpoint, params=params, timeout=20)
    r.raise_for_status()
    body = r.json().get("subsonic-response", {})
    if body.get("status") != "ok":
        raise RuntimeError(f"Navidrome {endpoint} returned {body.get('error') or body.get('status')}")
    return body


def navidrome_find_song(url: str, user: str, password: str, item: dict) -> str | None:
    """search3.view by title, then pick_navidrome_song. Verified against Navidrome 0.65.0."""
    body = _subsonic(url, user, password, "search3.view", query=item.get("title") or "", songCount=20,
                     albumCount=0, artistCount=0)
    return pick_navidrome_song(body.get("searchResult3", {}).get("song", []), item)


def navidrome_scan(url: str, user: str, password: str) -> None:
    """Subsonic startScan.view (token auth: t = md5(password + salt)). Verified against Navidrome 0.65.0."""
    salt = secrets.token_hex(6)
    params = {"u": user, "t": hashlib.md5((password + salt).encode()).hexdigest(), "s": salt,
              "v": "1.16.1", "c": "ytm_recs", "f": "json"}
    r = requests.get(url.rstrip("/") + "/rest/startScan.view", params=params, timeout=20)
    r.raise_for_status()
    status = r.json().get("subsonic-response", {}).get("status")
    if status != "ok":
        raise RuntimeError(f"Navidrome startScan returned {status}")
    log.info("Navidrome scan started")


def find_exe(configured: str, name: str, fallbacks: list[str]) -> str:
    """Configured path, else PATH, else known locations, else ' (yt-dlp then uses its defaults)."""
    if configured:
        return configured
    hit = shutil.which(name)
    if hit:
        return hit
    return next((p for p in fallbacks if os.path.exists(p)), "")
