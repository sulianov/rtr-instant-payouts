"""Payout orchestrator: the request path and the worker.

Request (`request_payout`), for one Idempotency-Key:
  1. Replay check: same key + same payload → the stored response; same key +
     different payload → IdempotencyConflict (HTTP 409).
  2. Confirmation of payee, called BEFORE the database transaction opens: no
     network call ever runs while the write lock is held.
  3. One database transaction: platform checks → `declined`, or hold the
     funds + `funds_held` + an outbox item. The response is stored under the
     key in the same transaction, so a retry can never hold twice.

Worker (`run_once`), deterministic, driven by the clock:
  0. Attempts stuck in `submitted` past the submit timeout (e.g. the worker
     crashed mid-send) become `timed_out`: never resent blind (ADR-3).
  1. For each due outbox item: create the rail attempt and move the payout to
     `paying`, commit, THEN call the rail, then record the outcome.

Thin path: a timeout stops at `timed_out` (status inquiry comes next), and
every reject releases the funds (EFT fallback and the fraud block come next).
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid
from dataclasses import dataclass
from datetime import timedelta

from app.clock import Clock, to_iso
from app.config import HoldbackConfig
from app.db import transaction
from app.ledger import ledger
from app.payouts import states
from app.rails.base import (
    CreditTransfer,
    PayeeCheck,
    PayeeMatch,
    RailAdapter,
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
    payee = (
        rails["rtr"].confirm_payee(
            account["institution_id"], account["account_number"], account["holder_name"]
        )
        if account
        else None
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

        failures = _run_checks(conn, clock, payout_id, merchant_id, amount_cents, payee, holdback)
        if failures:
            states.transition(
                conn, clock, "payout", payout_id, "requested", "declined", reason=",".join(failures)
            )
        else:
            ledger.hold_for_payout(conn, clock, merchant_id, payout_id, amount_cents)
            states.transition(conn, clock, "payout", payout_id, "requested", "funds_held")
            conn.execute(
                "INSERT INTO outbox (kind, payout_id, due_at) VALUES ('send_payout', ?, ?)",
                (payout_id, now),
            )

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


def _run_checks(conn, clock, payout_id, merchant_id, amount_cents, payee, holdback) -> list[str]:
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
        # Receiver layer: the receiving bank gives the verdict. Thin path:
        # warns go through; what a warn does is ADR-5's decision.
        outcome = {
            PayeeMatch.MATCH: "pass",
            PayeeMatch.CLOSE_MATCH: "warn",
            PayeeMatch.UNAVAILABLE: "warn",
            PayeeMatch.NO_MATCH: "fail",
        }[payee.result]
        record("receiver", "confirmation_of_payee", outcome, payee.reason_code or payee.result)

    eligible = ledger.eligible_for_instant_cents(conn, clock, merchant_id, holdback)
    if amount_cents <= eligible:
        record("platform", "within_instant_eligible", "pass")
    else:
        record("platform", "within_instant_eligible", "fail", "exceeds_eligible_balance")
    return failures


# --- Worker ------------------------------------------------------------------


def run_once(conn: sqlite3.Connection, clock: Clock, rails: dict[str, RailAdapter]) -> int:
    """Process everything due at clock.now(). Returns the number of items handled."""
    handled = _expire_stuck_submissions(conn, clock)
    due = conn.execute(
        "SELECT id, payout_id FROM outbox WHERE done_at IS NULL AND due_at <= ? ORDER BY id",
        (to_iso(clock.now()),),
    ).fetchall()
    for item in due:
        _send_payout(conn, clock, rails, item["id"], item["payout_id"])
        handled += 1
    return handled


def _send_payout(conn, clock, rails, outbox_id: int, payout_id: str) -> None:
    # Step 1: record the attempt and commit BEFORE calling the rail. If the
    # worker dies after this, the attempt is visible as `submitted` and gets
    # expired to `timed_out`; it is never silently resent.
    with transaction(conn):
        payout = conn.execute("SELECT * FROM payout WHERE id = ?", (payout_id,)).fetchone()
        account = conn.execute(
            "SELECT * FROM bank_account WHERE id = ?", (payout["bank_account_id"],)
        ).fetchone()
        conn.execute("UPDATE outbox SET done_at = ? WHERE id = ?", (to_iso(clock.now()), outbox_id))

        rail = _choose_rail(rails, account["institution_id"])
        if rail is None:
            states.transition(conn, clock, "payout", payout_id, "funds_held", "paying")
            _release(conn, clock, payout, reason="no_rail_available")
            return

        attempt_id = f"ra_{uuid.uuid4().hex}"
        end_to_end_id = uuid.uuid4().hex  # 32 chars; ISO 20022 allows up to 35
        now = to_iso(clock.now())
        conn.execute(
            "INSERT INTO rail_attempt (id, payout_id, rail, end_to_end_id, status,"
            " created_at, updated_at) VALUES (?, ?, ?, ?, 'submitted', ?, ?)",
            (attempt_id, payout_id, rail, end_to_end_id, now, now),
        )
        states.record_initial(conn, clock, "rail_attempt", attempt_id, "submitted")
        states.transition(conn, clock, "payout", payout_id, "funds_held", "paying")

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
        _apply_outcome(conn, clock, payout, attempt_id, rail, outcome)


def _apply_outcome(conn, clock, payout, attempt_id: str, rail: str, outcome: SubmitOutcome) -> None:
    payout_id = payout["id"]
    if outcome.status is SubmitStatus.ACCEPTED:
        states.transition(conn, clock, "rail_attempt", attempt_id, "submitted", "accepted")
        _record_check(conn, clock, payout_id, attempt_id, "rail", "credit_transfer", "pass", None)
        ledger.mark_payout_paid(
            conn, clock, payout["merchant_id"], payout_id, payout["amount_cents"], rail=rail
        )
        states.transition(conn, clock, "payout", payout_id, "paying", "paid")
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
        # A reject proves no money moved, so releasing is safe.
        _release(conn, clock, payout, reason=f"rejected:{outcome.reject_class}")
    else:
        # Timeout: not a failure. The payout stays `paying`; never resend blind.
        states.transition(conn, clock, "rail_attempt", attempt_id, "submitted", "timed_out")


def _expire_stuck_submissions(conn, clock) -> int:
    cutoff = to_iso(clock.now() - SUBMIT_TIMEOUT)
    stuck = conn.execute(
        "SELECT id FROM rail_attempt WHERE status = 'submitted' AND updated_at <= ?", (cutoff,)
    ).fetchall()
    for row in stuck:
        with transaction(conn):
            states.transition(
                conn,
                clock,
                "rail_attempt",
                row["id"],
                "submitted",
                "timed_out",
                reason="no_outcome_recorded",
            )
    return len(stuck)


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
    return {
        "id": row["id"],
        "merchant_id": row["merchant_id"],
        "amount_cents": row["amount_cents"],
        "speed": row["speed"],
        "status": row["status"],
        "created_at": row["created_at"],
        "checks": [dict(c) for c in checks],
    }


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
    "get_payout",
    "request_payout",
    "run_once",
]
