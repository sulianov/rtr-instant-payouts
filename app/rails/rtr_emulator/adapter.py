"""RTR adapter: the orchestrator's `RailAdapter`, backed by the mock exchange.

Builds ISO 20022 XML, hands it to the exchange, parses the answer and maps
raw reject codes onto the four reject classes (ADR-3). Swapping in a real
sandbox means replacing the exchange behind it, not the orchestrator.

The finality window comes from rail config passed in here, never read from
the exchange: for real RTR it stays None until the dedup and finality
dependency is closed.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from app.clock import Clock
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
from app.rails.rtr_emulator import iso20022 as iso
from app.rails.rtr_emulator.exchange import Exchange

# Raw ISO reason codes → reject class. The orchestrator only ever sees the class.
REJECT_CLASSES: dict[str, RejectClass] = {
    "AC01": RejectClass.ACCOUNT,  # incorrect account number
    "AC03": RejectClass.ACCOUNT,  # invalid creditor account number
    "AC04": RejectClass.ACCOUNT,  # closed account
    "AC06": RejectClass.ACCOUNT,  # blocked account
    "BE01": RejectClass.ACCOUNT,  # name doesn't match the account
    "FRAD": RejectClass.FRAUD,  # fraudulent origin (central fraud score)
    "AB05": RejectClass.RAIL_AVAILABILITY,  # timeout at the creditor agent
    "AB06": RejectClass.RAIL_AVAILABILITY,  # timeout at the instructed agent
    "AB08": RejectClass.RAIL_AVAILABILITY,  # creditor agent offline
    "AB09": RejectClass.RAIL_AVAILABILITY,  # error at the creditor agent
}


def classify(reason_code: str | None) -> RejectClass:
    """Unknown codes count as `message`: still a reject (no money moved), and
    it raises an engineering alert, so an unmapped code gets noticed."""
    return REJECT_CLASSES.get(reason_code or "", RejectClass.MESSAGE)


class RtrEmulatorAdapter:
    name = "rtr"

    def __init__(
        self, exchange: Exchange, clock: Clock, finality_window: timedelta | None = None
    ) -> None:
        self._exchange = exchange
        self._clock = clock
        self._finality_window = finality_window

    @property
    def finality_window(self) -> timedelta | None:
        return self._finality_window

    def is_reachable(self, institution_id: str) -> bool:
        return self._exchange.is_reachable(institution_id)

    def accepts_at(self, now: datetime) -> datetime:
        return now  # 24/7/365

    def settles_by(self, accepted_at: datetime) -> datetime:
        return accepted_at  # accepted means settled

    def confirm_payee(self, institution_id: str, account_number: str, holder_name: str):
        result, reason, name = self._exchange.confirm_payee(
            institution_id, account_number, holder_name
        )
        return PayeeCheck(PayeeMatch(result), reason, name)

    def settlement_report(self, until: datetime) -> list[SettlementLine]:
        return [
            SettlementLine(s.end_to_end_id, s.amount_cents, s.settled_at)
            for s in self._exchange.settlement_report(until)
        ]

    def submit_credit_transfer(self, transfer: CreditTransfer) -> SubmitOutcome:
        request = iso.CreditTransferMsg(
            msg_id=f"MSG-{uuid.uuid4().hex[:24]}",
            created_at=self._clock.now(),
            end_to_end_id=transfer.end_to_end_id,
            amount_cents=transfer.amount_cents,
            creditor_name=transfer.creditor_name,
            creditor_institution_id=transfer.creditor_institution_id,
            creditor_account=transfer.creditor_account_number,
        )
        reply = self._exchange.handle(iso.build(request))
        if reply is None:
            return SubmitOutcome(SubmitStatus.TIMEOUT)
        try:
            answer = iso.parse(reply)
        except iso.MessageError:
            # An answer we can't read tells us nothing about whether money
            # moved, so it is a timeout, never a reject.
            return SubmitOutcome(SubmitStatus.TIMEOUT)

        if isinstance(answer, iso.MessageRejectMsg):
            # admi.002: our message was never processed, so no money moved.
            return SubmitOutcome(SubmitStatus.REJECTED, RejectClass.MESSAGE, answer.reason_code)
        if (
            not isinstance(answer, iso.StatusReportMsg)
            or answer.original_end_to_end_id != transfer.end_to_end_id
        ):
            return SubmitOutcome(SubmitStatus.TIMEOUT)  # not an answer to our payment
        if answer.status == iso.ACSC:
            return SubmitOutcome(SubmitStatus.ACCEPTED)
        if answer.status == iso.RJCT:
            return SubmitOutcome(
                SubmitStatus.REJECTED, classify(answer.reason_code), answer.reason_code
            )
        return SubmitOutcome(SubmitStatus.TIMEOUT)  # PDNG: not final yet, ask later

    def status_inquiry(self, end_to_end_id: str) -> InquiryOutcome:
        request = iso.StatusRequestMsg(
            msg_id=f"INQ-{uuid.uuid4().hex[:24]}",
            created_at=self._clock.now(),
            original_end_to_end_id=end_to_end_id,
        )
        reply = self._exchange.handle(iso.build(request))
        if reply is None:
            return InquiryOutcome(InquiryStatus.NO_ANSWER)
        try:
            answer = iso.parse(reply)
        except iso.MessageError:
            return InquiryOutcome(InquiryStatus.NO_ANSWER)

        if isinstance(answer, iso.MessageRejectMsg):
            if answer.reason_code == iso.NOT_FOUND:
                # Emulator convention (to confirm against the real spec): "no
                # record of that payment". Never read as a reject: it may
                # still be in flight.
                return InquiryOutcome(InquiryStatus.NOT_FOUND, reason_code=iso.NOT_FOUND)
            # Our inquiry itself was refused: it tells us nothing about the payment.
            return InquiryOutcome(InquiryStatus.NO_ANSWER, reason_code=answer.reason_code)
        if (
            not isinstance(answer, iso.StatusReportMsg)
            or answer.original_end_to_end_id != end_to_end_id
        ):
            return InquiryOutcome(InquiryStatus.NO_ANSWER)
        if answer.status == iso.ACSC:
            return InquiryOutcome(InquiryStatus.ACCEPTED)
        if answer.status == iso.RJCT:
            return InquiryOutcome(
                InquiryStatus.REJECTED, classify(answer.reason_code), answer.reason_code
            )
        return InquiryOutcome(InquiryStatus.NO_ANSWER)  # PDNG: not final yet
