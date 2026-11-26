"""Tunable settings. Rates are integer basis points (1000 = 10%), never floats."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class HoldbackConfig:
    """ADR-2: holdback = rate x sales in the last N days, capped at available.

    Both values are placeholders; the rate is the Risk vs Product knob.
    """

    rate_bps: int = 1000  # 10%
    window_days: int = 30
