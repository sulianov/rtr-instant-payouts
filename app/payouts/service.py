"""Payout orchestrator: the request path and the worker.

Request (`request_payout`), for one Idempotency-Key:
  1. Replay check: same key + same payload → the stored response; same key +
     different payload → IdempotencyConflict (HTTP 409).
  2. Confirmation of payee, called BEFORE the database transaction opens: no
     network call ever runs while the write lock is held.
  3. One database transaction: platform checks → `declined`, or hold the
     funds + `funds_held` + an outbox item. The response is stored under the
     key in the same transaction, so a retry can never hold twice.

What a payee result does depends on the bank account's history (ADR-5):
  match                       → allowed
  close_match / unavailable   → allowed on an established account (an
                                earlier payout to it was paid); on a new one,
                                instant is declined with the reason
  no_match                    → declined; on a new account, an ops case too
"Established" will also need "never disputed" once disputes exist.

Worker (`run_once`), deterministic, driven by the clock:
  0. Attempts stuck in `submitted` past the submit timeout (e.g. the worker
     crashed mid-send) become `timed_out`: never resent blind (ADR-3).
  1. For each due outbox item: create the rail attempt and move the payout to
     `paying`, commit, THEN call the rail, then record the outcome.
  2. For each timed-out attempt whose inquiry is due: ask the rail
     (`status_inquiry`, a pacs.028) and act on the answer (ADR-3):
       accepted                      → `paid`
       rejected                      → release (no money moved)
       not found, past the window    → the attempt is dead: release
       anything else                 → still unsure: ask again later; once
                                       the budget is spent → `in_review`
     The payment itself is never resent.

Rails (SCOPE §12 item 9): instant picks RTR when the bank is reachable,
otherwise EFT. Standard goes straight to EFT. EFT takes payments only at the
business-day cutoff (`accepts_at`), so its outbox item waits until then. A
fallback to EFT is a new attempt; the ledger hold doesn't move:
  RTR reject, rail_availability   → EFT
  RTR reject, message             → EFT + engineering alert
  RTR attempt proven dead         → EFT
  reject, account                 → release (no fallback: EFT would fail too)
  reject, fraud                   → release, open a `fraud_reject` ops case;
                                    instant is blocked for the merchant until
                                    ops clears it (standard continues)
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta

from app.clock import Clock, to_iso
from app.config import HoldbackConfig, InquiryConfig
from app.db import transaction
from app.ledger import ledger
from app.payouts import states
from app.rails.base import (
    CreditTransfer,
    InquiryOutcome,
    InquiryStatus,
    PayeeCheck,
    PayeeMatch,
    RailAdapter,
    RejectClass,
    SubmitOutcome,
    SubmitStatus,
)

SUBMIT_TIMEOUT = timedelta(seconds=30)


class PayoutError(Exception):
    status_code = 400


class IdempotencyConflict(PayoutError):
    status_code = 409


class MerchantNotFound(PayoutError):
    status_code = 404


class OpsCaseError(PayoutError):
    status_code = 409


@dataclass(frozen=True)
class PayoutResponse:
    status_code: int
    body: dict


# --- Request path ------------------------------------------------------------


def request_payout(
    conn: sqlite3.Connection,
    clock: Clock,
    rails: dict[str, RailAdapter],
    *,
    merchant_id: str,
    amount_cents: int,
    speed: str,
    idempotency_key: str,
    holdback: HoldbackConfig,
) -> PayoutResponse:
    request_hash = _hash_request(amount_cents=amount_cents, speed=speed)

    replay = _replay(conn, merchant_id, idempotency_key, request_hash)
    if replay:
        return replay

    if not conn.execute("SELECT 1 FROM merchant WHERE id = ?", (merchant_id,)).fetchone():
        raise MerchantNotFound(f"no merchant {merchant_id}")
    account = _bank_account(conn, merchant_id)
    payee = None
    if account:
        # Confirmation of payee is an RTR service, used for every speed.
        payee = (
            rails["rtr"].confirm_payee(
                account["institution_id"], account["account_number"], account["holder_name"]
            )
            if "rtr" in rails
            else PayeeCheck(PayeeMatch.UNAVAILABLE)
        )

    with transaction(conn):
        # Re-check inside the lock: another request with this key may have
        # committed since the first look.
        replay = _replay(conn, merchant_id, idempotency_key, request_hash)
        if replay:
            return replay

        payout_id = f"po_{uuid.uuid4().hex}"
        now = to_iso(clock.now())
        conn.execute(
            "INSERT INTO payout (id, merchant_id, bank_account_id, amount_cents, speed, status,"
            " idempotency_key, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, 'requested', ?, ?, ?)",
            (
                payout_id,
                merchant_id,
                account["id"] if account else None,
                amount_cents,
                speed,
                idempotency_key,
                now,
                now,
            ),
        )
        states.record_initial(conn, clock, "payout", payout_id, "requested")

        failures = _run_checks(
            conn, clock, rails, payout_id, merchant_id, account, amount_cents, speed, payee,
            holdback,
        )  # fmt: skip
        if failures:
            states.transition(
                conn, clock, "payout", payout_id, "requested", "declined", reason=",".join(failures)
            )
        else:
            ledger.hold_for_payout(conn, clock, merchant_id, payout_id, amount_cents)
            states.transition(conn, clock, "payout", payout_id, "requested", "funds_held")
            if speed == "standard":
                _schedule_send(conn, clock, rails, payout_id, "eft")
            else:
                _schedule_send(conn, clock, rails, payout_id, None)

        response = PayoutResponse(201, get_payout(conn, payout_id))
        conn.execute(
            "INSERT INTO idempotency_record (merchant_id, idempotency_key, request_hash,"
            " status_code, response_json, created_at) VALUES (?, ?, ?, ?, ?, ?)",
            (
                merchant_id,
                idempotency_key,
                request_hash,
                response.status_code,
                json.dumps(response.body),
                now,
            ),
        )
        return response


def _run_checks(
    conn, clock, rails, payout_id, merchant_id, account, amount_cents, speed, payee, holdback
) -> list[str]:
    """Platform checks plus confirmation of payee. Every check writes a row,
    passes included. Returns the reason codes of failed checks."""
    failures: list[str] = []

    def record(layer: str, name: str, outcome: str, reason: str | None = None) -> None:
        _record_check(conn, clock, payout_id, None, layer, name, outcome, reason)
        if outcome == "fail":
            failures.append(reason or name)

    if payee is None:
        record("platform", "bank_account_on_file", "fail", "no_bank_account")
    else:
        record("platform", "bank_account_on_file", "pass")
        # Receiver layer: the receiving bank's verdict on the name.
        outcome = {
            PayeeMatch.MATCH: "pass",
            PayeeMatch.CLOSE_MATCH: "warn",
            PayeeMatch.UNAVAILABLE: "warn",
            PayeeMatch.NO_MATCH: "fail",
        }[payee.result]
        reason = None if outcome == "pass" else payee.reason_code or payee.result
        record("receiver", "confirmation_of_payee", outcome, reason)

        # Platform layer: what that verdict means for this account (ADR-5).
        if payee.result is not PayeeMatch.MATCH:
            established = _is_established(conn, account["id"])
            if outcome == "warn" and speed == "standard":
                pass  # warns never block standard: ADR-5's "take a standard payout"
            elif outcome == "warn":
                # No proof the name is right: allowed only where the real
                # merchant has been paid before.
                if established:
                    record("platform", "established_bank_account", "pass")
                else:
                    record(
                        "platform",
                        "established_bank_account",
                        "fail",
                        f"{payee.result}_new_account",
                    )
                    if payee.result is PayeeMatch.CLOSE_MATCH and payee.name_on_file:
                        conn.execute(
                            "UPDATE payout SET payee_name_on_file = ? WHERE id = ?",
                            (payee.name_on_file, payout_id),
                        )
            elif not established:
                # A name that doesn't match on a new account: the strongest
                # takeover signal. Declined above; a human looks at it too.
                record("platform", "established_bank_account", "fail", "no_match_new_account")
                _open_ops_case(
                    conn, clock, "payee_no_match_new_account", merchant_id, payout_id,
                    payee.reason_code,
                )  # fmt: skip

    if speed == "standard":
        if "eft" in rails:
            record("platform", "standard_rail_available", "pass")
        else:
            record("platform", "standard_rail_available", "fail", "no_standard_rail")
        # No holdback: it is an instant-only cushion (ADR-2).
        available = ledger.balances(conn, merchant_id)["available"]
        if amount_cents <= available:
            record("platform", "within_available", "pass")
        else:
            record("platform", "within_available", "fail", "exceeds_available_balance")
        return failures

    if _instant_blocked(conn, merchant_id):
        record("platform", "instant_not_blocked", "fail", "fraud_block")
    else:
        record("platform", "instant_not_blocked", "pass")

    eligible = ledger.eligible_for_instant_cents(conn, clock, merchant_id, holdback)
    if amount_cents <= eligible:
        record("platform", "within_instant_eligible", "pass")
    else:
        record("platform", "within_instant_eligible", "fail", "exceeds_eligible_balance")
    return failures


# --- Worker ------------------------------------------------------------------


def run_once(
    conn: sqlite3.Connection,
    clock: Clock,
    rails: dict[str, RailAdapter],
    inquiry: InquiryConfig | None = None,
) -> int:
    """Process everything due at clock.now(). Returns the number of items handled."""
    inquiry = inquiry or InquiryConfig()
    handled = _expire_stuck_submissions(conn, clock, inquiry)
    handled += _send_due(conn, clock, rails, inquiry)
    to_ask = conn.execute(
        "SELECT id FROM rail_attempt WHERE status IN ('timed_out', 'inquiry')"
        " AND next_inquiry_at <= ? ORDER BY next_inquiry_at, id",
        (to_iso(clock.now()),),
    ).fetchall()
    for row in to_ask:
        _inquire(conn, clock, rails, row["id"], inquiry)
        handled += 1
    # An inquiry can decide on a fallback that is due at once: send it now.
    handled += _send_due(conn, clock, rails, inquiry)
    return handled


def _send_due(conn, clock, rails, inquiry) -> int:
    """Send every outbox item due now. A send can queue another one that is
    due at once (a fallback to a rail that is open now), so keep going until
    nothing is due. Each item is marked done before it is sent, so this ends."""
    now = to_iso(clock.now())
    handled = 0
    for _ in range(10_000):
        item = conn.execute(
            "SELECT id, payout_id, rail FROM outbox WHERE done_at IS NULL AND due_at <= ?"
            " ORDER BY due_at, id LIMIT 1",
            (now,),
        ).fetchone()
        if item is None:
            break
        _send_payout(conn, clock, rails, item, inquiry)
        handled += 1
    return handled


def _schedule_send(conn, clock, rails, payout_id: str, rail: str | None) -> None:
    """Queue a send. A forced rail waits for its next window (EFT: the cutoff)."""
    now = clock.now()
    due = rails[rail].accepts_at(now) if rail else now
    conn.execute(
        "INSERT INTO outbox (kind, payout_id, rail, due_at) VALUES ('send_payout', ?, ?, ?)",
        (payout_id, rail, to_iso(due)),
    )


def _send_payout(conn, clock, rails, item, inquiry) -> None:
    payout_id = item["payout_id"]
    # Step 1: record the attempt and commit BEFORE calling the rail. If the
    # worker dies after this, the attempt is visible as `submitted` and gets
    # expired to `timed_out`; it is never silently resent.
    with transaction(conn):
        conn.execute(
            "UPDATE outbox SET done_at = ? WHERE id = ?", (to_iso(clock.now()), item["id"])
        )
        payout = conn.execute("SELECT * FROM payout WHERE id = ?", (payout_id,)).fetchone()
        if payout["status"] not in ("funds_held", "paying"):
            return  # decided meanwhile (e.g. ops): nothing to send
        account = conn.execute(
            "SELECT * FROM bank_account WHERE id = ?", (payout["bank_account_id"],)
        ).fetchone()

        rail = item["rail"] or _choose_rail(rails, account["institution_id"])
        if rail is None:
            _to_paying(conn, clock, payout)
            _release(conn, clock, payout, reason="no_rail_available")
            return
        if item["rail"] is None and rails[rail].accepts_at(clock.now()) > clock.now():
            # Chosen now, but the rail opens later (EFT: the cutoff). Wait for
            # it. An item already queued for its rail's window is sent once
            # due, even if the worker runs late: a late file simply goes in
            # the bank's next cycle, which is what happens for real.
            if rail == "eft":
                # Instant asked for, but the bank isn't on RTR: EFT, and say why.
                _set_fallback_reason(conn, payout_id, "bank_not_on_rtr")
            _schedule_send(conn, clock, rails, payout_id, rail)
            return
        if item["rail"] is None and rail == "eft":
            _set_fallback_reason(conn, payout_id, "bank_not_on_rtr")

        attempt_id = f"ra_{uuid.uuid4().hex}"
        end_to_end_id = uuid.uuid4().hex  # 32 chars; ISO 20022 allows up to 35
        now = to_iso(clock.now())
        conn.execute(
            "INSERT INTO rail_attempt (id, payout_id, rail, end_to_end_id, status,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, 'submitted', ?, ?)",
            (attempt_id, payout_id, rail, end_to_end_id, now, now),
        )
        states.record_initial(conn, clock, "rail_attempt", attempt_id, "submitted")
        _to_paying(conn, clock, payout)

    # Step 2: the network call, outside any database transaction.
    outcome = rails[rail].submit_credit_transfer(
        CreditTransfer(
            end_to_end_id=end_to_end_id,
            amount_cents=payout["amount_cents"],
            creditor_name=account["holder_name"],
            creditor_institution_id=account["institution_id"],
            creditor_account_number=account["account_number"],
        )
    )

    # Step 3: record what the rail said.
    with transaction(conn):
        _apply_outcome(conn, clock, rails, payout, attempt_id, rail, outcome, inquiry)


def _apply_outcome(
    conn, clock, rails, payout, attempt_id: str, rail: str, outcome: SubmitOutcome, inquiry
) -> None:
    payout_id = payout["id"]
    if outcome.status is SubmitStatus.ACCEPTED:
        _record_check(conn, clock, payout_id, attempt_id, "rail", "credit_transfer", "pass", None)
        _mark_paid(conn, clock, rails, payout, attempt_id, rail, "submitted")
    elif outcome.status is SubmitStatus.REJECTED:
        conn.execute(
            "UPDATE rail_attempt SET reject_class = ?, reason_code = ? WHERE id = ?",
            (outcome.reject_class, outcome.reason_code, attempt_id),
        )
        states.transition(
            conn,
            clock,
            "rail_attempt",
            attempt_id,
            "submitted",
            "rejected",
            reason=outcome.reason_code,
        )
        _record_check(
            conn, clock, payout_id, attempt_id, "rail", "credit_transfer", "fail",
            outcome.reason_code,
        )  # fmt: skip
        # A reject proves no money moved: falling back or releasing is safe.
        _after_reject(conn, clock, rails, payout, rail, outcome.reject_class)
    else:
        # Timeout: not a failure. The payout stays `paying`; never resend blind.
        _mark_timed_out(conn, clock, attempt_id, inquiry, reason=None)


def _mark_timed_out(conn, clock, attempt_id: str, inquiry: InquiryConfig, reason) -> None:
    states.transition(
        conn, clock, "rail_attempt", attempt_id, "submitted", "timed_out", reason=reason
    )
    now = clock.now()
    conn.execute(
        "UPDATE rail_attempt SET timed_out_at = ?, next_inquiry_at = ? WHERE id = ?",
        (to_iso(now), to_iso(now + inquiry.first_after), attempt_id),
    )


def _expire_stuck_submissions(conn, clock, inquiry: InquiryConfig) -> int:
    cutoff = to_iso(clock.now() - SUBMIT_TIMEOUT)
    stuck = conn.execute(
        "SELECT id FROM rail_attempt WHERE status = 'submitted' AND updated_at <= ?", (cutoff,)
    ).fetchall()
    for row in stuck:
        with transaction(conn):
            _mark_timed_out(conn, clock, row["id"], inquiry, reason="no_outcome_recorded")
    return len(stuck)


# --- Status inquiry (ADR-3) ----------------------------------------------------


def _inquire(conn, clock, rails, attempt_id: str, inquiry: InquiryConfig) -> None:
    # Step 1: mark the inquiry as started and book the next one, then commit.
    # An inquiry is read-only at the rail, so if the worker dies after this,
    # the next one simply runs on schedule.
    with transaction(conn):
        attempt = conn.execute("SELECT * FROM rail_attempt WHERE id = ?", (attempt_id,)).fetchone()
        now = clock.now()
        due = attempt["next_inquiry_at"] is not None and attempt["next_inquiry_at"] <= to_iso(now)
        if attempt["status"] not in ("timed_out", "inquiry") or not due:
            return  # someone else got here first
        if attempt["status"] == "timed_out":
            states.transition(conn, clock, "rail_attempt", attempt_id, "timed_out", "inquiry")
        conn.execute(
            "UPDATE rail_attempt SET next_inquiry_at = ? WHERE id = ?",
            (to_iso(_next_inquiry_at(attempt, rails, now, inquiry)), attempt_id),
        )

    # Step 2: the network call, outside any database transaction.
    outcome = rails[attempt["rail"]].status_inquiry(attempt["end_to_end_id"])

    # Step 3: act on the answer.
    with transaction(conn):
        _apply_inquiry(conn, clock, rails, attempt_id, outcome, inquiry)


def _window_closes_at(attempt, rails):
    """When the attempt can no longer settle, or None if the window is unknown."""
    window = rails[attempt["rail"]].finality_window
    if window is None:
        return None
    return datetime.fromisoformat(attempt["timed_out_at"]) + window


def _next_inquiry_at(attempt, rails, now, inquiry: InquiryConfig):
    """Next inquiry on the regular schedule, but never later than the moment
    the finality window closes: that is when a "not found" becomes proof."""
    closes_at = _window_closes_at(attempt, rails)
    regular = now + inquiry.every
    if closes_at is not None and now < closes_at:
        return min(regular, closes_at)
    return regular


def _apply_inquiry(conn, clock, rails, attempt_id: str, outcome: InquiryOutcome, inquiry) -> None:
    attempt = conn.execute("SELECT * FROM rail_attempt WHERE id = ?", (attempt_id,)).fetchone()
    if attempt["status"] != "inquiry":
        return  # already decided by another inquiry
    payout = conn.execute("SELECT * FROM payout WHERE id = ?", (attempt["payout_id"],)).fetchone()
    payout_id, rail = payout["id"], attempt["rail"]
    closes_at = _window_closes_at(attempt, rails)
    past_window = closes_at is not None and clock.now() >= closes_at

    if outcome.status is InquiryStatus.ACCEPTED:
        _record_check(conn, clock, payout_id, attempt_id, "rail", "status_inquiry", "pass", None)
        _mark_paid(conn, clock, rails, payout, attempt_id, rail, "inquiry")
        return

    if outcome.status is InquiryStatus.REJECTED:
        _record_check(
            conn, clock, payout_id, attempt_id, "rail", "status_inquiry", "fail",
            outcome.reason_code,
        )  # fmt: skip
        conn.execute(
            "UPDATE rail_attempt SET reject_class = ?, reason_code = ? WHERE id = ?",
            (outcome.reject_class, outcome.reason_code, attempt_id),
        )
        states.transition(
            conn, clock, "rail_attempt", attempt_id, "inquiry", "rejected",
            reason=outcome.reason_code,
        )  # fmt: skip
        _after_reject(conn, clock, rails, payout, rail, outcome.reject_class)
        return

    reason = outcome.reason_code or outcome.status.value
    _record_check(conn, clock, payout_id, attempt_id, "rail", "status_inquiry", "warn", reason)

    if outcome.status is InquiryStatus.NOT_FOUND and past_window:
        # Not found after the window closed: it never settled and never will.
        states.transition(
            conn, clock, "rail_attempt", attempt_id, "inquiry", "not_found",
            reason="not_found_past_finality_window",
        )  # fmt: skip
        # Proven dead, and nothing is wrong with the account: pay by EFT.
        _fall_back_to_eft(conn, clock, rails, payout, reason=f"{rail}_attempt_dead")
        return

    # Still unsure. Before a known window closes, "not found" is expected and
    # the window will end the wait, so it doesn't count against the budget.
    counts = closes_at is None or past_window
    spent = attempt["inquiries_counted"] + (1 if counts else 0)
    conn.execute("UPDATE rail_attempt SET inquiries_counted = ? WHERE id = ?", (spent, attempt_id))
    if spent >= inquiry.budget:
        # Nobody can prove where the money is: a human decides (ADR-3). No
        # automatic process moves it out of in_review, and no ledger entry.
        states.transition(
            conn, clock, "rail_attempt", attempt_id, "inquiry", "not_found",
            reason="inquiry_budget_spent",
        )  # fmt: skip
        states.transition(
            conn, clock, "payout", payout_id, "paying", "in_review", reason="outcome_unknown"
        )


def _mark_paid(conn, clock, rails, payout, attempt_id: str, rail: str, from_status: str) -> None:
    states.transition(conn, clock, "rail_attempt", attempt_id, from_status, "accepted")
    settles_by = rails[rail].settles_by(clock.now())
    conn.execute(
        "UPDATE rail_attempt SET settles_by = ? WHERE id = ?", (to_iso(settles_by), attempt_id)
    )
    ledger.mark_payout_paid(
        conn, clock, payout["merchant_id"], payout["id"], payout["amount_cents"], rail=rail
    )
    states.transition(conn, clock, "payout", payout["id"], "paying", "paid")


def _after_reject(conn, clock, rails, payout, rail: str, reject_class) -> None:
    """Act on the reject class only, never the raw code (ADR-3)."""
    if rail == "rtr" and reject_class in (RejectClass.RAIL_AVAILABILITY, RejectClass.MESSAGE):
        if reject_class is RejectClass.MESSAGE:
            # Our message was broken: never resent on RTR; engineering looks.
            _open_ops_case(
                conn, clock, "engineering_alert", payout["merchant_id"], payout["id"],
                "rtr message reject",
            )  # fmt: skip
        _fall_back_to_eft(conn, clock, rails, payout, reason=f"rtr_{reject_class}")
        return
    # account: EFT would fail too. fraud: EFT would route around the control.
    _release(conn, clock, payout, reason=f"rejected:{reject_class}")
    if reject_class is RejectClass.FRAUD:
        # The central fraud score refused it: a human looks, and instant stays
        # blocked for this merchant until they clear it.
        _open_ops_case(conn, clock, "fraud_reject", payout["merchant_id"], payout["id"], rail)


def _fall_back_to_eft(conn, clock, rails, payout, *, reason: str) -> None:
    """A new attempt on EFT at its next cutoff. The hold doesn't move."""
    if "eft" not in rails:
        _release(conn, clock, payout, reason=f"{reason}:no_fallback_rail")
        return
    _set_fallback_reason(conn, payout["id"], reason)
    _schedule_send(conn, clock, rails, payout["id"], "eft")


def _open_ops_case(conn, clock, kind: str, merchant_id: str, payout_id, detail) -> None:
    conn.execute(
        "INSERT INTO ops_case (kind, merchant_id, payout_id, detail, opened_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (kind, merchant_id, payout_id, detail, to_iso(clock.now())),
    )


def _set_fallback_reason(conn, payout_id: str, reason: str) -> None:
    conn.execute("UPDATE payout SET fallback_reason = ? WHERE id = ?", (reason, payout_id))


def _to_paying(conn, clock, payout) -> None:
    current = conn.execute("SELECT status FROM payout WHERE id = ?", (payout["id"],)).fetchone()
    if current["status"] == "funds_held":
        states.transition(conn, clock, "payout", payout["id"], "funds_held", "paying")


def _release(conn, clock, payout, *, reason: str) -> None:
    ledger.release_payout(conn, clock, payout["merchant_id"], payout["id"], payout["amount_cents"])
    states.transition(conn, clock, "payout", payout["id"], "paying", "released", reason=reason)


def _choose_rail(rails: dict[str, RailAdapter], institution_id: str) -> str | None:
    """Chosen fresh for every attempt (reachability can change)."""
    if "rtr" in rails and rails["rtr"].is_reachable(institution_id):
        return "rtr"
    if "eft" in rails:
        return "eft"
    return None


# --- Ops actions ---------------------------------------------------------------


def clear_ops_case(conn: sqlite3.Connection, clock: Clock, case_id: int, reason: str) -> dict:
    """An ops action: close a case, with a reason. Clearing a `fraud_reject`
    case lifts the instant block. Never moves money."""
    reason = (reason or "").strip()
    if not reason:
        raise PayoutError("a reason is required to clear an ops case")
    with transaction(conn):
        case = conn.execute("SELECT * FROM ops_case WHERE id = ?", (case_id,)).fetchone()
        if case is None:
            raise MerchantNotFound(f"no ops case {case_id}")
        if case["cleared_at"] is not None:
            raise OpsCaseError(f"ops case {case_id} is already cleared")
        conn.execute(
            "UPDATE ops_case SET cleared_at = ?, cleared_reason = ? WHERE id = ?",
            (to_iso(clock.now()), reason, case_id),
        )
    return dict(conn.execute("SELECT * FROM ops_case WHERE id = ?", (case_id,)).fetchone())


def open_ops_cases(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT id, kind, merchant_id, payout_id, detail, opened_at FROM ops_case"
        " WHERE cleared_at IS NULL ORDER BY opened_at, id"
    )
    return [dict(r) for r in rows]


# --- Reads -------------------------------------------------------------------


def get_payout(conn: sqlite3.Connection, payout_id: str) -> dict | None:
    row = conn.execute("SELECT * FROM payout WHERE id = ?", (payout_id,)).fetchone()
    if row is None:
        return None
    checks = conn.execute(
        "SELECT layer, check_name, outcome, reason_code FROM check_result"
        " WHERE payout_id = ? ORDER BY id",
        (payout_id,),
    ).fetchall()
    body = {
        "id": row["id"],
        "merchant_id": row["merchant_id"],
        "amount_cents": row["amount_cents"],
        "speed": row["speed"],
        "status": row["status"],
        "created_at": row["created_at"],
        "checks": [dict(c) for c in checks],
    }
    if row["payee_name_on_file"]:
        body["payee_name_on_file"] = row["payee_name_on_file"]
    if row["fallback_reason"]:
        body["fallback_reason"] = row["fallback_reason"]
    eft = conn.execute(
        "SELECT settles_by FROM rail_attempt WHERE payout_id = ? AND rail = 'eft'"
        " AND status = 'accepted'",
        (payout_id,),
    ).fetchone()
    if eft:
        # EFT: the merchant is told the last day it can land. settles_by is
        # the first moment after that day, so step back into it.
        last_moment = datetime.fromisoformat(eft["settles_by"]) - timedelta(microseconds=1)
        body["arrives_by"] = last_moment.date().isoformat()
    return body


# --- Helpers -----------------------------------------------------------------


def _replay(conn, merchant_id, key, request_hash) -> PayoutResponse | None:
    row = conn.execute(
        "SELECT request_hash, status_code, response_json FROM idempotency_record"
        " WHERE merchant_id = ? AND idempotency_key = ?",
        (merchant_id, key),
    ).fetchone()
    if row is None:
        return None
    if row["request_hash"] != request_hash:
        raise IdempotencyConflict("Idempotency-Key reused with a different request")
    return PayoutResponse(row["status_code"], json.loads(row["response_json"]))


def _hash_request(**fields) -> str:
    return hashlib.sha256(json.dumps(fields, sort_keys=True).encode()).hexdigest()


def _instant_blocked(conn, merchant_id: str) -> bool:
    """An open fraud case blocks instant payouts (standard continues)."""
    return (
        conn.execute(
            "SELECT 1 FROM ops_case WHERE merchant_id = ? AND kind = 'fraud_reject'"
            " AND cleared_at IS NULL LIMIT 1",
            (merchant_id,),
        ).fetchone()
        is not None
    )


def _is_established(conn, bank_account_id: str) -> bool:
    """ADR-5: an earlier payout to this bank account was paid. ("Never
    disputed" joins this once disputes exist.)"""
    return (
        conn.execute(
            "SELECT 1 FROM payout WHERE bank_account_id = ? AND status IN ('paid', 'reconciled')"
            " LIMIT 1",
            (bank_account_id,),
        ).fetchone()
        is not None
    )


def _bank_account(conn, merchant_id):
    return conn.execute(
        "SELECT * FROM bank_account WHERE merchant_id = ? ORDER BY added_at DESC LIMIT 1",
        (merchant_id,),
    ).fetchone()


def _record_check(conn, clock, payout_id, attempt_id, layer, name, outcome, reason) -> None:
    conn.execute(
        "INSERT INTO check_result (payout_id, rail_attempt_id, layer, check_name, outcome,"
        " reason_code, at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (payout_id, attempt_id, layer, name, outcome, reason, to_iso(clock.now())),
    )


def add_bank_account(conn, clock, *, merchant_id, institution_id, account_number, holder_name):
    account_id = f"ba_{uuid.uuid4().hex}"
    conn.execute(
        "INSERT INTO bank_account (id, merchant_id, institution_id, account_number, holder_name,"
        " added_at) VALUES (?, ?, ?, ?, ?, ?)",
        (account_id, merchant_id, institution_id, account_number, holder_name, to_iso(clock.now())),
    )
    return account_id


__all__ = [
    "IdempotencyConflict",
    "MerchantNotFound",
    "PayeeCheck",
    "PayoutError",
    "PayoutResponse",
    "add_bank_account",
    "clear_ops_case",
    "open_ops_cases",
    "get_payout",
    "request_payout",
    "run_once",
]
