import sqlite3

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from app import db
from app.clock import SimClock
from app.config import HoldbackConfig
from app.db import transaction
from app.ledger import ledger
from app.ledger.ledger import LedgerError, Line
from tests.conftest import SIM_START

CFG = HoldbackConfig(rate_bps=1000, window_days=30)


@pytest.fixture
def merchant(conn, clock):
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "Test Merchant")
    return "m1"


# --- Posting rules -----------------------------------------------------------


def test_post_requires_callers_transaction(conn, clock, merchant):
    with pytest.raises(LedgerError, match="inside db.transaction"):
        ledger.record_sale(conn, clock, merchant, 1000)


@pytest.mark.parametrize(
    "lines, message",
    [
        ([Line("available", 100, "m1"), Line("card_clearing", -99)], "sum to zero"),
        ([Line("available", 100, "m1")], "at least two"),
        ([Line("available", 1.5, "m1"), Line("card_clearing", -1.5)], "integer cents"),
        ([Line("available", True, "m1"), Line("card_clearing", -1)], "integer cents"),
        ([Line("available", 0, "m1"), Line("card_clearing", 0)], "zero-amount"),
        ([Line("available", 100), Line("card_clearing", -100)], "needs a merchant_id"),
        ([Line("available", 100, "m1"), Line("card_clearing", -100, "m1")], "platform account"),
        ([Line("available", 100, "m1"), Line("petty_cash", -100)], "unknown account"),
    ],
)
def test_post_rejects_bad_transactions(conn, clock, merchant, lines, message):
    with pytest.raises(LedgerError, match=message):
        with transaction(conn):
            ledger.post(conn, clock, "sale", lines)
    assert conn.execute("SELECT count(*) FROM ledger_entry").fetchone()[0] == 0


def test_ledger_is_append_only(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 1000)
    for sql in (
        "UPDATE ledger_entry SET amount_cents = 1",
        "DELETE FROM ledger_entry",
        "UPDATE ledger_txn SET kind = 'sale'",
        "DELETE FROM ledger_txn",
    ):
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute(sql)


# --- Money movements ---------------------------------------------------------


def test_payout_lifecycle_moves_money_between_accounts(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 10_000)
        ledger.hold_for_payout(conn, clock, merchant, "p1", 6_000)
    assert ledger.balances(conn, merchant) == {
        "pending": 0,
        "available": 4_000,
        "payouts_in_transit": 6_000,
    }

    with transaction(conn):
        ledger.mark_payout_paid(conn, clock, merchant, "p1", 6_000, rail="rtr")
    assert ledger.balance(conn, merchant, "payouts_in_transit") == 0
    assert ledger.balance(conn, merchant, "available") == 4_000

    with transaction(conn):
        ledger.hold_for_payout(conn, clock, merchant, "p2", 1_000)
        ledger.release_payout(conn, clock, merchant, "p2", 1_000)
    assert ledger.balance(conn, merchant, "available") == 4_000
    assert ledger.unbalanced_txns(conn) == []


# --- Holdback (ADR-2) --------------------------------------------------------


def test_holdback_is_rate_times_recent_sales(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 10_000)
    assert ledger.holdback_cents(conn, clock, merchant, CFG) == 1_000
    assert ledger.eligible_for_instant_cents(conn, clock, merchant, CFG) == 9_000


def test_holdback_rounds_up(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 1_005)  # 10% = 100.5 cents
    assert ledger.holdback_cents(conn, clock, merchant, CFG) == 101


def test_old_sales_drop_out_of_the_holdback_window(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 10_000)
    clock.advance(days=31)
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 2_000)
    assert ledger.holdback_cents(conn, clock, merchant, CFG) == 200
    assert ledger.eligible_for_instant_cents(conn, clock, merchant, CFG) == 11_800


def test_holdback_is_capped_at_available_and_eligible_never_negative(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 10_000)
        ledger.hold_for_payout(conn, clock, merchant, "p1", 9_500)
    # Holdback would be 1,000 but only 500 is available.
    assert ledger.holdback_cents(conn, clock, merchant, CFG) == 500
    assert ledger.eligible_for_instant_cents(conn, clock, merchant, CFG) == 0


def test_in_flight_money_is_not_subtracted_twice(conn, clock, merchant):
    with transaction(conn):
        ledger.record_sale(conn, clock, merchant, 10_000)
        ledger.hold_for_payout(conn, clock, merchant, "p1", 3_000)
    # available 7,000 − holdback 1,000; the 3,000 in transit is already out.
    assert ledger.eligible_for_instant_cents(conn, clock, merchant, CFG) == 6_000


# --- Property: money is conserved under any sequence of movements ------------

operations = st.lists(
    st.one_of(
        st.tuples(st.just("sale"), st.sampled_from(["m1", "m2"]), st.integers(1, 1_000_000)),
        st.tuples(st.just("hold"), st.sampled_from(["m1", "m2"]), st.integers(1, 1_000_000)),
        st.tuples(st.just("pay"), st.sampled_from(["m1", "m2"]), st.just(0)),
        st.tuples(st.just("release"), st.sampled_from(["m1", "m2"]), st.just(0)),
        st.tuples(st.just("wait"), st.just(""), st.integers(0, 40)),
    ),
    max_size=40,
)


@settings(max_examples=200)
@given(ops=operations)
def test_money_is_conserved(ops):
    conn = db.connect()
    db.init_schema(conn)
    clock = SimClock(SIM_START)
    sold = {"m1": 0, "m2": 0}
    paid = {"m1": 0, "m2": 0}
    held: dict[str, list[tuple[str, int]]] = {"m1": [], "m2": []}
    with transaction(conn):
        for m in sold:
            ledger.create_merchant(conn, clock, m, m)

    for n, (op, m, amount) in enumerate(ops):
        if op == "wait":
            clock.advance(days=amount)
            continue
        with transaction(conn):
            if op == "sale":
                ledger.record_sale(conn, clock, m, amount)
                sold[m] += amount
            elif op == "hold":
                amount = min(amount, ledger.eligible_for_instant_cents(conn, clock, m, CFG))
                if amount > 0:
                    ledger.hold_for_payout(conn, clock, m, f"p{n}", amount)
                    held[m].append((f"p{n}", amount))
            elif op in ("pay", "release") and held[m]:
                payout_id, amt = held[m].pop(0)
                if op == "pay":
                    ledger.mark_payout_paid(conn, clock, m, payout_id, amt, rail="rtr")
                    paid[m] += amt
                else:
                    ledger.release_payout(conn, clock, m, payout_id, amt)

    assert ledger.unbalanced_txns(conn) == []
    assert (
        conn.execute("SELECT COALESCE(SUM(amount_cents), 0) FROM ledger_entry").fetchone()[0] == 0
    )
    for m in sold:
        b = ledger.balances(conn, m)
        assert b["payouts_in_transit"] == sum(amt for _, amt in held[m])
        assert b["available"] >= 0
        # Every cent sold is either still available, in transit, or paid out.
        assert b["available"] + b["payouts_in_transit"] + paid[m] == sold[m]
