"""FastAPI app (port 4610 by default)."""
from __future__ import annotations

from fastapi import FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

from .config import Config
from .errors import ApiError
from .service import Recs


class PlayedIn(BaseModel):
    video_id: str
    seconds_played: float = Field(ge=0)
    duration_s: float | None = Field(default=None, ge=0)
    artists: list[str] | None = None  # optional; otherwise taken from tracks this service returned


class DownloadQueueIn(BaseModel):
    video_ids: list[str]             # downloaded one after another, in this order
    priority: str | None = None      # "now" (jump ahead of other jobs) | "normal"; default: "now" for 1 id


class DownloadIn(BaseModel):
    video_id: str | None = None      # one track
    album_id: str | None = None      # MPRE... browse id or OLAK5uy_... album playlist
    playlist_id: str | None = None   # any playlist (each track tagged with its own album)
    priority: str | None = None      # "now" | "normal"; default: "now" for a single video, else "normal"


class RateIn(BaseModel):
    video_id: str
    rating: str  # like | dislike | none


def create_app(cfg: Config, recs: Recs | None = None) -> FastAPI:
    app = FastAPI(title="ytm_recs", version="1.0.0")
    app.state.recs = recs or Recs(cfg)
    r: Recs = app.state.recs

    @app.exception_handler(ApiError)
    async def api_error(_: Request, e: ApiError):
        return JSONResponse(e.as_dict(), status_code=e.status)

    @app.get("/health")
    def health():
        return {"ok": True, "auth_mode": r.auth.active_mode}

    @app.get("/auth/status")
    def auth_status():
        return r.auth_status()

    @app.post("/auth/login/start")
    def login_start():
        return r.login_start()

    @app.get("/auth/login/poll")
    def login_poll():
        return r.login_poll()

    @app.post("/auth/logout")
    def logout():
        r.logout()
        return r.auth_status()

    @app.get("/radio")
    def radio(video_id: str, n: int = Query(10, ge=1, le=100)):
        return r.radio(video_id, n)

    @app.get("/radio/more")
    def radio_more(session_id: str, n: int = Query(10, ge=1, le=100)):
        return r.radio_more(session_id, n)

    @app.get("/home")
    def home(limit: int = Query(10, ge=1, le=30)):
        return r.home(limit)

    @app.get("/moods")
    def moods():
        return r.moods()

    @app.get("/moods/{params}")
    def mood(params: str, tracks_from: int = Query(1, ge=0, le=5), n: int = Query(50, ge=1, le=200)):
        return r.mood(params, tracks_from, n)

    @app.get("/mixes")
    def mixes():
        return r.mixes()

    @app.get("/mixes/{name}")
    def mix(name: str, n: int = Query(100, ge=1, le=500)):
        return r.mix(name, n)

    @app.get("/playlist/{playlist_id}")
    def playlist(playlist_id: str, n: int = Query(100, ge=1, le=500)):
        return r.playlist_tracks(playlist_id, n)

    @app.get("/search")
    def search(q: str, filter: str = "songs", n: int = Query(20, ge=1, le=50)):  # noqa: A002
        return r.search(q, filter, n)

    @app.post("/played")
    def played(body: PlayedIn):
        return r.played(body.video_id, body.seconds_played, body.duration_s, body.artists)

    @app.post("/rate")
    def rate(body: RateIn):
        return r.rate(body.video_id, body.rating)

    @app.post("/download")
    def download(body: DownloadIn):
        return r.download(body.video_id or body.album_id or body.playlist_id or "", body.priority)

    @app.post("/download/queue")
    def download_queue(body: DownloadQueueIn):
        return r.download_many(body.video_ids, body.priority)

    @app.get("/downloads")
    def downloads():
        return r.download_jobs()

    @app.get("/downloads/{job_id}")
    def download_job(job_id: str):
        return r.download_job(job_id)

    @app.get("/downloadsong")
    def downloadsong(video_id: str):
        """The song as an MP3 file (Content-Disposition: attachment). Downloads it first if it is not in the library."""
        path, filename = r.song_mp3(video_id)
        return FileResponse(path, media_type="audio/mpeg", filename=filename)

    @app.get("/artist/image")
    def artist_image(name: str):
        return r.artist_image(name)

    @app.get("/library/track/{video_id}")
    def library_track(video_id: str):
        return r.library_track(video_id)

    @app.get("/selftest")
    def selftest():
        return r.selftest()

    return app
