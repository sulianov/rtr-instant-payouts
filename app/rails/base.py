"""The interface the orchestrator uses to talk to a rail.

The orchestrator imports only this module, never a rail's internals, so the
RTR emulator can later be swapped for a real sandbox. Each adapter maps its
rail's own reject codes onto the four RejectClass values (ADR-3), so the
orchestrator decides by class, never by raw codes.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol


class RejectClass(StrEnum):
    ACCOUNT = "account"  # closed, invalid, name mismatch: no fallback
    FRAUD = "fraud"  # central fraud score: no fallback, ever
    RAIL_AVAILABILITY = "rail_availability"  # unreachable, outage: fall back to EFT
    MESSAGE = "message"  # malformed, never processed: EFT + engineering alert


class SubmitStatus(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    TIMEOUT = "timeout"  # no answer: NOT a failure (ADR-3)


class PayeeMatch(StrEnum):
    MATCH = "match"
    CLOSE_MATCH = "close_match"
    NO_MATCH = "no_match"
    UNAVAILABLE = "unavailable"


class InquiryStatus(StrEnum):
    """What a status inquiry (pacs.028) learned about an earlier payment."""

    ACCEPTED = "accepted"  # it settled
    REJECTED = "rejected"  # it was refused: no money moved
    NOT_FOUND = "not_found"  # the rail has no record of it (yet)
    NO_ANSWER = "no_answer"  # nothing useful came back: we still don't know


@dataclass(frozen=True)
class CreditTransfer:
    end_to_end_id: str
    amount_cents: int
    creditor_name: str
    creditor_institution_id: str
    creditor_account_number: str


@dataclass(frozen=True)
class SubmitOutcome:
    status: SubmitStatus
    reject_class: RejectClass | None = None
    reason_code: str | None = None


@dataclass(frozen=True)
class InquiryOutcome:
    status: InquiryStatus
    reject_class: RejectClass | None = None
    reason_code: str | None = None


@dataclass(frozen=True)
class PayeeCheck:
    result: PayeeMatch
    reason_code: str | None = None
    # On a close match only, the name the receiving bank has on file, so the
    # merchant can see what to fix (ADR-5). Never returned on a no match.
    name_on_file: str | None = None


@dataclass(frozen=True)
class SettlementLine:
    """One payment the rail says it settled: the rail's side of reconciliation."""

    end_to_end_id: str
    amount_cents: int
    settled_at: datetime


class RailAdapter(Protocol):
    name: str  # "rtr" or "eft"

    @property
    def finality_window(self) -> timedelta | None:
        """After this long, an unsettled payment can never settle. None = unknown."""
        ...

    def is_reachable(self, institution_id: str) -> bool: ...

    def accepts_at(self, now: datetime) -> datetime:
        """When the rail next takes a payment: `now` for RTR (24/7), the next
        business-day cutoff for EFT."""
        ...

    def settles_by(self, accepted_at: datetime) -> datetime:
        """The latest an accepted payment settles, as the rail promises it.
        Reconciliation's guardrail starts from here."""
        ...

    def confirm_payee(
        self, institution_id: str, account_number: str, holder_name: str
    ) -> PayeeCheck: ...

    def submit_credit_transfer(self, transfer: CreditTransfer) -> SubmitOutcome: ...

    def status_inquiry(self, end_to_end_id: str) -> InquiryOutcome:
        """Ask what happened to an earlier payment. Read-only: safe to repeat,
        never moves money."""
        ...

    def settlement_report(self, until: datetime) -> list[SettlementLine]:
        """Every payment the rail settled up to `until`, duplicates included."""
        ...
