"""One shared YTMusic client: serialised calls, spacing between requests, retry with backoff,
and mapping of failures to AUTH_EXPIRED / RATE_LIMITED / UPSTREAM_CHANGED / UPSTREAM_ERROR."""
from __future__ import annotations

import logging
import re
import threading
import time
from typing import Any, Callable, TypeVar

import requests
from ytmusicapi import YTMusic
from ytmusicapi.exceptions import YTMusicServerError, YTMusicUserError

from .auth import AuthManager
from .errors import ApiError

log = logging.getLogger("ytm_recs.client")
T = TypeVar("T")

_HTTP_CODE = re.compile(r"Server returned HTTP (\d{3})")  # ytmusic.py _send_request message format
RETRY_DELAYS = (1.0, 2.0, 4.0)


def http_status_of(exc: BaseException) -> int | None:
    m = _HTTP_CODE.search(str(exc))
    return int(m.group(1)) if m else None


def classify(exc: BaseException) -> ApiError:
    """Map an exception from ytmusicapi/requests to an ApiError (pure; unit-tested)."""
    if isinstance(exc, ApiError):
        return exc
    if isinstance(exc, YTMusicServerError):
        code = http_status_of(exc)
        if code == 429:
            return ApiError("RATE_LIMITED", "YouTube Music is rate limiting requests; try again later")
        if code in (401, 403):
            return ApiError("AUTH_EXPIRED", "YouTube Music rejected the credentials; re-run login")
        if code == 404:
            return ApiError("NOT_FOUND", "YouTube Music says this item does not exist")
        return ApiError("UPSTREAM_ERROR", f"YouTube Music error: {str(exc).splitlines()[0]}")
    if isinstance(exc, YTMusicUserError):
        msg = str(exc)
        if "authenticat" in msg.lower() or "login" in msg.lower():
            return ApiError("AUTH_REQUIRED", "This needs a signed-in account (oauth or browser mode)")
        return ApiError("BAD_REQUEST", msg)
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return ApiError("UPSTREAM_ERROR", f"Network error talking to YouTube Music ({type(exc).__name__})")
    if isinstance(exc, (KeyError, IndexError, TypeError, AttributeError, ValueError)):
        # ytmusicapi navigates fixed JSON paths; these mean YouTube changed its response layout.
        return ApiError("UPSTREAM_CHANGED", f"Unexpected YouTube Music response ({type(exc).__name__}: {exc}). "
                                            "Try updating ytmusicapi.")
    return ApiError("UPSTREAM_ERROR", f"{type(exc).__name__}: {exc}")


def is_retryable(exc: BaseException) -> bool:
    if isinstance(exc, (requests.ConnectionError, requests.Timeout)):
        return True
    code = http_status_of(exc) if isinstance(exc, YTMusicServerError) else None
    return code is not None and (code == 429 or code >= 500)


class Client:
    def __init__(self, auth: AuthManager, min_interval_s: float = 0.25, sleep: Callable[[float], None] = time.sleep):
        self.auth = auth
        self.min_interval_s = min_interval_s
        self._sleep = sleep
        self._lock = threading.RLock()
        self._last_call = 0.0
        self.yt: YTMusic = auth.build()

    @property
    def authenticated(self) -> bool:
        return self.auth.active_mode != "anonymous"

    def rebuild(self) -> None:
        with self._lock:
            self.yt = self.auth.build()

    def call(self, fn: Callable[[YTMusic], T], *, needs_auth: bool = False) -> T:
        if needs_auth and not self.authenticated:
            raise ApiError("AUTH_REQUIRED", "This needs a signed-in account (oauth or browser mode). "
                                            + (self.auth.last_error or ""))
        with self._lock:
            try:
                self.auth.ensure_token(self.yt)
            except ApiError:
                self._degrade()
                if needs_auth:
                    raise
            for attempt in range(len(RETRY_DELAYS) + 1):
                wait = self.min_interval_s - (time.monotonic() - self._last_call)
                if wait > 0:
                    self._sleep(wait)
                try:
                    return fn(self.yt)
                except Exception as e:  # noqa: BLE001
                    if attempt < len(RETRY_DELAYS) and is_retryable(e):
                        log.warning("retrying after %s (attempt %d)", str(e).splitlines()[0], attempt + 1)
                        self._sleep(RETRY_DELAYS[attempt])
                        continue
                    err = classify(e)
                    if err.code == "AUTH_EXPIRED" and self.authenticated:
                        self._degrade()
                        if not needs_auth:
                            return fn(self.yt)  # one anonymous retry for read-only calls
                    raise err from None
                finally:
                    self._last_call = time.monotonic()
        raise AssertionError("unreachable")

    def _degrade(self) -> None:
        self.auth.last_error = "Credentials expired or were revoked. Re-run: python -m ytm_recs login. " \
                               "Using anonymous mode."
        log.error(self.auth.last_error)
        self.auth.active_mode, self.auth.account_name = "anonymous", None
        self.yt = self.auth._anonymous()


def call_private(yt: YTMusic, name: str) -> Any:
    """Guard for the private ytmusicapi helpers we rely on (radio continuation)."""
    fn = getattr(yt, name, None)
    if fn is None:
        raise ApiError("UPSTREAM_CHANGED", f"ytmusicapi no longer has YTMusic.{name}; radio continuation unavailable")
    return fn
