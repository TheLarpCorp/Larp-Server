"""SQLite play/skip log. One file, safe across threads (one connection per call)."""
from __future__ import annotations

import json
import sqlite3
import time
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS plays (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    video_id TEXT NOT NULL,
    artists TEXT NOT NULL DEFAULT '[]',   -- JSON list of casefolded artist names
    played_at REAL NOT NULL,
    seconds_played REAL NOT NULL,
    duration_s REAL,
    skipped INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS plays_video ON plays(video_id);
CREATE INDEX IF NOT EXISTS plays_time ON plays(played_at);
"""


class PlayStore:
    def __init__(self, path: str | Path):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._conn() as c:
            c.executescript(SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        return sqlite3.connect(self.path, timeout=10)

    def log_play(self, video_id: str, artists: list[str], seconds_played: float, duration_s: float | None,
                 skipped: bool, at: float | None = None) -> None:
        with self._conn() as c:
            c.execute("INSERT INTO plays(video_id, artists, played_at, seconds_played, duration_s, skipped) "
                      "VALUES (?,?,?,?,?,?)",
                      (video_id, json.dumps(sorted(artists)), at or time.time(), seconds_played, duration_s,
                       int(skipped)))

    def recent_ids(self, within_s: float = 3 * 3600, now: float | None = None) -> set[str]:
        since = (now or time.time()) - within_s
        with self._conn() as c:
            return {r[0] for r in c.execute("SELECT DISTINCT video_id FROM plays WHERE played_at >= ?", (since,))}

    def skipped_ids(self, min_skips: int = 2) -> set[str]:
        with self._conn() as c:
            return {r[0] for r in c.execute(
                "SELECT video_id FROM plays WHERE skipped=1 GROUP BY video_id HAVING COUNT(*) >= ?", (min_skips,))}

    def skipped_artists(self, since: float, min_skips: int = 3) -> set[str]:
        counts: dict[str, int] = {}
        with self._conn() as c:
            for (artists,) in c.execute("SELECT artists FROM plays WHERE skipped=1 AND played_at >= ?", (since,)):
                for a in json.loads(artists):
                    counts[a] = counts.get(a, 0) + 1
        return {a for a, n in counts.items() if n >= min_skips}
