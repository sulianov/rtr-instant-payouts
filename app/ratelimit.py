"""A small per-key rate limit for the hosted demo (requests per IP).

Sliding window on the injected clock, kept in memory. The hosted app runs on
one machine, so memory is enough; a restart forgets everything, like the data.
"""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from app.clock import Clock

MAX_KEYS = 10_000  # forget everyone rather than grow without bound


class RateLimiter:
    def __init__(self, clock: Clock, limit: int, window: timedelta) -> None:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        self._clock = clock
        self._limit = limit
        self._window = window
        self._hits: dict[str, deque[datetime]] = {}

    def allow(self, key: str) -> bool:
        """Count one request for `key`. False if it is over the limit."""
        now = self._clock.now()
        if len(self._hits) > MAX_KEYS:
            self._hits.clear()
        hits = self._hits.setdefault(key, deque())
        while hits and hits[0] <= now - self._window:
            hits.popleft()
        if len(hits) >= self._limit:
            return False
        hits.append(now)
        return True
