"""EFT adapter: the orchestrator's `RailAdapter`, backed by the mock bank.

EFT is the fallback and the standard-payout rail. It reaches every bank, has
no confirmation of payee, takes payments only at the business-day cutoff
(`accepts_at`), and counts an item as accepted when its file is accepted
(SCOPE §12 item 9). Money arrives 1–3 business days later (`settles_by`).
"""

from __future__ import annotations

from datetime import datetime, timedelta

from app.clock import Clock
from app.rails.base import (
    CreditTransfer,
    InquiryOutcome,
    InquiryStatus,
    PayeeCheck,
    PayeeMatch,
    SettlementLine,
    SubmitOutcome,
    SubmitStatus,
)
from app.rails.eft_batch.bank import EftBank


class EftBatchAdapter:
    name = "eft"

    def __init__(self, bank: EftBank, clock: Clock) -> None:
        self._bank = bank
        self._clock = clock

    @property
    def finality_window(self) -> timedelta | None:
        return None  # never needed: EFT submissions don't time out in the mock

    def is_reachable(self, institution_id: str) -> bool:
        return True  # every Canadian bank takes EFT

    def confirm_payee(self, institution_id: str, account_number: str, holder_name: str):
        return PayeeCheck(PayeeMatch.UNAVAILABLE)  # EFT has no payee check

    def accepts_at(self, now: datetime) -> datetime:
        return self._bank.config.calendar.next_cutoff(now)

    def settles_by(self, accepted_at: datetime) -> datetime:
        return self._bank.latest_settlement(accepted_at)

    def submit_credit_transfer(self, transfer: CreditTransfer) -> SubmitOutcome:
        self._bank.accept(
            transfer.end_to_end_id,
            transfer.amount_cents,
            transfer.creditor_institution_id,
            transfer.creditor_account_number,
        )
        return SubmitOutcome(SubmitStatus.ACCEPTED)  # the file was accepted

    def status_inquiry(self, end_to_end_id: str) -> InquiryOutcome:
        if self._bank.known(end_to_end_id):
            return InquiryOutcome(InquiryStatus.ACCEPTED)
        return InquiryOutcome(InquiryStatus.NOT_FOUND)

    def settlement_report(self, until: datetime) -> list[SettlementLine]:
        return [
            SettlementLine(item.end_to_end_id, item.amount_cents, item.settles_at)
            for item in self._bank.items
            if item.settles_at <= until
        ]
