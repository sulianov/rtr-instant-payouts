import sqlite3

import pytest

from app.clock import to_iso
from app.db import transaction
from app.ledger import ledger
from app.payouts import states
from app.payouts.states import IllegalTransition


@pytest.fixture
def payout(conn, clock):
    now = to_iso(clock.now())
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "M")
        conn.execute(
            "INSERT INTO payout (id, merchant_id, amount_cents, speed, status, idempotency_key,"
            " created_at, updated_at) VALUES ('p1', 'm1', 100, 'instant', 'requested', 'k', ?, ?)",
            (now, now),
        )
    return "p1"


def move(conn, clock, payout_id, frm, to, **kw):
    with transaction(conn):
        states.transition(conn, clock, "payout", payout_id, frm, to, **kw)


def status(conn, payout_id):
    return conn.execute("SELECT status FROM payout WHERE id = ?", (payout_id,)).fetchone()[0]


def test_legal_path_and_history(conn, clock, payout):
    for frm, to in [("requested", "funds_held"), ("funds_held", "paying"), ("paying", "paid")]:
        move(conn, clock, payout, frm, to)
    assert status(conn, payout) == "paid"
    history = conn.execute(
        "SELECT from_status, to_status FROM state_event WHERE entity_id = ? ORDER BY id", (payout,)
    ).fetchall()
    assert [tuple(r) for r in history] == [
        ("requested", "funds_held"),
        ("funds_held", "paying"),
        ("paying", "paid"),
    ]


@pytest.mark.parametrize(
    "frm, to",
    [
        ("requested", "paid"),
        ("declined", "funds_held"),
        ("paid", "released"),
        ("funds_held", "paid"),
    ],
)
def test_illegal_transitions_raise(frm, to):
    with pytest.raises(IllegalTransition):
        states.check_legal("payout", frm, to)


def test_attempt_machine_requires_inquiry_after_timeout():
    with pytest.raises(IllegalTransition):
        states.check_legal("rail_attempt", "timed_out", "accepted")
    states.check_legal("rail_attempt", "timed_out", "inquiry")
    states.check_legal("rail_attempt", "inquiry", "not_found")


def test_only_ops_can_leave_in_review(conn, clock, payout):
    move(conn, clock, payout, "requested", "funds_held")
    move(conn, clock, payout, "funds_held", "paying")
    move(conn, clock, payout, "paying", "in_review")
    with pytest.raises(IllegalTransition, match="only ops"):
        move(conn, clock, payout, "in_review", "released")
    move(conn, clock, payout, "in_review", "released", actor="ops", reason="bank_confirmed_dead")
    assert status(conn, payout) == "released"


def test_compare_and_set_rejects_a_stale_expected_status(conn, clock, payout):
    move(conn, clock, payout, "requested", "funds_held")
    with pytest.raises(IllegalTransition, match="expected requested, found funds_held"):
        move(conn, clock, payout, "requested", "declined")


def test_database_allows_only_one_live_attempt_per_payout(conn, clock, payout):
    now = to_iso(clock.now())
    insert = (
        "INSERT INTO rail_attempt (id, payout_id, rail, end_to_end_id, status, created_at,"
        " updated_at) VALUES (?, 'p1', 'rtr', ?, ?, ?, ?)"
    )
    conn.execute(insert, ("a1", "e1", "timed_out", now, now))
    with pytest.raises(sqlite3.IntegrityError):
        conn.execute(insert, ("a2", "e2", "submitted", now, now))
    # A dead attempt doesn't count: a new attempt is allowed after a reject.
    conn.execute(insert, ("a3", "e3", "rejected", now, now))
