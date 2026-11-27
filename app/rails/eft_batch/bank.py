"""The mock EFT side: the platform's bank, which takes a batch file once per
business day at the cutoff and settles each item 1–3 business days later.

What it models:
  - business days and the daily cutoff (from the scenario's calendar)
  - settlement 1–3 business days after the file day, random per item but
    repeatable for a seed
  - every settled item appends to `settlements`, the bank's own record of
    money moved (reconciliation and the invariant tests compare against it)
  - no deduplication: the same end-to-end ID submitted twice settles twice,
    so a wrong resend shows up as a real double payout

Not yet: returns (an item rejected after the file was accepted, for example
a closed account). SCOPE §12 has them as an open question.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from datetime import UTC, datetime, time

from app.business_days import BusinessCalendar
from app.clock import Clock

SETTLES_AT = time(12, 0)  # UTC, on the settlement day


@dataclass(frozen=True)
class EftConfig:
    calendar: BusinessCalendar = field(default_factory=BusinessCalendar)
    settle_min_business_days: int = 1
    settle_max_business_days: int = 3
    seed: int = 0

    def __post_init__(self) -> None:
        if not 1 <= self.settle_min_business_days <= self.settle_max_business_days:
            raise ValueError("EFT settlement days need 1 <= min <= max")

    @classmethod
    def from_dict(cls, data: dict | None) -> EftConfig:
        data = dict(data or {})
        known = {"calendar", "settle_min_business_days", "settle_max_business_days", "seed"}
        unknown = set(data) - known
        if unknown:
            raise ValueError(f"unknown eft setting(s): {sorted(unknown)}")
        return cls(
            calendar=BusinessCalendar.from_dict(data.get("calendar")),
            settle_min_business_days=int(data.get("settle_min_business_days", 1)),
            settle_max_business_days=int(data.get("settle_max_business_days", 3)),
            seed=int(data.get("seed", 0)),
        )


@dataclass(frozen=True)
class EftItem:
    end_to_end_id: str
    amount_cents: int
    institution_id: str
    account_number: str
    accepted_at: datetime
    settles_at: datetime


class EftBank:
    def __init__(self, config: EftConfig, clock: Clock) -> None:
        self.config = config
        self._clock = clock
        self._rng = random.Random(config.seed)
        self.items: list[EftItem] = []  # every item accepted in a file, duplicates included

    @property
    def settlements(self) -> list[EftItem]:
        """Items whose settlement day has come: the bank's record of money moved."""
        now = self._clock.now()
        return [item for item in self.items if item.settles_at <= now]

    def accept(
        self, end_to_end_id: str, amount_cents: int, institution_id: str, account_number: str
    ) -> EftItem:
        """Takes one item into the file that goes out at the next cutoff."""
        calendar = self.config.calendar
        file_day = calendar.next_cutoff(self._clock.now()).date()
        days = self._rng.randint(
            self.config.settle_min_business_days, self.config.settle_max_business_days
        )
        settle_day = calendar.add_business_days(file_day, days)
        item = EftItem(
            end_to_end_id=end_to_end_id,
            amount_cents=amount_cents,
            institution_id=institution_id,
            account_number=account_number,
            accepted_at=self._clock.now(),
            settles_at=datetime.combine(settle_day, SETTLES_AT, tzinfo=UTC),
        )
        self.items.append(item)
        return item

    def latest_settlement(self, accepted_at: datetime) -> datetime:
        """End of the last business day an item accepted at this time can settle."""
        calendar = self.config.calendar
        file_day = calendar.next_cutoff(accepted_at).date()
        last_day = calendar.add_business_days(file_day, self.config.settle_max_business_days)
        return calendar.end_of_day(last_day)

    def known(self, end_to_end_id: str) -> bool:
        return any(item.end_to_end_id == end_to_end_id for item in self.items)
