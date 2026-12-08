"""The latest poll of each feed, in memory, for the live API.

Only the newest successful poll is kept: a vehicle that leaves a feed leaves the
answers. A failed poll changes nothing, so the old snapshot ages instead.
"""
from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from .gtfsrt import Position


@dataclass(frozen=True)
class FeedSnapshot:
    fetched_at: datetime
    positions: tuple[Position, ...]


class Fleet:
    """One city's vehicles. Written by its recorder thread, read by request threads."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._feeds: dict[str, FeedSnapshot] = {}

    def publish(self, feed: str, fetched_at: datetime, positions: Iterable[Position]) -> None:
        usable = tuple(
            p for p in positions
            if p.timestamp and not (p.latitude == 0.0 and p.longitude == 0.0)  # no GPS fix
        )
        with self._lock:
            self._feeds[feed] = FeedSnapshot(fetched_at, usable)

    def snapshots(self) -> dict[str, FeedSnapshot]:
        with self._lock:
            return dict(self._feeds)
