"""Reconciliation: the three-way match, keyed on the end-to-end ID.

  payout records   rail_attempt `accepted`, payout `paid`
  ledger           the `payout_paid` entry on the rail's settlement account
  rail             the rail's settlement report (through the adapter interface)

All three agree on the amount → the payout moves `paid → reconciled`, a
status change with no ledger entry. Anything else opens a break:

  missing_at_rail    we recorded it paid; the rail hasn't settled it within
                     the guardrail
  unknown_to_ledger  the rail settled it; we have no accepted attempt for it
                     (unknown ID, or a lost answer left the attempt timed out)
  amount_mismatch    the three records disagree on the amount
  duplicate          settled more than once (same ID twice, or two attempts of
                     one payout), or posted paid twice in the ledger
  stuck              an attempt with no final status past the guardrail

Reconciliation never moves money and never edits the ledger; it can't move a
payout out of `in_review` either (the state machine forbids it). Fixing a
break automatically (e.g. a status inquiry for a stuck payout) comes next.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime

from app.clock import Clock, to_iso
from app.config import ReconConfig
from app.db import transaction
from app.ledger.ledger import RAIL_SETTLEMENT_ACCOUNT
from app.payouts import states
from app.rails.base import RailAdapter, SettlementLine

LIVE_ATTEMPT = ("submitted", "timed_out", "inquiry")


@dataclass
class ReconResult:
    reconciled: list[str] = field(default_factory=list)  # payout IDs
    breaks_opened: list[tuple[str, str]] = field(default_factory=list)  # (kind, id)


def reconcile(
    conn: sqlite3.Connection,
    clock: Clock,
    rails: dict[str, RailAdapter],
    config: ReconConfig | None = None,
) -> ReconResult:
    config = config or ReconConfig()
    now = clock.now()
    result = ReconResult()
    for rail_name, rail in rails.items():
        # The report is fetched before the transaction: no rail call holds the lock.
        report = rail.settlement_report(now)
        slack = config.guardrails[rail_name]
        with transaction(conn):
            _reconcile_rail(conn, clock, rail_name, report, slack, result)
    return result


def _reconcile_rail(conn, clock, rail: str, report: list[SettlementLine], slack, result) -> None:
    now = clock.now()

    def overdue(since: str) -> bool:
        return datetime.fromisoformat(since) + slack <= now

    settled: dict[str, list[SettlementLine]] = defaultdict(list)
    for line in report:
        settled[line.end_to_end_id].append(line)

    attempts = {
        row["end_to_end_id"]: row
        for row in conn.execute(
            "SELECT a.id, a.payout_id, a.end_to_end_id, a.status, a.updated_at, a.settles_by,"
            " p.status AS payout_status, p.amount_cents"
            " FROM rail_attempt a JOIN payout p ON p.id = a.payout_id WHERE a.rail = ?",
            (rail,),
        )
    }
    ledger_paid = {
        row["payout_id"]: (row["total"], row["postings"])
        for row in conn.execute(
            "SELECT t.payout_id, SUM(e.amount_cents) AS total, COUNT(DISTINCT t.id) AS postings"
            " FROM ledger_txn t JOIN ledger_entry e ON e.txn_id = t.id"
            " WHERE t.kind = 'payout_paid' AND e.account = ? GROUP BY t.payout_id",
            (RAIL_SETTLEMENT_ACCOUNT[rail],),
        )
    }

    def open_break(kind, e2e=None, payout_id=None, detail=None) -> None:
        cursor = conn.execute(
            "INSERT OR IGNORE INTO recon_break (kind, rail, end_to_end_id, payout_id, detail,"
            " detected_at) VALUES (?, ?, ?, ?, ?, ?)",
            (kind, rail, e2e, payout_id, detail, to_iso(clock.now())),
        )
        if cursor.rowcount:
            result.breaks_opened.append((kind, e2e or payout_id))

    # Rail side: everything the rail says it settled.
    settled_ids_per_payout: dict[str, set[str]] = defaultdict(set)
    for e2e, lines in settled.items():
        attempt = attempts.get(e2e)
        if len(lines) > 1:
            open_break(
                "duplicate", e2e, attempt["payout_id"] if attempt else None,
                f"settled {len(lines)} times",
            )  # fmt: skip
        if attempt is None:
            open_break("unknown_to_ledger", e2e, None, "no rail attempt with this ID")
            continue
        settled_ids_per_payout[attempt["payout_id"]].add(e2e)
        if attempt["status"] != "accepted":
            open_break(
                "unknown_to_ledger", e2e, attempt["payout_id"],
                f"rail settled it; attempt is {attempt['status']}",
            )  # fmt: skip

    for payout_id, ids in settled_ids_per_payout.items():
        if len(ids) > 1:
            open_break("duplicate", None, payout_id, f"settled under {len(ids)} attempts")

    # Platform side: every attempt we sent.
    for e2e, attempt in attempts.items():
        payout_id = attempt["payout_id"]
        if attempt["status"] in LIVE_ATTEMPT:
            if overdue(attempt["updated_at"]):
                open_break("stuck", e2e, payout_id, f"attempt {attempt['status']}")
            continue
        if attempt["status"] != "accepted":
            continue  # rejected or not found: no money expected at the rail

        lines = settled.get(e2e)
        if not lines:
            if overdue(attempt["settles_by"] or attempt["updated_at"]):
                open_break("missing_at_rail", e2e, payout_id, "paid by us, not settled by rail")
            continue  # inside the guardrail: not matched yet, not a break yet

        ledger_total, postings = ledger_paid.get(payout_id, (0, 0))
        if postings > 1:
            open_break("duplicate", None, payout_id, f"posted paid {postings} times")
            continue
        amounts = {
            "payout": attempt["amount_cents"],
            "ledger": ledger_total,
            "rail": lines[0].amount_cents,
        }
        if len(set(amounts.values())) > 1:
            detail = ", ".join(f"{k}={v}" for k, v in amounts.items())
            open_break("amount_mismatch", e2e, payout_id, detail)
            continue
        if len(lines) > 1 or len(settled_ids_per_payout[payout_id]) > 1:
            continue  # duplicate already opened above
        if attempt["payout_status"] == "paid":
            states.transition(conn, clock, "payout", payout_id, "paid", "reconciled")
            result.reconciled.append(payout_id)


def open_breaks(conn: sqlite3.Connection) -> list[dict]:
    rows = conn.execute(
        "SELECT kind, rail, end_to_end_id, payout_id, detail, detected_at FROM recon_break"
        " WHERE resolved_at IS NULL ORDER BY detected_at, id"
    )
    return [dict(row) for row in rows]
