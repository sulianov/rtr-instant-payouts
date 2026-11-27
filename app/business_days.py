"""Business days, for EFT: no weekends, no holidays, one cutoff a day.

RTR runs 24/7/365 and never uses this. EFT batch files go out once per
business day at the cutoff, and settle a number of business days later.
Reconciliation uses the same calendar for EFT's guardrail.

The holiday list and the cutoff come from the scenario file. Times are UTC;
the default cutoff (21:00 UTC, about 4 pm Eastern) is a placeholder.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta


@dataclass(frozen=True)
class BusinessCalendar:
    holidays: frozenset[date] = field(default_factory=frozenset)
    cutoff: time = time(21, 0)  # UTC

    def is_business_day(self, day: date) -> bool:
        return day.weekday() < 5 and day not in self.holidays

    def next_cutoff(self, at: datetime) -> datetime:
        """The first cutoff at or after `at`, on a business day."""
        day = at.astimezone(UTC).date()
        while True:
            candidate = datetime.combine(day, self.cutoff, tzinfo=UTC)
            if self.is_business_day(day) and candidate >= at:
                return candidate
            day += timedelta(days=1)

    def add_business_days(self, day: date, n: int) -> date:
        """The business day `n` business days after `day` (n >= 0)."""
        while n > 0:
            day += timedelta(days=1)
            if self.is_business_day(day):
                n -= 1
        return day

    def end_of_day(self, day: date) -> datetime:
        """The first moment after `day` (UTC): "by end of day" means before this."""
        return datetime.combine(day + timedelta(days=1), time(0, 0), tzinfo=UTC)

    @classmethod
    def from_dict(cls, data: dict | None) -> BusinessCalendar:
        data = dict(data or {})
        unknown = set(data) - {"holidays", "cutoff_utc"}
        if unknown:
            raise ValueError(f"unknown calendar setting(s): {sorted(unknown)}")
        holidays = frozenset(
            d if isinstance(d, date) else date.fromisoformat(str(d))
            for d in data.get("holidays", [])
        )
        cutoff = time.fromisoformat(str(data.get("cutoff_utc", "21:00")))
        return cls(holidays=holidays, cutoff=cutoff)
