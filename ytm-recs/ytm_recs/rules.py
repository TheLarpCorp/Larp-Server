"""Pure session rules applied on top of YT Music's own order. No I/O here."""
from __future__ import annotations

from typing import Iterable

SKIP_SECONDS = 30


def artist_keys(track: dict) -> set[str]:
    return {a.strip().casefold() for a in track.get("artists") or [] if a and a.strip()}


def is_skip(seconds_played: float, duration_s: float | None, threshold: float = SKIP_SECONDS) -> bool:
    """A play counts as a skip when under `threshold` seconds, unless the track itself was that short
    and was played (nearly) to the end."""
    if seconds_played >= threshold:
        return False
    if duration_s and seconds_played >= duration_s - 2:
        return False
    return True


def filter_candidates(
    candidates: Iterable[dict],
    *,
    recent_ids: set[str] = frozenset(),
    queue_ids: set[str] = frozenset(),
    blocked_ids: set[str] = frozenset(),
    blocked_artists: set[str] = frozenset(),
) -> list[dict]:
    """Drop tracks played recently, already queued, skipped too often, or by a blocked artist.
    Order is preserved."""
    out = []
    for t in candidates:
        vid = t["video_id"]
        if vid in recent_ids or vid in queue_ids or vid in blocked_ids:
            continue
        if blocked_artists and artist_keys(t) & blocked_artists:
            continue
        out.append(t)
    return out


def avoid_same_artist(tracks: list[dict], previous_artists: set[str] = frozenset()) -> list[dict]:
    """Reorder as little as possible so no artist plays twice in a row.

    Walks YT Music's order; a track that would repeat the previous artist is held back and placed at the
    first later slot where it no longer clashes. Held tracks keep their relative order. When a clash cannot
    be avoided (e.g. only one artist left) the remaining tracks are appended in order.
    """
    out: list[dict] = []
    held: list[dict] = []
    prev = set(previous_artists)
    queue = list(tracks)
    while queue or held:
        placed = False
        for i, t in enumerate(held):  # held tracks first: they were earlier in YT Music's order
            if not (artist_keys(t) & prev):
                out.append(held.pop(i))
                prev = artist_keys(t)
                placed = True
                break
        if placed:
            continue
        if not queue:
            out.extend(held)  # unavoidable repeats
            break
        t = queue.pop(0)
        if artist_keys(t) & prev:
            held.append(t)
        else:
            out.append(t)
            prev = artist_keys(t)
    return out


def apply_session_rules(
    candidates: list[dict],
    *,
    recent_ids: set[str],
    queue_ids: set[str],
    blocked_ids: set[str],
    blocked_artists: set[str],
    previous_artists: set[str],
    n: int | None = None,
) -> list[dict]:
    kept = filter_candidates(candidates, recent_ids=recent_ids, queue_ids=queue_ids,
                             blocked_ids=blocked_ids, blocked_artists=blocked_artists)
    ordered = avoid_same_artist(kept, previous_artists)
    return ordered[:n] if n else ordered
