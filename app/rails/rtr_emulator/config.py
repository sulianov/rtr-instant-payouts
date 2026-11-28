"""Emulator settings, loaded from a scenario file (`scenarios/*.yaml`).

Faults are configured here, never hard-coded in the exchange. Unknown keys
are an error, so a typo in a scenario file fails loudly instead of quietly
running the wrong test.
"""

from __future__ import annotations

from dataclasses import dataclass, field, fields
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

import yaml


@dataclass(frozen=True)
class Institution:
    id: str
    name: str
    joins_at: datetime | None = None  # None = live from the start


@dataclass(frozen=True)
class Account:
    institution_id: str
    number: str
    holder_name: str
    status: Literal["open", "closed", "blocked"] = "open"
    fraud: bool = False  # the central fraud score flags payments to it
    # A scripted fault on every pacs.008 to this account, so a scenario can
    # tell one story step by step (the rates in `Faults` are random). Same
    # meanings as the rates: lost_request, lost_response, late_settlement.
    fault: Literal["lost_request", "lost_response", "late_settlement"] | None = None


@dataclass(frozen=True)
class Faults:
    # Request lost on the way in: nothing settles, the sender sees no answer.
    lost_request_rate: float = 0.0
    # Settled, but the answer is lost on the way back: money moved, the
    # sender sees no answer. The case a blind resend turns into a double payout.
    lost_response_rate: float = 0.0
    # The answer to a status inquiry (pacs.028) is lost: the sender still
    # doesn't know, and must ask again later.
    lost_inquiry_response_rate: float = 0.0
    # The payment arrives but is stuck inside the network: the sender sees no
    # answer, inquiries say "not found", then it settles after
    # `late_settlement_delay_s`. Must be shorter than the finality window,
    # because the exchange never settles past its own window.
    late_settlement_rate: float = 0.0
    late_settlement_delay_s: int = 0


@dataclass(frozen=True)
class PayeeMatching:
    """How the receiving bank compares names for confirmation of payee.

    Exact (ignoring case) is a match. After dropping punctuation and the
    ignored words, an equal name or one at least `close_match_ratio` similar
    is a close match. Anything else is no match.
    """

    close_match_ratio: float = 0.85
    ignored_words: tuple[str, ...] = (
        "inc", "incorporated", "ltd", "limited", "co", "company", "corp", "llc",
    )  # fmt: skip


@dataclass(frozen=True)
class EmulatorConfig:
    # False: a second pacs.008 with the same end-to-end ID settles again, so a
    # wrong resend shows up as a real double payout.
    dedupe_e2e: bool = True
    # A payment not settled within this many seconds never settles. None = unknown.
    finality_window_s: int | None = None
    institutions: tuple[Institution, ...] = ()
    accounts: tuple[Account, ...] = ()
    faults: Faults = field(default_factory=Faults)
    payee_matching: PayeeMatching = field(default_factory=PayeeMatching)
    seed: int = 0  # faults are random but repeatable

    def __post_init__(self) -> None:
        for name in (
            "lost_request_rate",
            "lost_response_rate",
            "lost_inquiry_response_rate",
            "late_settlement_rate",
        ):
            rate = getattr(self.faults, name)
            if not 0.0 <= rate <= 1.0:
                raise ValueError(f"faults.{name} must be between 0 and 1, got {rate}")
        if not 0.0 < self.payee_matching.close_match_ratio <= 1.0:
            raise ValueError("payee_matching.close_match_ratio must be in (0, 1]")
        if self.finality_window_s is not None and self.finality_window_s <= 0:
            raise ValueError("finality_window_s must be positive or null")
        for account in self.accounts:
            if account.fault not in (None, "lost_request", "lost_response", "late_settlement"):
                raise ValueError(f"accounts: unknown fault {account.fault!r}")
        delay = self.faults.late_settlement_delay_s
        if delay < 0:
            raise ValueError("faults.late_settlement_delay_s can't be negative")
        late_used = self.faults.late_settlement_rate > 0 or any(
            a.fault == "late_settlement" for a in self.accounts
        )
        if late_used and self.finality_window_s is not None and delay >= self.finality_window_s:
            raise ValueError(
                "faults.late_settlement_delay_s must be shorter than finality_window_s:"
                " nothing settles past the finality window"
            )

    @property
    def finality_window(self) -> timedelta | None:
        if self.finality_window_s is None:
            return None
        return timedelta(seconds=self.finality_window_s)

    @classmethod
    def from_dict(cls, data: dict) -> EmulatorConfig:
        data = dict(data or {})
        _no_unknown_keys(cls, data, "emulator")
        return cls(
            dedupe_e2e=bool(data.get("dedupe_e2e", True)),
            finality_window_s=data.get("finality_window_s"),
            institutions=tuple(
                _build(Institution, item, "institutions") for item in data.get("institutions", [])
            ),
            accounts=tuple(_build(Account, item, "accounts") for item in data.get("accounts", [])),
            faults=_build(Faults, data.get("faults") or {}, "faults"),
            payee_matching=_build(
                PayeeMatching, data.get("payee_matching") or {}, "payee_matching"
            ),
            seed=int(data.get("seed", 0)),
        )

    @classmethod
    def from_yaml(cls, path: str | Path) -> EmulatorConfig:
        document = yaml.safe_load(Path(path).read_text()) or {}
        return cls.from_dict(document.get("emulator", {}))


def _no_unknown_keys(kind, data: dict, where: str) -> None:
    unknown = set(data) - {f.name for f in fields(kind)}
    if unknown:
        raise ValueError(f"unknown {where} setting(s): {sorted(unknown)}")


def _build(kind, data: dict, where: str):
    _no_unknown_keys(kind, data, where)
    values = dict(data)
    for key in ("id", "institution_id", "number"):
        if key in values:
            values[key] = str(values[key])  # YAML would read 0901 or 1234567 as ints
    if "ignored_words" in values:
        values["ignored_words"] = tuple(str(w).lower() for w in values["ignored_words"])
    if isinstance(values.get("joins_at"), str):
        values["joins_at"] = datetime.fromisoformat(values["joins_at"])
    if values.get("joins_at") is not None and values["joins_at"].tzinfo is None:
        raise ValueError(f"{where}: joins_at needs a timezone (use Z for UTC)")
    return kind(**values)
