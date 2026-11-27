"""A scriptable stand-in for a rail: tests decide every answer."""

from __future__ import annotations

from collections import deque
from datetime import datetime, timedelta

from app.rails.base import (
    CreditTransfer,
    InquiryOutcome,
    InquiryStatus,
    PayeeCheck,
    PayeeMatch,
    RejectClass,
    SettlementLine,
    SubmitOutcome,
    SubmitStatus,
)

ACCEPT = SubmitOutcome(SubmitStatus.ACCEPTED)
TIMEOUT = SubmitOutcome(SubmitStatus.TIMEOUT)
FOUND_ACCEPTED = InquiryOutcome(InquiryStatus.ACCEPTED)
NOT_FOUND = InquiryOutcome(InquiryStatus.NOT_FOUND, reason_code="NOTF")
NO_ANSWER = InquiryOutcome(InquiryStatus.NO_ANSWER)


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
        finality_window: timedelta | None = None,
    ) -> None:
        self.name = name
        self.outcomes = deque(outcomes or [])
        self.payee = payee
        self.unreachable = unreachable or set()
        self.inquiry_answers: deque[InquiryOutcome] = deque()  # default: not found
        self.inquiries: list[str] = []  # end-to-end IDs asked about
        self.window = finality_window  # tests may change it
        self.sent: list[CreditTransfer] = []
        self.report: list[SettlementLine] = []  # tests write the rail's settlement report

    @property
    def finality_window(self) -> timedelta | None:
        return self.window

    def is_reachable(self, institution_id: str) -> bool:
        return institution_id not in self.unreachable

    def accepts_at(self, now: datetime) -> datetime:
        return now

    def settles_by(self, accepted_at: datetime) -> datetime:
        return accepted_at

    def confirm_payee(self, institution_id: str, account_number: str, holder_name: str):
        name = "Name On File Co" if self.payee is PayeeMatch.CLOSE_MATCH else None
        return PayeeCheck(self.payee, name_on_file=name)

    def settlement_report(self, until: datetime) -> list[SettlementLine]:
        return [line for line in self.report if line.settled_at <= until]

    def submit_credit_transfer(self, transfer: CreditTransfer) -> SubmitOutcome:
        self.sent.append(transfer)
        outcome = self.outcomes.popleft() if self.outcomes else ACCEPT
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    def status_inquiry(self, end_to_end_id: str) -> InquiryOutcome:
        self.inquiries.append(end_to_end_id)
        return self.inquiry_answers.popleft() if self.inquiry_answers else NOT_FOUND
