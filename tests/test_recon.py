from dataclasses import replace

import pytest

from app.config import HoldbackConfig
from app.db import transaction
from app.ledger import ledger
from app.payouts import service
from app.rails.base import CreditTransfer, SettlementLine
from app.rails.rtr_emulator.adapter import RtrEmulatorAdapter
from app.rails.rtr_emulator.config import Account, Faults
from app.rails.rtr_emulator.exchange import Exchange
from app.recon.match import open_breaks, reconcile
from tests.fakes import FakeRail
from tests.test_rtr_emulator import CONFIG


@pytest.fixture
def merchant(conn, clock):
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "Maple Candle Co")
        service.add_bank_account(
            conn,
            clock,
            merchant_id="m1",
            institution_id="901",
            account_number="1000001",
            holder_name="Maple Candle Co",
        )
        ledger.record_sale(conn, clock, "m1", 10_000)
    return "m1"


def emulated(clock, **changes):
    exchange = Exchange(replace(CONFIG, **changes), clock)
    return exchange, {"rtr": RtrEmulatorAdapter(exchange, clock)}


def pay(conn, clock, rails, key="k1", amount_cents=5_000):
    body = service.request_payout(
        conn,
        clock,
        rails,
        merchant_id="m1",
        amount_cents=amount_cents,
        speed="instant",
        idempotency_key=key,
        holdback=HoldbackConfig(),
    ).body
    service.run_once(conn, clock, rails)
    return body["id"]


def status(conn, payout_id):
    return conn.execute("SELECT status FROM payout WHERE id = ?", (payout_id,)).fetchone()[0]


def e2e_of(conn, payout_id):
    return conn.execute(
        "SELECT end_to_end_id FROM rail_attempt WHERE payout_id = ?", (payout_id,)
    ).fetchone()[0]


def kinds(conn):
    return sorted(b["kind"] for b in open_breaks(conn))


def ledger_txn_count(conn):
    return conn.execute("SELECT count(*) FROM ledger_txn").fetchone()[0]


# --- The match ---------------------------------------------------------------


def test_three_way_match_reconciles_the_payout(conn, clock, merchant):
    _, rails = emulated(clock)
    payout_id = pay(conn, clock, rails)
    assert status(conn, payout_id) == "paid"

    entries_before = ledger_txn_count(conn)
    result = reconcile(conn, clock, rails)
    assert result.reconciled == [payout_id]
    assert status(conn, payout_id) == "reconciled"
    assert open_breaks(conn) == []
    assert ledger_txn_count(conn) == entries_before  # a status change, never money

    # Running it again finds nothing new.
    again = reconcile(conn, clock, rails)
    assert again.reconciled == [] and again.breaks_opened == []


# --- Breaks ------------------------------------------------------------------


def test_missing_at_rail_waits_for_the_guardrail(conn, clock, merchant):
    rtr = FakeRail("rtr")  # accepts, but its settlement report stays empty
    rails = {"rtr": rtr}
    payout_id = pay(conn, clock, rails)

    clock.advance(minutes=59)
    reconcile(conn, clock, rails)
    assert open_breaks(conn) == []  # inside the 1-hour RTR guardrail: not yet a break
    assert status(conn, payout_id) == "paid"

    clock.advance(minutes=2)
    reconcile(conn, clock, rails)
    assert kinds(conn) == ["missing_at_rail"]
    assert status(conn, payout_id) == "paid"


def test_amount_mismatch_is_a_break_not_a_match(conn, clock, merchant):
    rtr = FakeRail("rtr")
    rails = {"rtr": rtr}
    payout_id = pay(conn, clock, rails)
    rtr.report.append(SettlementLine(e2e_of(conn, payout_id), 4_999, clock.now()))

    reconcile(conn, clock, rails)
    [found] = open_breaks(conn)
    assert found["kind"] == "amount_mismatch"
    assert found["detail"] == "payout=5000, ledger=5000, rail=4999"
    assert status(conn, payout_id) == "paid"


def test_a_double_settlement_is_caught(conn, clock, merchant):
    exchange, rails = emulated(clock, dedupe_e2e=False)
    payout_id = pay(conn, clock, rails)
    # Someone resends the same pacs.008 blind: with no rail dedup it settles again.
    sent = exchange.received[0]
    exchange.handle(sent)
    assert len(exchange.settlements) == 2

    reconcile(conn, clock, rails)
    assert kinds(conn) == ["duplicate"]
    assert status(conn, payout_id) == "paid"  # never reconciled while it's a break


def test_lost_answer_shows_as_unknown_to_ledger_then_stuck(conn, clock, merchant):
    exchange, rails = emulated(clock, faults=Faults(lost_response_rate=1.0))
    payout_id = pay(conn, clock, rails)
    assert status(conn, payout_id) == "paying"  # we saw a timeout
    assert len(exchange.settlements) == 1  # but the money moved

    reconcile(conn, clock, rails)
    assert kinds(conn) == ["unknown_to_ledger"]

    clock.advance(hours=1, seconds=1)
    reconcile(conn, clock, rails)
    assert kinds(conn) == ["stuck", "unknown_to_ledger"]
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000  # still held


def test_a_settlement_nobody_sent_is_unknown_to_ledger(conn, clock, merchant):
    rtr = FakeRail("rtr")
    rtr.report.append(SettlementLine("never-sent", 1_000, clock.now()))
    reconcile(conn, clock, {"rtr": rtr})
    [found] = open_breaks(conn)
    assert (found["kind"], found["end_to_end_id"], found["payout_id"]) == (
        "unknown_to_ledger",
        "never-sent",
        None,
    )


def test_rerunning_never_opens_the_same_break_twice(conn, clock, merchant):
    rtr = FakeRail("rtr")
    rtr.report.append(SettlementLine("never-sent", 1_000, clock.now()))
    for _ in range(3):
        reconcile(conn, clock, {"rtr": rtr})
    assert len(open_breaks(conn)) == 1


def test_rejected_payouts_expect_no_money_and_raise_no_break(conn, clock, merchant):
    closed = (Account("901", "1000001", "Maple Candle Co", status="closed"),)
    _, rails = emulated(clock, accounts=closed)  # the rail rejects with AC04
    payout_id = pay(conn, clock, rails)
    assert status(conn, payout_id) == "released"
    clock.advance(hours=2)
    reconcile(conn, clock, rails)
    assert open_breaks(conn) == []


def test_the_adapter_reports_what_the_exchange_settled(clock):
    exchange, rails = emulated(clock)
    rails["rtr"].submit_credit_transfer(
        CreditTransfer("e2e-1", 5_000, "Maple Candle Co", "901", "1000001")
    )
    [line] = rails["rtr"].settlement_report(clock.now())
    assert (line.end_to_end_id, line.amount_cents) == ("e2e-1", 5_000)
