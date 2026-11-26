"""The one place in the app that knows what time it is.

Every component receives a Clock and calls `clock.now()`. Nothing else in
`app/` may read wall-clock time; `tests/test_no_wall_clock.py` enforces it.

- SystemClock: real time, for the hosted demo and `make demo`.
- SimClock: time moves only when told to, for tests and scenarios. This is
  what lets a test check "60 days negative" or "past the finality window"
  in milliseconds, and lets Hypothesis replay a failing run exactly.

Times are always timezone-aware UTC. Business days are a separate calendar
(added with the EFT rail), not part of the clock.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Protocol


class Clock(Protocol):
    def now(self) -> datetime:
        """Current time, timezone-aware, in UTC."""
        ...


class SystemClock:
    def now(self) -> datetime:
        return datetime.now(UTC)


class SimClock:
    """A clock that only moves forward, and only when advanced."""

    def __init__(self, start: datetime) -> None:
        self._now = _require_utc(start)

    def now(self) -> datetime:
        return self._now

    def advance(self, delta: timedelta | None = None, **kwargs: float) -> datetime:
        """Move time forward, e.g. `advance(seconds=30)` or `advance(days=60)`.

        Time never goes backward: a negative step raises ValueError.
        """
        step = (delta or timedelta()) + timedelta(**kwargs)
        if step < timedelta(0):
            raise ValueError(f"SimClock cannot go backward (step {step})")
        self._now += step
        return self._now


def to_iso(moment: datetime) -> str:
    """ISO 8601 in UTC, fixed width, e.g. 2026-11-25T14:03:00.000Z.

    Always millisecond precision, so stored times sort correctly as strings
    (a variable-width format would put "14:00:00.5Z" before "14:00:00Z").
    """
    return _require_utc(moment).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _require_utc(moment: datetime) -> datetime:
    if moment.tzinfo is None or moment.utcoffset() != timedelta(0):
        raise ValueError(f"Expected a timezone-aware UTC datetime, got {moment!r}")
    return moment.astimezone(UTC)
