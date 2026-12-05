"""Business logic shared by the API and the CLI."""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable

from ytmusicapi import LikeStatus

from . import normalize as nz
from .auth import AuthManager
from .client import Client
from .config import Config
from .errors import ApiError
from .radio import RadioSession
from .rules import apply_session_rules, artist_keys, is_skip
from .store import PlayStore

log = logging.getLogger("ytm_recs.service")

SESSION_TTL_S = 6 * 3600
MAX_SESSIONS = 50
MAX_PAGES_PER_REQUEST = 3
RATINGS = {"like": LikeStatus.LIKE, "dislike": LikeStatus.DISLIKE, "none": LikeStatus.INDIFFERENT}


class TTLCache:
    def __init__(self, ttl_s: float):
        self.ttl_s = ttl_s
        self._d: dict[Any, tuple[float, Any]] = {}
        self._lock = threading.Lock()

    def get_or_set(self, key: Any, fn: Callable[[], Any]) -> Any:
        with self._lock:
            hit = self._d.get(key)
            if hit and time.time() - hit[0] < self.ttl_s:
                return hit[1]
        value = fn()
        with self._lock:
            self._d[key] = (time.time(), value)
        return value

    def clear(self) -> None:
        with self._lock:
            self._d.clear()


class Recs:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.auth = AuthManager(cfg)
        self.client = Client(self.auth, cfg.min_request_interval_s)
        self.store = PlayStore(cfg.db_path)
        self.cache = TTLCache(cfg.cache_ttl_s)
        self.sessions: dict[str, RadioSession] = {}
        self.known: dict[str, dict] = {}  # video_id -> normalised track (for artists on /played)
        self.started = time.time()        # "session" for the artist-skip rule = this service run
        self._lock = threading.Lock()
        self._downloader = None
        self._genius = None
        self._mp3_lock = threading.Lock()

    # ------------------------------------------------------------------ MP3 copy of a song (GET /downloadsong)
    def song_mp3(self, video_id: str, wait_s: float = 300) -> tuple[Path, str]:
        """Path of an MP3 copy of the song and the file name to offer. Songs not in the library yet are downloaded
        first, ahead of other downloads (priority "now"), waiting up to wait_s."""
        from .mp3 import mp3_filename, source_tags, to_mp3
        video_id = (video_id or "").strip()
        if not video_id:
            raise ApiError("BAD_REQUEST", "video_id is required")
        d = self.downloader
        src = d.in_library(video_id)
        if not src:
            job = d.submit(video_id, "now")
            deadline = time.time() + wait_s
            while time.time() < deadline:
                j = d.jobs.get(job["job_id"])
                if j and j.finished:
                    break
                time.sleep(1)
            item = d.jobs[job["job_id"]].items[0]
            if item["state"] == "failed":
                raise ApiError("UPSTREAM_ERROR", f"Download failed: {item.get('error')}")
            src = item.get("path") if item["state"] in ("done", "skipped") else None
            if not src:
                raise ApiError("UPSTREAM_ERROR", f"Song is still downloading (job {job['job_id']}); try again shortly")
        src_p = Path(src)
        cache = Path(self.cfg.download_temp_dir) / "mp3"
        dst = cache / f"{video_id}.mp3"
        with self._mp3_lock:
            if cache.exists():   # cached copies live one day
                for old in cache.glob("*.mp3"):
                    if time.time() - old.stat().st_mtime > 86400:
                        old.unlink(missing_ok=True)
            if not dst.exists() or dst.stat().st_mtime < src_p.stat().st_mtime:
                try:
                    to_mp3(src_p, dst, self.cfg.ffmpeg_path)
                except Exception as e:  # noqa: BLE001
                    raise ApiError("UPSTREAM_ERROR", f"MP3 conversion failed: {e}") from e
        tags = source_tags(src_p)
        return dst, mp3_filename(tags.get("artists"), tags.get("title"), video_id)

    # ------------------------------------------------------------------ artist pictures (Genius)
    def artist_image(self, name: str) -> dict:
        if self._genius is None:
            from .genius import Genius
            self._genius = Genius(self.cfg.genius_access_token, self.cfg.config_dir / "genius.sqlite3")
        return self._genius.artist_image((name or "").strip())

    # ------------------------------------------------------------------ downloads (yt-dlp -> music library)
    @property
    def downloader(self):
        if self._downloader is None:
            from .downloader import Downloader, find_exe, navidrome_find_song, navidrome_scan
            c = self.cfg
            c.ffmpeg_path = find_exe(c.ffmpeg_path, "ffmpeg", [r"C:\Program Files\WinGet\Links\ffmpeg.exe"])
            c.node_path = find_exe(c.node_path, "node", [r"C:\Program Files\nodejs\node.exe"])
            hook = find = None
            if c.navidrome_user and c.navidrome_password:
                hook = lambda: navidrome_scan(c.navidrome_url, c.navidrome_user, c.navidrome_password)  # noqa: E731
                find = lambda it: navidrome_find_song(c.navidrome_url, c.navidrome_user, c.navidrome_password, it)  # noqa: E731
            self._downloader = Downloader(c, self.client.call, hook, find)
        return self._downloader

    def download(self, source: str, priority: str | None = None) -> dict:
        if not source:
            raise ApiError("BAD_REQUEST", "give a video_id, album_id (MPRE…/OLAK5uy_…) or playlist_id")
        return self.downloader.submit(source.strip(), priority)

    def download_many(self, video_ids: list[str], priority: str | None = None) -> dict:
        return self.downloader.submit_many(video_ids, priority=priority)

    def _prefetch(self, tracks: list[dict], label: str) -> None:
        """Radio tracks go straight into the download queue, in play order, so the next songs are on disk
        before the player reaches them. Never fails the radio call."""
        if not self.cfg.auto_download_radio or not tracks:
            return
        try:
            self.downloader.submit_many([t["video_id"] for t in tracks], label=label, priority="normal")
        except Exception as e:  # noqa: BLE001
            log.warning("radio prefetch failed: %s", e)

    def download_jobs(self) -> list[dict]:
        return [j.as_dict() for j in reversed(list(self.downloader.jobs.values()))]

    def download_job(self, job_id: str) -> dict:
        job = self.downloader.jobs.get(job_id)
        if not job:
            raise ApiError("NOT_FOUND", "Unknown download job")
        return job.as_dict()

    def library_track(self, video_id: str) -> dict:
        path = self.downloader.in_library(video_id)
        if not path:
            raise ApiError("NOT_FOUND", "Not downloaded")
        return {"video_id": video_id, "path": path}

    # ------------------------------------------------------------------ helpers
    def _remember(self, tracks: list[dict]) -> list[dict]:
        for t in tracks:
            if t.get("video_id"):
                self.known[t["video_id"]] = t
        if len(self.known) > 20000:
            self.known = dict(list(self.known.items())[-10000:])
        return tracks

    def _cache_key(self, name: str, *extra: Any) -> tuple:
        return (name, self.auth.active_mode, *extra)

    def _rule_inputs(self) -> dict:
        return {
            "recent_ids": self.store.recent_ids(self.cfg.recent_hours * 3600),
            "blocked_ids": self.store.skipped_ids(self.cfg.track_skip_limit),
            "blocked_artists": self.store.skipped_artists(self.started, self.cfg.artist_skip_limit),
        }

    def _prune_sessions(self) -> None:
        now = time.time()
        with self._lock:
            for sid in [s for s, v in self.sessions.items() if now - v.touched > SESSION_TTL_S]:
                del self.sessions[sid]
            while len(self.sessions) > MAX_SESSIONS:
                del self.sessions[min(self.sessions, key=lambda s: self.sessions[s].touched)]

    # ------------------------------------------------------------------ auth
    def auth_status(self) -> dict:
        exp = self.auth.token_expiry()
        return {"mode": self.auth.active_mode, "requested_mode": self.auth.requested_mode,
                "account_name": self.auth.account_name,
                "token_expires_at": exp, "token_expires_in_s": int(exp - time.time()) if exp else None,
                "error": self.auth.last_error}

    def login_start(self) -> dict:
        return self.auth.start_login()

    def login_poll(self) -> dict:
        r = self.auth.poll_login()
        if r["status"] == "done":
            self.client.rebuild()
            self.cache.clear()
            r["account_name"] = self.auth.account_name
            if self.auth.active_mode != "oauth":
                r = {"status": "error", "message": self.auth.last_error or "login saved but the token did not work"}
        return r

    def logout(self) -> None:
        self.auth.logout()
        self.client.rebuild()
        self.cache.clear()

    # ------------------------------------------------------------------ radio
    def _deliver(self, s: RadioSession, n: int) -> list[dict]:
        rules = self._rule_inputs()
        out: list[dict] = []
        pages = 0
        while True:
            prev = artist_keys(s.delivered[-1]) if s.delivered else set()
            picked = apply_session_rules(s.buffer, queue_ids=s.queue_ids, previous_artists=prev, n=n, **rules)
            if len(picked) >= n or s.exhausted or pages >= MAX_PAGES_PER_REQUEST:
                break
            got = self.client.call(lambda yt: s.fetch_page(yt))
            pages += 1
            if got == 0 and s.exhausted:
                picked = apply_session_rules(s.buffer, queue_ids=s.queue_ids, previous_artists=prev, n=n, **rules)
                break
        picked_ids = {t["video_id"] for t in picked}
        # tracks filtered out by the rules are dropped from the buffer; unpicked survivors stay for later
        keep_ok = {t["video_id"] for t in apply_session_rules(s.buffer, queue_ids=s.queue_ids,
                                                              previous_artists=set(), **rules)}
        s.buffer = [t for t in s.buffer if t["video_id"] in keep_ok and t["video_id"] not in picked_ids]
        s.delivered.extend(picked)
        s.touched = time.time()
        out = self._remember(picked)
        return out

    def radio(self, video_id: str, n: int = 10) -> dict:
        if not video_id:
            raise ApiError("BAD_REQUEST", "video_id is required")
        self._prune_sessions()
        s = RadioSession(seed_video_id=video_id)
        with self._lock:
            self.sessions[s.id] = s
        tracks = self._deliver(s, max(1, min(n, 100)))
        self._prefetch([{"video_id": video_id}] + tracks, f"radio:{s.id}")
        return {"session_id": s.id, "tracks": tracks, "continuation": not s.fallback}

    def radio_more(self, session_id: str, n: int = 10) -> dict:
        s = self.sessions.get(session_id)
        if not s:
            raise ApiError("NOT_FOUND", "Unknown or expired radio session; start a new one with /radio")
        tracks = self._deliver(s, max(1, min(n, 100)))
        self._prefetch(tracks, f"radio:{s.id}")
        return {"session_id": s.id, "tracks": tracks, "continuation": not s.fallback, "exhausted": s.exhausted}

    # ------------------------------------------------------------------ browse
    def home(self, limit: int = 10) -> list[dict]:
        def load():
            shelves = nz.normalize_home(self.client.call(lambda yt: yt.get_home(limit=limit)))
            for sh in shelves:
                self._remember([i for i in sh["items"] if i.get("kind") == "track"])
            return shelves
        return self.cache.get_or_set(self._cache_key("home", limit), load)

    def moods(self) -> list[dict]:
        return self.cache.get_or_set(self._cache_key("moods"),
                                     lambda: nz.normalize_moods(self.client.call(lambda yt: yt.get_mood_categories())))

    def mood(self, params: str, tracks_from: int = 1, n: int = 50) -> dict:
        def load():
            raw = self.client.call(lambda yt: yt.get_mood_playlists(params))
            playlists = [c for c in (nz.normalize_collection(r) for r in raw or []) if c]
            tracks: list[dict] = []
            seen: set[str] = set()
            for pl in playlists[:tracks_from]:
                tracks += self.playlist_tracks(pl["id"], n, seen=seen)
            return {"playlists": playlists, "tracks": tracks}
        return self.cache.get_or_set(self._cache_key("mood", params, tracks_from, n), load)

    def playlist_tracks(self, playlist_id: str, n: int = 100, seen: set[str] | None = None) -> list[dict]:
        raw = self.client.call(lambda yt: yt.get_playlist(playlist_id, limit=n))
        return self._remember(nz.normalize_tracks(raw.get("tracks") or [], seen=seen)[:n])

    def mixes(self) -> list[dict]:
        def load():
            found = nz.find_mixes(self.home(limit=20))
            if self.client.authenticated:  # saved mixes in the library
                try:
                    lib = self.client.call(lambda yt: yt.get_library_playlists(limit=100), needs_auth=True)
                    ids = {m["playlist_id"] for m in found}
                    for p in lib or []:
                        title, pid = p.get("title") or "", p.get("playlistId")
                        if pid and pid not in ids and nz.is_personal_mix(title):
                            found.append({"name": title, "playlist_id": pid,
                                          "thumbnail_url": nz.best_thumbnail(p.get("thumbnails")),
                                          "shelf_title": "Library"})
                except ApiError as e:
                    log.warning("library playlists unavailable: %s", e.message)
            return found
        return self.cache.get_or_set(self._cache_key("mixes"), load)

    def mix(self, name: str, n: int = 100) -> dict:
        for m in self.mixes():
            if m["name"].casefold() == name.casefold():
                return {**m, "tracks": self.playlist_tracks(m["playlist_id"], n)}
        raise ApiError("NOT_FOUND", f"No mix named {name!r}; see /mixes (personal mixes need a signed-in account)")

    def search(self, q: str, filter_: str = "songs", n: int = 20) -> list[dict]:
        if not q:
            raise ApiError("BAD_REQUEST", "q is required")
        if filter_ not in nz.SEARCH_FILTERS:
            raise ApiError("BAD_REQUEST", f"filter must be one of {sorted(nz.SEARCH_FILTERS)}")
        raw = self.client.call(lambda yt: yt.search(q, filter=filter_, limit=n))
        res = nz.normalize_search(raw, filter_)[:n]
        if filter_ in ("songs", "videos"):
            self._remember(res)
        return res

    # ------------------------------------------------------------------ feedback
    def played(self, video_id: str, seconds_played: float, duration_s: float | None,
               artists: list[str] | None = None) -> dict:
        if not video_id:
            raise ApiError("BAD_REQUEST", "video_id is required")
        known = self.known.get(video_id) or {}
        names = artists if artists is not None else known.get("artists") or []
        dur = duration_s if duration_s is not None else known.get("duration_s")
        skipped = is_skip(seconds_played, dur, self.cfg.skip_seconds)
        self.store.log_play(video_id, sorted(artist_keys({"artists": names})), seconds_played, dur, skipped)
        history = None
        if self.cfg.add_to_history and not skipped:
            if not self.client.authenticated:
                history = "skipped: not signed in"
            else:
                def add(yt):
                    song = yt.get_song(video_id)
                    return yt.add_history_item(song).status_code
                status = self.client.call(add, needs_auth=True)
                history = "added" if status == 204 else f"unexpected status {status}"
        return {"video_id": video_id, "skipped": skipped, "history": history}

    def rate(self, video_id: str, rating: str) -> dict:
        if rating not in RATINGS:
            raise ApiError("BAD_REQUEST", "rating must be like, dislike or none")
        self.client.call(lambda yt: yt.rate_song(video_id, RATINGS[rating]), needs_auth=True)
        if video_id in self.known:
            self.known[video_id]["like_status"] = RATINGS[rating].value
        self.cache.clear()
        return {"video_id": video_id, "rating": rating}

    # ------------------------------------------------------------------ selftest
    def selftest(self, seed_query: str = "Daft Punk Around the World") -> list[dict]:
        """Call each feature once and report which still work."""
        results = []

        def check(name: str, fn: Callable[[], Any], summary: Callable[[Any], str], needs_auth: bool = False,
                  optional: bool = False):
            if needs_auth and not self.client.authenticated:
                results.append({"check": name, "ok": None, "detail": "skipped (not signed in)"})
                return None
            t0 = time.time()
            try:
                v = fn()
                results.append({"check": name, "ok": True, "detail": summary(v),
                                "ms": int((time.time() - t0) * 1000)})
                return v
            except Exception as e:  # noqa: BLE001
                detail = f"{e.code}: {e.message}" if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
                results.append({"check": name, "ok": None if optional else False,
                                "detail": ("not working (optional, nothing depends on it): " if optional else "")
                                          + detail})
            return None

        self.cache.clear()
        check("auth", self.auth_status, lambda s: f"mode={s['mode']} account={s['account_name']}")
        songs = check("search songs", lambda: self.search(seed_query, "songs", 5), lambda r: f"{len(r)} tracks")
        for f in ("videos", "albums", "artists"):
            check(f"search {f}", lambda f=f: self.search(seed_query, f, 3), lambda r: f"{len(r)} results")
        seed = songs[0]["video_id"] if songs else "Jb6gcoR266U"
        r = check("radio", lambda: self.radio(seed, 10), lambda r: f"{len(r['tracks'])} tracks, "
                                                                    f"continuation={r['continuation']}")
        if r:
            check("radio more (continuation)", lambda: self.radio_more(r["session_id"], 60),
                  lambda m: f"{len(m['tracks'])} tracks, continuation={m['continuation']}")
        check("home", lambda: self.home(), lambda h: f"{len(h)} shelves")
        moods = check("moods", self.moods, lambda m: f"{len(m)} categories")
        if moods:
            check("mood playlists", lambda: self.mood(moods[0]["params"]),
                  lambda m: f"{len(m['playlists'])} playlists, {len(m['tracks'])} tracks")
        check("mixes", self.mixes, lambda m: f"{len(m)} mixes" + ("" if m else " (expected 0 when anonymous)"))
        check("account info", lambda: self.client.call(lambda yt: yt.get_account_info(), needs_auth=True),
              lambda a: f"name={a.get('accountName')}", needs_auth=True)
        check("history read", lambda: self.client.call(lambda yt: yt.get_history(), needs_auth=True),
              lambda h: f"{len(h)} items", needs_auth=True, optional=True)
        check("get_song (for history)", lambda: self.client.call(lambda yt: yt.get_song(seed)),
              lambda s: "playbackTracking present" if s.get("playbackTracking") else "NO playbackTracking")
        return results
