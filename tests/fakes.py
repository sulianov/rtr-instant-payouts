"""A scriptable stand-in for a rail, used until the RTR emulator exists."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from app.rails.base import (
    CreditTransfer,
    PayeeCheck,
    PayeeMatch,
    RejectClass,
    SettlementLine,
    SubmitOutcome,
    SubmitStatus,
)

ACCEPT = SubmitOutcome(SubmitStatus.ACCEPTED)
TIMEOUT = SubmitOutcome(SubmitStatus.TIMEOUT)


def reject(reject_class: RejectClass, code: str) -> SubmitOutcome:
    return SubmitOutcome(SubmitStatus.REJECTED, reject_class, code)


class WorkerCrash(Exception):
    """Simulates the worker dying after the message left, before the result was saved."""


class FakeRail:
    def __init__(
        self,
        name: str = "rtr",
        outcomes: list[SubmitOutcome | Exception] | None = None,
        payee: PayeeMatch = PayeeMatch.MATCH,
        unreachable: set[str] | None = None,
    ) -> None:
        self.name = name
        self.outcomes = deque(outcomes or [])
        self.payee = payee
        self.unreachable = unreachable or set()
        self.sent: list[CreditTransfer] = []
        self.report: list[SettlementLine] = []  # tests write the rail's settlement report

    @property
    def finality_window(self) -> timedelta | None:
        return None

    def is_reachable(self, institution_id: str) -> bool:
        return institution_id not in self.unreachable

    def confirm_payee(self, institution_id: str, account_number: str, holder_name: str):
        return PayeeCheck(self.payee)

    def settlement_report(self, until: datetime) -> list[SettlementLine]:
        return [line for line in self.report if line.settled_at <= until]

    def submit_credit_transfer(self, transfer: CreditTransfer) -> SubmitOutcome:
        self.sent.append(transfer)
        outcome = self.outcomes.popleft() if self.outcomes else ACCEPT
        if isinstance(outcome, Exception):
            raise outcome
        return outcome
