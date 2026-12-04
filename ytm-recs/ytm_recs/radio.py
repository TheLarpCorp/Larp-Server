"""Radio sessions with real continuation (YT Music's endless autoplay).

ytmusicapi 1.12.4's get_watch_playlist() follows continuations internally but does not return the token, so we
send the same "next" request it sends (mixins/watch.py) through YTMusic._send_request and keep the token:
- first page: contents.singleColumnMusicWatchNextResultsRenderer.tabbedRenderer.watchNextTabbedResultsRenderer
  .tabs[0].tabRenderer.content.musicQueueRenderer.content.playlistPanelRenderer
- token: playlistPanelRenderer.continuations[0].nextRadioContinuationData.continuation
- next page: _send_request("next", body, "&ctoken=T&continuation=T") -> continuationContents.playlistPanelContinuation
Checked live on 2026-12-04: 4 pages of ~49-50 distinct tracks each.
If YouTube changes this layout, we fall back to get_watch_playlist(radio=True) seeded from the last track.
"""
from __future__ import annotations

import logging
import time
import uuid
from dataclasses import dataclass, field

from ytmusicapi import YTMusic
from ytmusicapi.navigation import nav
from ytmusicapi.parsers.watch import parse_watch_playlist

from .client import call_private
from .errors import ApiError
from .normalize import normalize_tracks

log = logging.getLogger("ytm_recs.radio")

PANEL_PATH = ["contents", "singleColumnMusicWatchNextResultsRenderer", "tabbedRenderer",
              "watchNextTabbedResultsRenderer", "tabs", 0, "tabRenderer", "content", "musicQueueRenderer",
              "content", "playlistPanelRenderer"]


def radio_body(video_id: str) -> dict:
    """Same body as get_watch_playlist(videoId=..., radio=True) in ytmusicapi 1.12.4."""
    return {"enablePersistentPlaylistPanel": True, "isAudioOnly": True,
            "tunerSettingValue": "AUTOMIX_SETTING_NORMAL", "videoId": video_id,
            "playlistId": "RDAMVM" + video_id, "params": "wAEB"}


def continuation_token(panel: dict) -> str | None:
    """Pure: token from a playlistPanelRenderer / playlistPanelContinuation."""
    for c in panel.get("continuations") or []:
        for key in ("nextRadioContinuationData", "nextContinuationData"):
            tok = (c.get(key) or {}).get("continuation")
            if tok:
                return tok
    return None


def panel_from_first(response: dict) -> dict:
    panel = nav(response, PANEL_PATH, True)
    if not panel or "contents" not in panel:
        raise ApiError("UPSTREAM_CHANGED", "Radio response has no playlistPanelRenderer")
    return panel


def panel_from_continuation(response: dict) -> dict:
    panel = (response.get("continuationContents") or {}).get("playlistPanelContinuation")
    if not panel or "contents" not in panel:
        raise ApiError("UPSTREAM_CHANGED", "Radio continuation has no playlistPanelContinuation")
    return panel


@dataclass
class RadioSession:
    seed_video_id: str
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:12])
    token: str | None = None
    buffer: list[dict] = field(default_factory=list)      # normalised, not yet delivered
    delivered: list[dict] = field(default_factory=list)   # in delivery order
    seen: set[str] = field(default_factory=set)           # every id fetched (dedupe across pages)
    exhausted: bool = False
    fallback: bool = False
    created: float = field(default_factory=time.time)
    touched: float = field(default_factory=time.time)

    @property
    def queue_ids(self) -> set[str]:
        return {t["video_id"] for t in self.delivered} | {self.seed_video_id}

    def add_raw(self, raw_tracks: list) -> int:
        new = normalize_tracks(raw_tracks, seen=self.seen)
        self.buffer.extend(new)
        return len(new)

    def fetch_page(self, yt: YTMusic) -> int:
        """Fetch the next page into the buffer. Returns the number of new tracks."""
        if self.exhausted:
            return 0
        send = None
        if not self.fallback:
            try:
                send = call_private(yt, "_send_request")
            except ApiError:
                self.fallback = True
        if not self.fallback:
            body = radio_body(self.seed_video_id)
            try:
                if self.token is None and not self.seen:
                    panel = panel_from_first(send("next", body))
                else:
                    if not self.token:
                        self.exhausted = True
                        return 0
                    params = f"&ctoken={self.token}&continuation={self.token}"
                    panel = panel_from_continuation(send("next", body, params))
                self.token = continuation_token(panel)
                return self.add_raw(parse_watch_playlist(panel["contents"]))
            except (ApiError, KeyError, IndexError, TypeError) as e:
                log.warning("radio continuation failed (%s); falling back to get_watch_playlist",
                            getattr(e, "message", f"{type(e).__name__}: {e}"))
                self.fallback = True
        # Fallback: a new radio seeded from the most recent track, deduped against everything seen.
        seed = (self.delivered[-1]["video_id"] if self.delivered else
                self.buffer[-1]["video_id"] if self.buffer else self.seed_video_id)
        res = yt.get_watch_playlist(videoId=seed, radio=True, limit=50)
        n = self.add_raw(res.get("tracks") or [])
        if n == 0:
            self.exhausted = True
        return n
