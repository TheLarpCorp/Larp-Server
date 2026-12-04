"""Authentication: OAuth device flow (own Google client), browser headers, or anonymous.

Verified against ytmusicapi 1.12.4 source:
- YTMusic(auth=<path to oauth.json>, oauth_credentials=OAuthCredentials(client_id, client_secret))
  (ytmusic.py __init__; raises YTMusicUserError without oauth_credentials).
- OAuthCredentials.get_code() -> {device_code, user_code, verification_url, expires_in, interval}
- OAuthCredentials.token_from_code(device_code) -> token JSON; while the user has not approved, Google answers
  with {"error": "authorization_pending" | "slow_down" | "access_denied" | "expired_token"} (standard device flow;
  ytmusicapi only raises on HTTP 401).
- oauth.json keys = Token.members(): scope, token_type, access_token, refresh_token, expires_at, expires_in
  (same as RefreshingToken.prompt_for_token writes). The token refreshes itself when read (<60 s left) and
  rewrites oauth.json.
- YTMusic(auth=<path to browser.json>) for browser headers (`ytmusicapi browser`).
"""
from __future__ import annotations

import json
import logging
import os
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path

from ytmusicapi import OAuthCredentials, YTMusic
from ytmusicapi.auth.oauth.exceptions import BadOAuthClient, UnauthorizedOAuthClient
from ytmusicapi.exceptions import YTMusicServerError

from .config import Config
from .errors import ApiError

log = logging.getLogger("ytm_recs.auth")


def restrict_file(path: Path) -> None:
    """Owner-only access. Windows: drop inherited ACEs, grant the current user, SYSTEM and Administrators."""
    if os.name == "nt":
        user = os.environ.get("USERNAME", "")
        args = ["icacls", str(path), "/inheritance:r", "/grant:r", "*S-1-5-18:F", "*S-1-5-32-544:F"]
        if user:
            args.append(f"{user}:F")
        subprocess.run(args, check=False, capture_output=True)
    else:
        os.chmod(path, 0o600)


def write_secret_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
    restrict_file(tmp)
    os.replace(tmp, path)


@dataclass
class PendingLogin:
    device_code: str
    user_code: str
    verification_url: str
    interval: int
    expires_at: float
    next_poll: float = 0.0


class AuthManager:
    def __init__(self, cfg: Config):
        self.cfg = cfg
        self.requested_mode = cfg.auth_mode
        self.active_mode = "anonymous"
        self.account_name: str | None = None
        self.last_error: str | None = None
        self._pending: PendingLogin | None = None
        self._lock = threading.Lock()

    # ---------------------------------------------------------------- client construction
    def _credentials(self) -> OAuthCredentials:
        if not (self.cfg.client_id and self.cfg.client_secret):
            raise ApiError("LOGIN_NOT_CONFIGURED",
                           "OAuth needs your own Google OAuth client: set [auth] client_id and client_secret "
                           "in config.toml (see README, 'Google Cloud OAuth client').")
        return OAuthCredentials(client_id=self.cfg.client_id, client_secret=self.cfg.client_secret)

    def _anonymous(self) -> YTMusic:
        return YTMusic(language=self.cfg.language, location=self.cfg.location)

    def build(self) -> YTMusic:
        """Build the client for the configured mode; fall back to anonymous with a clear log line."""
        mode = self.requested_mode
        try:
            if mode == "oauth":
                if not self.cfg.oauth_path.exists():
                    raise ApiError("AUTH_REQUIRED", f"No {self.cfg.oauth_path.name}; run: python -m ytm_recs login")
                yt = YTMusic(str(self.cfg.oauth_path), oauth_credentials=self._credentials(),
                             language=self.cfg.language, location=self.cfg.location)
                self._check(yt)
            elif mode == "browser":
                if not self.cfg.browser_path.exists():
                    raise ApiError("AUTH_REQUIRED",
                                   f"No {self.cfg.browser_path}; create it with: ytmusicapi browser --file "
                                   f"\"{self.cfg.browser_path}\"")
                yt = YTMusic(str(self.cfg.browser_path), language=self.cfg.language, location=self.cfg.location)
                self._check(yt)
            else:
                self.active_mode, self.account_name, self.last_error = "anonymous", None, None
                return self._anonymous()
        except Exception as e:  # noqa: BLE001 - any auth failure degrades to anonymous
            msg = e.message if isinstance(e, ApiError) else f"{type(e).__name__}: {e}"
            self.last_error = f"{mode} auth failed ({msg}). Re-run login. Using anonymous mode."
            log.error(self.last_error)
            self.active_mode, self.account_name = "anonymous", None
            return self._anonymous()
        self.active_mode, self.last_error = mode, None
        log.info("authenticated (%s) as %s", mode, self.account_name or "unknown account")
        return yt

    def _check(self, yt: YTMusic) -> None:
        """Forces a token refresh if needed and proves the credentials work."""
        info = yt.get_account_info()
        self.account_name = info.get("accountName")

    def ensure_token(self, yt: YTMusic) -> None:
        """OAuth only: trigger the refresh now so a failure is reported as AUTH_EXPIRED (not as a parse error).
        Uses the private attribute YTMusic._token (set in __init__ for OAUTH_CUSTOM_CLIENT in 1.12.4)."""
        if self.active_mode != "oauth":
            return
        token = getattr(yt, "_token", None)
        if token is None:
            return
        try:
            _ = token.access_token  # RefreshingToken refreshes on read when <60 s left
        except Exception as e:  # noqa: BLE001
            raise ApiError("AUTH_EXPIRED", f"OAuth token refresh failed ({type(e).__name__}). "
                                           "Re-run: python -m ytm_recs login") from None

    def token_expiry(self) -> float | None:
        if self.active_mode != "oauth" or not self.cfg.oauth_path.exists():
            return None
        try:
            return float(json.loads(self.cfg.oauth_path.read_text(encoding="utf-8")).get("expires_at") or 0) or None
        except (OSError, ValueError):
            return None

    # ---------------------------------------------------------------- device flow
    @staticmethod
    def _google(fn):
        try:
            return fn()
        except (BadOAuthClient, UnauthorizedOAuthClient) as e:
            raise ApiError("LOGIN_NOT_CONFIGURED", f"Google rejected the OAuth client: {e} Check client_id/"
                                                   "client_secret and that YouTube Data API v3 is enabled.") from None
        except YTMusicServerError as e:
            raise ApiError("UPSTREAM_ERROR", f"Google OAuth error: {str(e)[:200]}") from None

    def start_login(self) -> dict:
        creds = self._credentials()
        code = self._google(creds.get_code)
        if "device_code" not in code:
            raise ApiError("UPSTREAM_ERROR", f"Google did not return a device code: {code.get('error', 'unknown')}")
        with self._lock:
            self._pending = PendingLogin(
                device_code=code["device_code"], user_code=code["user_code"],
                verification_url=code["verification_url"], interval=int(code.get("interval") or 5),
                expires_at=time.time() + int(code.get("expires_in") or 1800))
        return {"verification_url": code["verification_url"], "user_code": code["user_code"],
                "expires_in": int(code.get("expires_in") or 1800), "interval": int(code.get("interval") or 5)}

    def poll_login(self) -> dict:
        """-> {status: pending|done|error|idle, message?}. Never polls Google faster than `interval`."""
        with self._lock:
            p = self._pending
            if p is None:
                return {"status": "idle", "message": "No login in progress; call /auth/login/start"}
            if time.time() > p.expires_at:
                self._pending = None
                return {"status": "error", "message": "Code expired; start the login again"}
            if time.time() < p.next_poll:
                return {"status": "pending"}
            p.next_poll = time.time() + p.interval
        creds = self._credentials()
        raw = self._google(lambda: creds.token_from_code(p.device_code))
        err = raw.get("error")
        if err in ("authorization_pending", None) and "access_token" not in raw:
            return {"status": "pending"}
        if err == "slow_down":
            p.interval += 5
            return {"status": "pending"}
        if err:
            with self._lock:
                self._pending = None
            return {"status": "error", "message": f"Google refused the login: {err}"}
        now = int(time.time())
        token = {
            "scope": raw["scope"],
            "token_type": raw["token_type"],
            "access_token": raw["access_token"],
            "refresh_token": raw["refresh_token"],
            "expires_at": now + int(raw["expires_in"]),
            "expires_in": int(raw.get("refresh_token_expires_in", raw["expires_in"])),
        }
        write_secret_json(self.cfg.oauth_path, token)
        with self._lock:
            self._pending = None
        self.requested_mode = "oauth"
        return {"status": "done"}

    def logout(self) -> None:
        for p in (self.cfg.oauth_path,):
            if p.exists():
                p.unlink()
        self.requested_mode = "anonymous" if self.cfg.auth_mode == "oauth" else self.cfg.auth_mode
