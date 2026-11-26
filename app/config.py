"""Tunable settings. Rates are integer basis points (1000 = 10%), never floats."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta


@dataclass(frozen=True)
class HoldbackConfig:
    """ADR-2: holdback = rate x sales in the last N days, capped at available.

    Both values are placeholders; the rate is the Risk vs Product knob.
    """

    rate_bps: int = 1000  # 10%
    window_days: int = 30


@dataclass(frozen=True)
class ReconConfig:
    """Reconciliation guardrail per rail: how long a payout may go unmatched
    before it becomes a break. RTR: within 1 hour (SCOPE §12). EFT's rule
    (end of the business day its file arrives) arrives with the EFT rail."""

    guardrails: dict[str, timedelta] = field(default_factory=lambda: {"rtr": timedelta(hours=1)})


@dataclass(frozen=True)
class InquiryConfig:
    """ADR-3: after a timeout, ask with a status inquiry (pacs.028) before
    doing anything else, and never resend.

    The first inquiry goes `first_after` the timeout, then one every `every`.
    `budget` is how many inconclusive inquiries we accept before handing the
    payout to a human (`in_review`). With a known finality window, inquiries
    before the window closes don't count: "not found" is expected then, and
    the window ends the wait. All three values are placeholders.
    """

    first_after: timedelta = timedelta(seconds=30)
    every: timedelta = timedelta(minutes=2)
    budget: int = 5
