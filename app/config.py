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
    """Reconciliation guardrail per rail: how long after the rail's own promise
    (`settles_by` on the attempt) a payout may stay unmatched before it
    becomes a break (SCOPE §12).

    RTR promises settlement at once, so its guardrail is 1 hour after
    acceptance. EFT promises the end of its last settlement business day,
    which is already "end of the business day its file arrives", so no slack.
    An attempt stuck without a final status gets the same slack after its
    last status change.
    """

    guardrails: dict[str, timedelta] = field(
        default_factory=lambda: {"rtr": timedelta(hours=1), "eft": timedelta(0)}
    )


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
