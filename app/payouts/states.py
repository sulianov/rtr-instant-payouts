"""The one place where payout and rail-attempt statuses change.

Every transition is checked against the legal moves below; anything else
raises IllegalTransition. Each change is a compare-and-set
(`UPDATE ... WHERE status = <expected>`), so two workers can't both move the
same record, and every change writes an append-only `state_event` row.

Status changes never post ledger entries; only money movements do.
"""

from __future__ import annotations

import sqlite3

from app.clock import Clock, to_iso

PAYOUT_TRANSITIONS: dict[str, set[str]] = {
    "requested": {"funds_held", "declined"},
    "funds_held": {"paying"},
    "paying": {"paid", "released", "in_review"},
    "paid": {"reconciled"},
    # ADR-3: "needs a human to decide where the money goes". Ops-only exits.
    "in_review": {"paid", "paying", "released"},
    "declined": set(),
    "released": set(),
    "reconciled": set(),
}

ATTEMPT_TRANSITIONS: dict[str, set[str]] = {
    "submitted": {"accepted", "rejected", "timed_out"},
    "timed_out": {"inquiry"},
    "inquiry": {"accepted", "rejected", "not_found"},
    "accepted": set(),
    "rejected": set(),
    "not_found": set(),
}

# States that only an ops action may leave. No automatic process can.
OPS_ONLY_EXITS = {"in_review"}

_TABLES = {
    "payout": ("payout", PAYOUT_TRANSITIONS),
    "rail_attempt": ("rail_attempt", ATTEMPT_TRANSITIONS),
}


class IllegalTransition(Exception):
    pass


def check_legal(entity: str, from_status: str, to_status: str, actor: str = "system") -> None:
    _, transitions = _TABLES[entity]
    if to_status not in transitions.get(from_status, set()):
        raise IllegalTransition(f"{entity}: {from_status} → {to_status} is not allowed")
    if entity == "payout" and from_status in OPS_ONLY_EXITS and actor != "ops":
        raise IllegalTransition(f"payout: only ops can move a payout out of {from_status}")


def record_initial(
    conn: sqlite3.Connection, clock: Clock, entity: str, entity_id: str, status: str
) -> None:
    """Log the status a record was created with."""
    _event(conn, clock, entity, entity_id, None, status, "system", None)


def transition(
    conn: sqlite3.Connection,
    clock: Clock,
    entity: str,
    entity_id: str,
    from_status: str,
    to_status: str,
    *,
    actor: str = "system",
    reason: str | None = None,
) -> None:
    """Move one record from `from_status` to `to_status`, or raise."""
    check_legal(entity, from_status, to_status, actor)
    table, _ = _TABLES[entity]
    now = to_iso(clock.now())
    updated = conn.execute(
        f"UPDATE {table} SET status = ?, updated_at = ? WHERE id = ? AND status = ?",
        (to_status, now, entity_id, from_status),
    ).rowcount
    if updated != 1:
        current = conn.execute(f"SELECT status FROM {table} WHERE id = ?", (entity_id,)).fetchone()
        raise IllegalTransition(
            f"{entity} {entity_id}: expected {from_status}, found "
            f"{current['status'] if current else 'nothing'}"
        )
    _event(conn, clock, entity, entity_id, from_status, to_status, actor, reason)


def _event(conn, clock, entity, entity_id, from_status, to_status, actor, reason) -> None:
    conn.execute(
        "INSERT INTO state_event (entity, entity_id, from_status, to_status, actor, reason, at)"
        " VALUES (?, ?, ?, ?, ?, ?, ?)",
        (entity, entity_id, from_status, to_status, actor, reason, to_iso(clock.now())),
    )
