"""config.toml loading. Path: $YTM_RECS_CONFIG, else ./config.toml, else built-in defaults."""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

AUTH_MODES = ("oauth", "browser", "anonymous")
ENV_KEYS = ("GENIUS_CLIENT_ID", "GENIUS_CLIENT_SECRET", "GENIUS_ACCESS_TOKEN")


def parse_env(text: str) -> dict[str, str]:
    """KEY=VALUE lines of a .env file; # comments, blank lines, optional quotes and "export " are allowed."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.removeprefix("export ").split("=", 1)
        v = v.strip()
        if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
            v = v[1:-1]
        out[k.strip()] = v
    return out


def load_env(path: Path) -> dict[str, str]:
    """.env next to config.toml; real environment variables win."""
    env = parse_env(path.read_bytes().decode("utf-8-sig")) if path.exists() else {}
    env.update({k: os.environ[k] for k in ENV_KEYS if os.environ.get(k)})
    return env


@dataclass
class Config:
    auth_mode: str = "anonymous"
    client_id: str = ""
    client_secret: str = ""
    config_dir: Path = field(default_factory=lambda: Path("data"))
    host: str = "0.0.0.0"
    port: int = 4610
    add_to_history: bool = False
    language: str = "en"
    location: str = ""
    cache_ttl_s: int = 1800
    recent_hours: float = 3.0
    skip_seconds: float = 30.0
    track_skip_limit: int = 2
    artist_skip_limit: int = 3
    min_request_interval_s: float = 0.25
    music_dir: Path = field(default_factory=lambda: Path("D:/media/data/music"))
    download_temp_dir: Path = field(default_factory=lambda: Path("D:/media/data/ondemand/cache/ytm-dl"))
    ffmpeg_path: str = ""
    node_path: str = ""
    auto_download_radio: bool = True
    navidrome_url: str = "http://127.0.0.1:4533"
    navidrome_user: str = ""
    navidrome_password: str = ""
    genius_client_id: str = ""
    genius_client_secret: str = ""
    genius_access_token: str = ""
    source: str = "defaults"

    @property
    def oauth_path(self) -> Path:
        return self.config_dir / "oauth.json"

    @property
    def browser_path(self) -> Path:
        return self.config_dir / "browser.json"

    @property
    def db_path(self) -> Path:
        return self.config_dir / "plays.sqlite3"


def load_config(path: str | Path | None = None) -> Config:
    p = Path(path or os.environ.get("YTM_RECS_CONFIG") or "config.toml")
    cfg = Config()
    env = load_env(p.parent / ".env")
    cfg.genius_client_id = env.get("GENIUS_CLIENT_ID", "")
    cfg.genius_client_secret = env.get("GENIUS_CLIENT_SECRET", "")
    cfg.genius_access_token = env.get("GENIUS_ACCESS_TOKEN", "")
    if not p.exists():
        return cfg
    # utf-8-sig: Notepad and PowerShell 5.1 write a BOM, which tomllib rejects
    raw = tomllib.loads(p.read_bytes().decode("utf-8-sig"))
    auth = raw.get("auth", {})
    cfg.auth_mode = auth.get("mode", cfg.auth_mode)
    if cfg.auth_mode not in AUTH_MODES:
        raise ValueError(f"[auth] mode must be one of {AUTH_MODES}, got {cfg.auth_mode!r}")
    cfg.client_id = auth.get("client_id", "")
    cfg.client_secret = auth.get("client_secret", "")
    paths = raw.get("paths", {})
    cfg.config_dir = Path(paths.get("config_dir", cfg.config_dir))
    if not cfg.config_dir.is_absolute():
        cfg.config_dir = (p.parent / cfg.config_dir).resolve()
    server = raw.get("server", {})
    cfg.host = server.get("host", cfg.host)
    cfg.port = int(server.get("port", cfg.port))
    cfg.add_to_history = bool(raw.get("features", {}).get("add_to_history", cfg.add_to_history))
    ytm = raw.get("ytmusic", {})
    cfg.language = ytm.get("language", cfg.language)
    cfg.location = ytm.get("location", cfg.location)
    cfg.min_request_interval_s = float(ytm.get("min_request_interval_s", cfg.min_request_interval_s))
    cfg.cache_ttl_s = int(raw.get("cache", {}).get("ttl_s", cfg.cache_ttl_s))
    rules = raw.get("rules", {})
    cfg.recent_hours = float(rules.get("recent_hours", cfg.recent_hours))
    cfg.skip_seconds = float(rules.get("skip_seconds", cfg.skip_seconds))
    cfg.track_skip_limit = int(rules.get("track_skip_limit", cfg.track_skip_limit))
    cfg.artist_skip_limit = int(rules.get("artist_skip_limit", cfg.artist_skip_limit))
    dl = raw.get("download", {})
    cfg.music_dir = Path(dl.get("music_dir", cfg.music_dir))
    cfg.download_temp_dir = Path(dl.get("temp_dir", cfg.download_temp_dir))
    cfg.ffmpeg_path = dl.get("ffmpeg_path", cfg.ffmpeg_path)
    cfg.node_path = dl.get("node_path", cfg.node_path)
    cfg.auto_download_radio = bool(dl.get("auto_download_radio", cfg.auto_download_radio))
    nd = raw.get("navidrome", {})
    cfg.navidrome_url = nd.get("url", cfg.navidrome_url)
    cfg.navidrome_user = nd.get("user", cfg.navidrome_user)
    cfg.navidrome_password = nd.get("password", cfg.navidrome_password)
    cfg.source = str(p.resolve())
    return cfg
