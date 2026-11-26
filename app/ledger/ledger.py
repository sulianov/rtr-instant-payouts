"""Double-entry, append-only ledger.

Rules (CLAUDE.md, "Money and ledger rules"):
- Amounts are integer cents. The entries of every transaction sum to zero.
- Append-only: the database rejects UPDATE and DELETE (see schema.sql).
- Balances are always calculated from entries; nothing is cached.
- Only money movements are posted. Status changes are not.

Sign convention: merchant accounts are positive when the platform owes the
merchant money. Platform accounts carry the opposite side of each movement,
so `rtr_settlement` totals what was paid out over RTR and `card_clearing`
totals minus what came in from the card networks.

The ledger never opens or commits a transaction. The caller does, so that
"check eligibility, then hold the funds" is one atomic step (ADR-3, Q1).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from datetime import timedelta

from app.clock import Clock, to_iso
from app.config import HoldbackConfig

MERCHANT_ACCOUNTS = ("pending", "available", "payouts_in_transit")
PLATFORM_ACCOUNTS = ("card_clearing", "rtr_settlement", "eft_settlement")
RAIL_SETTLEMENT_ACCOUNT = {"rtr": "rtr_settlement", "eft": "eft_settlement"}


class LedgerError(Exception):
    pass


@dataclass(frozen=True)
class Line:
    account: str
    amount_cents: int
    merchant_id: str | None = None


# --- Posting -----------------------------------------------------------------


def post(
    conn: sqlite3.Connection,
    clock: Clock,
    kind: str,
    lines: list[Line],
    payout_id: str | None = None,
) -> int:
    """Post one balanced transaction. Must run inside the caller's transaction."""
    if not conn.in_transaction:
        raise LedgerError("post() must run inside db.transaction(); the caller owns atomicity")
    if len(lines) < 2:
        raise LedgerError("a transaction needs at least two entries")
    for line in lines:
        # bool is a subclass of int in Python; reject it explicitly.
        if type(line.amount_cents) is not int:
            raise LedgerError(f"amount must be integer cents, got {line.amount_cents!r}")
        if line.amount_cents == 0:
            raise LedgerError("zero-amount entries are not allowed")
        if line.account in MERCHANT_ACCOUNTS and line.merchant_id is None:
            raise LedgerError(f"{line.account} needs a merchant_id")
        if line.account in PLATFORM_ACCOUNTS and line.merchant_id is not None:
            raise LedgerError(f"{line.account} is a platform account; no merchant_id")
        if line.account not in MERCHANT_ACCOUNTS + PLATFORM_ACCOUNTS:
            raise LedgerError(f"unknown account {line.account!r}")
    total = sum(line.amount_cents for line in lines)
    if total != 0:
        raise LedgerError(f"entries must sum to zero, got {total}")

    txn_id = conn.execute(
        "INSERT INTO ledger_txn (kind, payout_id, created_at) VALUES (?, ?, ?)",
        (kind, payout_id, to_iso(clock.now())),
    ).lastrowid
    conn.executemany(
        "INSERT INTO ledger_entry (txn_id, account, merchant_id, amount_cents) VALUES (?, ?, ?, ?)",
        [(txn_id, line.account, line.merchant_id, line.amount_cents) for line in lines],
    )
    return txn_id


def create_merchant(conn: sqlite3.Connection, clock: Clock, merchant_id: str, name: str) -> None:
    conn.execute(
        "INSERT INTO merchant (id, name, created_at) VALUES (?, ?, ?)",
        (merchant_id, name, to_iso(clock.now())),
    )


# --- Money movements ---------------------------------------------------------
# Thin path: sales land straight in `available`. The pending → available step
# (card settlement delay) is added with the full ledger.


def record_sale(conn, clock: Clock, merchant_id: str, amount_cents: int) -> int:
    _require_positive(amount_cents)
    return post(
        conn,
        clock,
        "sale",
        [
            Line("available", amount_cents, merchant_id),
            Line("card_clearing", -amount_cents),
        ],
    )


def hold_for_payout(conn, clock: Clock, merchant_id: str, payout_id: str, amount_cents: int) -> int:
    """available → payouts_in_transit. Posted in the same transaction as the
    eligibility check, so in-flight money is never counted as available."""
    _require_positive(amount_cents)
    return post(
        conn,
        clock,
        "payout_hold",
        [
            Line("available", -amount_cents, merchant_id),
            Line("payouts_in_transit", amount_cents, merchant_id),
        ],
        payout_id=payout_id,
    )


def mark_payout_paid(
    conn, clock: Clock, merchant_id: str, payout_id: str, amount_cents: int, rail: str
) -> int:
    """payouts_in_transit → the rail's settlement account: the money has left."""
    _require_positive(amount_cents)
    return post(
        conn,
        clock,
        "payout_paid",
        [
            Line("payouts_in_transit", -amount_cents, merchant_id),
            Line(RAIL_SETTLEMENT_ACCOUNT[rail], amount_cents),
        ],
        payout_id=payout_id,
    )


def release_payout(conn, clock: Clock, merchant_id: str, payout_id: str, amount_cents: int) -> int:
    """payouts_in_transit → available: the payout is dead, the funds go back."""
    _require_positive(amount_cents)
    return post(
        conn,
        clock,
        "payout_release",
        [
            Line("payouts_in_transit", -amount_cents, merchant_id),
            Line("available", amount_cents, merchant_id),
        ],
        payout_id=payout_id,
    )


# --- Balances (always calculated from entries) -------------------------------


def balance(conn: sqlite3.Connection, merchant_id: str | None, account: str) -> int:
    """merchant_id None = a platform account. `IS` is null-safe; `=` never matches NULL."""
    row = conn.execute(
        "SELECT COALESCE(SUM(amount_cents), 0) FROM ledger_entry"
        " WHERE merchant_id IS ? AND account = ?",
        (merchant_id, account),
    ).fetchone()
    return row[0]


def balances(conn: sqlite3.Connection, merchant_id: str) -> dict[str, int]:
    return {account: balance(conn, merchant_id, account) for account in MERCHANT_ACCOUNTS}


def holdback_cents(
    conn: sqlite3.Connection, clock: Clock, merchant_id: str, config: HoldbackConfig
) -> int:
    """ADR-2: rate x sales in the last N days, rounded up, capped at available.

    Instant-only, calculated on read, never posted. It never affects
    standard payouts.
    """
    since = to_iso(clock.now() - timedelta(days=config.window_days))
    recent_sales = conn.execute(
        "SELECT COALESCE(SUM(e.amount_cents), 0) FROM ledger_entry e"
        " JOIN ledger_txn t ON t.id = e.txn_id"
        " WHERE t.kind = 'sale' AND e.merchant_id = ? AND e.account = 'available'"
        " AND t.created_at > ?",
        (merchant_id, since),
    ).fetchone()[0]
    # Round up (ceiling division), so the cushion is never a cent short.
    raw = -(-recent_sales * config.rate_bps // 10_000)
    return min(raw, max(balance(conn, merchant_id, "available"), 0))


def eligible_for_instant_cents(
    conn: sqlite3.Connection, clock: Clock, merchant_id: str, config: HoldbackConfig
) -> int:
    """available − holdback, never below zero. In-flight money is already out
    of `available` (held in payouts_in_transit), so it isn't subtracted again."""
    available = balance(conn, merchant_id, "available")
    return max(available - holdback_cents(conn, clock, merchant_id, config), 0)


# --- Integrity ---------------------------------------------------------------


def unbalanced_txns(conn: sqlite3.Connection) -> list[int]:
    """IDs of transactions whose entries don't sum to zero. Always empty."""
    rows = conn.execute(
        "SELECT txn_id FROM ledger_entry GROUP BY txn_id HAVING SUM(amount_cents) <> 0"
    ).fetchall()
    return [row[0] for row in rows]


def _require_positive(amount_cents: int) -> None:
    if type(amount_cents) is not int or amount_cents <= 0:
        raise LedgerError(f"amount must be positive integer cents, got {amount_cents!r}")
