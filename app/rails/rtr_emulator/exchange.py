"""The mock RTR exchange: takes ISO 20022 XML in, gives ISO 20022 XML back.

The exchange is the "other side". The orchestrator never talks to it
directly; only the RTR adapter does, through `handle()` (messages) plus the
participant directory and confirmation of payee, which aren't ISO 20022
messages.

What it models:
  - a participant directory that grows over time (`joins_at`)
  - accounts at receiving institutions: open, closed, blocked, fraud-flagged
  - confirmation of payee: match, close match, no match, unavailable
  - settlement: every settled payment appends to `settlements`, which is the
    exchange's own record of money moved (reconciliation and the invariant
    tests compare against it)
  - dedup by end-to-end ID, switchable (`dedupe_e2e`)
  - faults from config: lost requests, lost answers, and late settlement
    (the payment is stuck inside the network, inquiries say "not found",
    then it settles, always inside the finality window)

Not yet: acknowledgement delays and duplicates, outages.
"""

from __future__ import annotations

import difflib
import random
import re
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.clock import Clock
from app.rails.rtr_emulator import iso20022 as iso
from app.rails.rtr_emulator.config import Account, EmulatorConfig, PayeeMatching

# ISO external status reason codes used for rejects.
NOT_REACHABLE = "AB08"  # offline creditor agent
INVALID_ACCOUNT = "AC01"
CLOSED_ACCOUNT = "AC04"
BLOCKED_ACCOUNT = "AC06"
NAME_MISMATCH = "BE01"
FRAUD = "FRAD"


@dataclass(frozen=True)
class Settlement:
    end_to_end_id: str
    amount_cents: int
    institution_id: str
    account_number: str
    settled_at: datetime


class Exchange:
    def __init__(self, config: EmulatorConfig, clock: Clock) -> None:
        self.config = config
        self._clock = clock
        self._rng = random.Random(config.seed)
        self._institutions = {i.id: i for i in config.institutions}
        self._accounts = {(a.institution_id, a.number): a for a in config.accounts}
        self._answers: dict[str, iso.StatusReportMsg] = {}  # last answer per end-to-end ID
        # Late settlement: payments stuck inside the network, (due time, message).
        self._stuck: list[tuple[datetime, iso.CreditTransferMsg]] = []
        self._sequence = 0
        self.settlements: list[Settlement] = []
        self.received: list[bytes] = []  # every message that arrived, for tests

    # --- Directory and confirmation of payee (not ISO 20022 messages) -------

    def is_reachable(self, institution_id: str) -> bool:
        institution = self._institutions.get(institution_id)
        if institution is None:
            return False
        return institution.joins_at is None or institution.joins_at <= self._clock.now()

    def confirm_payee(
        self, institution_id: str, account_number: str, holder_name: str
    ) -> tuple[str, str | None, str | None]:
        """Returns (match | close_match | no_match | unavailable, reason code,
        the name on file). The name is shared on a close match only: on a no
        match, handing it out would help someone fishing for account names."""
        if not self.is_reachable(institution_id):
            return "unavailable", NOT_REACHABLE, None
        account = self._accounts.get((institution_id, account_number))
        if account is None:
            return "no_match", INVALID_ACCOUNT, None
        result = self._names(account.holder_name, holder_name)
        return result, None, account.holder_name if result == "close_match" else None

    def settlement_report(self, until: datetime) -> list[Settlement]:
        """The exchange's record of money moved, up to `until`."""
        self._settle_stuck()
        return [s for s in self.settlements if s.settled_at <= until]

    def _settle_stuck(self) -> None:
        """Stuck payments whose time has come settle now, at their due time."""
        now = self._clock.now()
        due = [item for item in self._stuck if item[0] <= now]
        self._stuck = [item for item in self._stuck if item[0] > now]
        for settle_at, message in due:
            self._credit_transfer(message, at=settle_at)

    # --- Messages -----------------------------------------------------------

    def handle(self, xml: bytes) -> bytes | None:
        """One request, one answer. None means no answer came back (a timeout)."""
        self.received.append(xml)
        self._settle_stuck()
        try:
            message = iso.parse(xml)
        except iso.MessageError as error:
            return self._reject_message("UNKNOWN", error.reason_code, error.description)

        if isinstance(message, iso.CreditTransferMsg):
            faults = self.config.faults
            # A scripted fault on the account replaces the random roll, so
            # accounts without one see exactly the same random sequence.
            fault = self._account_fault(message)
            if fault == "lost_request" or (fault is None and self._roll(faults.lost_request_rate)):
                return None  # never arrived: nothing settles
            if fault == "late_settlement" or (
                fault is None and self._roll(faults.late_settlement_rate)
            ):
                due = self._clock.now() + timedelta(seconds=faults.late_settlement_delay_s)
                self._stuck.append((due, message))
                return None  # arrived, stuck inside the network: settles later
            answer = self._credit_transfer(message)
            lost = answer.status == iso.ACSC and (
                fault == "lost_response"
                or (fault is None and self._roll(faults.lost_response_rate))
            )
            if lost:
                return None  # settled, but the answer was lost
            return iso.build(answer)
        if isinstance(message, iso.StatusRequestMsg):
            reply = self._status_request(message)
            if self._roll(self.config.faults.lost_inquiry_response_rate):
                return None  # the answer to the inquiry was lost
            return reply
        return self._reject_message(
            message.msg_id if hasattr(message, "msg_id") else "UNKNOWN",
            "FF01",
            "the exchange accepts only pacs.008 and pacs.028",
        )

    def _credit_transfer(
        self, message: iso.CreditTransferMsg, at: datetime | None = None
    ) -> iso.StatusReportMsg:
        at = at or self._clock.now()
        e2e = message.end_to_end_id
        if self.config.dedupe_e2e and e2e in self._answers:
            return self._answers[e2e]  # same answer, nothing settles twice

        reason = self._reject_reason(message)
        if reason is None:
            self.settlements.append(
                Settlement(
                    end_to_end_id=e2e,
                    amount_cents=message.amount_cents,
                    institution_id=message.creditor_institution_id,
                    account_number=message.creditor_account,
                    settled_at=at,
                )
            )
        answer = iso.StatusReportMsg(
            msg_id=self._next_id("RPT"),
            created_at=at,
            original_msg_id=message.msg_id,
            original_end_to_end_id=e2e,
            status=iso.RJCT if reason else iso.ACSC,
            reason_code=reason,
        )
        self._answers[e2e] = answer
        return answer

    def _account_fault(self, message: iso.CreditTransferMsg) -> str | None:
        account = self._accounts.get((message.creditor_institution_id, message.creditor_account))
        return account.fault if account else None

    def _reject_reason(self, message: iso.CreditTransferMsg) -> str | None:
        if not self.is_reachable(message.creditor_institution_id):
            return NOT_REACHABLE
        account: Account | None = self._accounts.get(
            (message.creditor_institution_id, message.creditor_account)
        )
        if account is None:
            return INVALID_ACCOUNT
        if account.status == "closed":
            return CLOSED_ACCOUNT
        if account.status == "blocked":
            return BLOCKED_ACCOUNT
        if account.fraud:
            return FRAUD
        if self._names(account.holder_name, message.creditor_name) == "no_match":
            return NAME_MISMATCH
        return None

    def _status_request(self, message: iso.StatusRequestMsg) -> bytes:
        known = self._answers.get(message.original_end_to_end_id)
        if known is None:
            return self._reject_message(message.msg_id, iso.NOT_FOUND, "original not found")
        return iso.build(
            iso.StatusReportMsg(
                msg_id=self._next_id("RPT"),
                created_at=self._clock.now(),
                original_msg_id=known.original_msg_id,
                original_end_to_end_id=known.original_end_to_end_id,
                status=known.status,
                reason_code=known.reason_code,
            )
        )

    def _reject_message(self, ref: str, reason_code: str, description: str) -> bytes:
        return iso.build(
            iso.MessageRejectMsg(
                created_at=self._clock.now(),
                related_ref=ref,
                reason_code=reason_code,
                description=description,
            )
        )

    def _names(self, on_file: str, given: str) -> str:
        return _compare_names(on_file, given, self.config.payee_matching)

    def _roll(self, rate: float) -> bool:
        return rate > 0 and self._rng.random() < rate

    def _next_id(self, prefix: str) -> str:
        self._sequence += 1
        return f"EXCH-{prefix}-{self._sequence:08d}"


def _normalize(name: str, ignored: tuple[str, ...]) -> str:
    words = re.sub(r"[^a-z0-9 ]", " ", name.lower()).split()
    return " ".join(w for w in words if w not in ignored)


def _compare_names(on_file: str, given: str, rules: PayeeMatching) -> str:
    if on_file.strip().lower() == given.strip().lower():
        return "match"
    a = _normalize(on_file, rules.ignored_words)
    b = _normalize(given, rules.ignored_words)
    if a and (a == b or difflib.SequenceMatcher(None, a, b).ratio() >= rules.close_match_ratio):
        return "close_match"
    return "no_match"
