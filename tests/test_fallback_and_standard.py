"""EFT fallback for instant payouts, and standard payouts (SCOPE §12 item 9)."""

from datetime import UTC, date, datetime, timedelta

import pytest
from fastapi.testclient import TestClient

from app.business_days import BusinessCalendar
from app.clock import SimClock
from app.config import ReconConfig
from app.db import transaction
from app.ledger import ledger
from app.main import create_app
from app.payouts import service
from app.rails.base import PayeeMatch, RejectClass
from app.rails.eft_batch.adapter import EftBatchAdapter
from app.rails.eft_batch.bank import EftBank, EftConfig
from app.recon.match import open_breaks, reconcile
from tests.fakes import TIMEOUT, FakeRail, reject


@pytest.fixture
def rtr():
    return FakeRail("rtr")


@pytest.fixture
def eft():
    return FakeRail("eft")  # takes payments at once; the real cutoff is tested below


@pytest.fixture
def rails(rtr, eft):
    return {"rtr": rtr, "eft": eft}


@pytest.fixture
def api(conn, clock, rails):
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "Maple Candle Co")
        service.add_bank_account(
            conn,
            clock,
            merchant_id="m1",
            institution_id="901",
            account_number="1234567",
            holder_name="Maple Candle Co",
        )
        ledger.record_sale(conn, clock, "m1", 10_000)
    return TestClient(create_app(conn, clock, rails))


def pay(api, amount_cents=5_000, key="key-1", speed="instant"):
    return api.post(
        "/merchants/m1/payouts",
        json={"amount_cents": amount_cents, "speed": speed},
        headers={"Idempotency-Key": key},
    ).json()


def attempts(conn, payout_id):
    rows = conn.execute(
        "SELECT rail, status FROM rail_attempt WHERE payout_id = ? ORDER BY created_at, rowid",
        (payout_id,),
    )
    return [tuple(r) for r in rows]


def payout(conn, payout_id):
    return service.get_payout(conn, payout_id)


def ops_cases(conn):
    return [r[0] for r in conn.execute("SELECT kind FROM ops_case")]


# --- Instant: what each RTR reject class does ------------------------------------


def test_rail_availability_reject_falls_back_to_eft(api, conn, clock, rails, rtr, eft):
    rtr.outcomes.append(reject(RejectClass.RAIL_AVAILABILITY, "AB08"))
    payout_id = pay(api)["id"]
    service.run_once(conn, clock, rails)
    assert attempts(conn, payout_id) == [("rtr", "rejected"), ("eft", "accepted")]
    body = payout(conn, payout_id)
    assert body["status"] == "paid"
    assert body["fallback_reason"] == "rtr_rail_availability"  # the merchant is told why
    assert ledger.balance(conn, None, "eft_settlement") == 5_000
    assert ledger.balance(conn, None, "rtr_settlement") == 0
    assert len(rtr.sent) == 1 and len(eft.sent) == 1


def test_message_reject_falls_back_and_alerts_engineering(api, conn, clock, rails, rtr, eft):
    rtr.outcomes.append(reject(RejectClass.MESSAGE, "FF01"))
    payout_id = pay(api)["id"]
    service.run_once(conn, clock, rails)
    assert attempts(conn, payout_id) == [("rtr", "rejected"), ("eft", "accepted")]
    assert ops_cases(conn) == ["engineering_alert"]
    assert len(rtr.sent) == 1  # never resent on RTR


@pytest.mark.parametrize(
    ("reject_class", "code"), [(RejectClass.ACCOUNT, "AC04"), (RejectClass.FRAUD, "FRAD")]
)
def test_account_and_fraud_rejects_never_fall_back(
    api, conn, clock, rails, rtr, eft, reject_class, code
):
    rtr.outcomes.append(reject(reject_class, code))
    payout_id = pay(api)["id"]
    service.run_once(conn, clock, rails)
    assert payout(conn, payout_id)["status"] == "released"
    assert eft.sent == []
    assert ledger.balances(conn, "m1")["available"] == 10_000


def test_bank_not_on_rtr_goes_over_eft_and_says_why(api, conn, clock, rails, rtr, eft):
    rtr.unreachable.add("901")
    payout_id = pay(api)["id"]
    service.run_once(conn, clock, rails)
    assert attempts(conn, payout_id) == [("eft", "accepted")]
    assert payout(conn, payout_id)["fallback_reason"] == "bank_not_on_rtr"
    assert rtr.sent == []


def test_proven_dead_rtr_attempt_falls_back_to_eft(api, conn, clock, rails, rtr, eft):
    rtr.window = timedelta(minutes=1)
    rtr.outcomes.append(TIMEOUT)
    payout_id = pay(api)["id"]
    service.run_once(conn, clock, rails)
    for seconds in (30, 30):  # 0:30 not found (inside), 1:00 not found (window closed)
        clock.advance(seconds=seconds)
        service.run_once(conn, clock, rails)
    # Same worker run: the EFT attempt goes out as soon as the RTR one is dead.
    assert attempts(conn, payout_id) == [("rtr", "not_found"), ("eft", "accepted")]
    body = payout(conn, payout_id)
    assert (body["status"], body["fallback_reason"]) == ("paid", "rtr_attempt_dead")
    assert len(rtr.sent) == 1
    # The hold moved once and was paid once.
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 0
    assert ledger.balance(conn, None, "eft_settlement") == 5_000


def test_without_an_eft_rail_a_fallback_releases(conn, clock, rtr):
    rails = {"rtr": rtr}
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "Maple Candle Co")
        service.add_bank_account(
            conn, clock, merchant_id="m1", institution_id="901", account_number="1",
            holder_name="Maple Candle Co",
        )  # fmt: skip
        ledger.record_sale(conn, clock, "m1", 10_000)
    api = TestClient(create_app(conn, clock, rails))
    rtr.outcomes.append(reject(RejectClass.RAIL_AVAILABILITY, "AB08"))
    payout_id = pay(api)["id"]
    service.run_once(conn, clock, rails)
    assert payout(conn, payout_id)["status"] == "released"


# --- Standard payouts ------------------------------------------------------------


def test_standard_goes_straight_to_eft(api, conn, clock, rails, rtr, eft):
    payout_id = pay(api, speed="standard")["id"]
    service.run_once(conn, clock, rails)
    assert attempts(conn, payout_id) == [("eft", "accepted")]
    body = payout(conn, payout_id)
    assert body["status"] == "paid" and "fallback_reason" not in body
    assert rtr.sent == []


def test_standard_has_no_instant_holdback(api):
    # $100 of sales: instant may take $90 (10% holdback), standard all $100.
    assert pay(api, 10_000, key="i")["status"] == "declined"
    assert pay(api, 10_000, key="s", speed="standard")["status"] == "funds_held"
    assert pay(api, 1, key="s2", speed="standard")["status"] == "declined"  # nothing left


@pytest.mark.parametrize("result", [PayeeMatch.CLOSE_MATCH, PayeeMatch.UNAVAILABLE])
def test_payee_warns_do_not_block_standard_on_a_new_account(api, rtr, result):
    rtr.payee = result
    assert pay(api, speed="instant", key="i")["status"] == "declined"
    assert pay(api, speed="standard", key="s")["status"] == "funds_held"


def test_payee_no_match_declines_standard_too(api, conn, rtr):
    rtr.payee = PayeeMatch.NO_MATCH
    assert pay(api, speed="standard")["status"] == "declined"
    assert ops_cases(conn) == ["payee_no_match_new_account"]


def test_standard_without_an_eft_rail_is_declined(conn, clock, rtr):
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "Maple Candle Co")
        service.add_bank_account(
            conn, clock, merchant_id="m1", institution_id="901", account_number="1",
            holder_name="Maple Candle Co",
        )  # fmt: skip
        ledger.record_sale(conn, clock, "m1", 10_000)
    api = TestClient(create_app(conn, clock, {"rtr": rtr}))
    body = pay(api, speed="standard")
    assert body["status"] == "declined"
    assert ("standard_rail_available", "no_standard_rail") in [
        (c["check_name"], c["reason_code"]) for c in body["checks"]
    ]


# --- With the real EFT batch rail: cutoff, arrival date, reconciliation ---------


@pytest.fixture
def batch(conn):
    clock = SimClock(datetime(2026, 11, 25, 14, 0, tzinfo=UTC))  # Wednesday afternoon
    calendar = BusinessCalendar(holidays=frozenset({date(2026, 11, 27)}))  # make Fri a holiday
    bank = EftBank(EftConfig(calendar=calendar, seed=2), clock)
    rails = {"rtr": FakeRail("rtr"), "eft": EftBatchAdapter(bank, clock)}
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m1", "Maple Candle Co")
        service.add_bank_account(
            conn, clock, merchant_id="m1", institution_id="901", account_number="1",
            holder_name="Maple Candle Co",
        )  # fmt: skip
        ledger.record_sale(conn, clock, "m1", 10_000)
    return clock, bank, rails, TestClient(create_app(conn, clock, rails))


def test_eft_payout_waits_for_the_cutoff_with_funds_held(conn, batch):
    clock, bank, rails, api = batch
    payout_id = pay(api, speed="standard")["id"]
    service.run_once(conn, clock, rails)
    clock.advance(hours=6, minutes=59)  # 20:59, one minute before the cutoff
    service.run_once(conn, clock, rails)
    assert payout(conn, payout_id)["status"] == "funds_held"
    assert attempts(conn, payout_id) == [] and bank.items == []
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000

    clock.advance(minutes=1)  # 21:00
    service.run_once(conn, clock, rails)
    body = payout(conn, payout_id)
    assert body["status"] == "paid"
    # File on Wed; 3 business days, skipping Friday's holiday and the weekend.
    assert body["arrives_by"] == "2026-12-01"


def test_eft_reconciles_after_settlement_and_breaks_only_past_its_promise(conn, batch):
    clock, bank, rails, api = batch
    payout_id = pay(api, speed="standard")["id"]
    clock.advance(hours=7)
    service.run_once(conn, clock, rails)
    [item] = bank.items

    # Paid but not settled yet: not a break, however many days pass inside the promise.
    clock.advance(item.settles_at - clock.now() - timedelta(minutes=1))
    assert reconcile(conn, clock, rails, ReconConfig()).breaks_opened == []
    assert payout(conn, payout_id)["status"] == "paid"

    clock.advance(minutes=1)  # settled
    assert reconcile(conn, clock, rails, ReconConfig()).reconciled == [payout_id]


def test_eft_missing_past_its_promise_is_a_break(conn, batch):
    clock, bank, rails, api = batch
    pay(api, speed="standard")
    clock.advance(hours=7)
    service.run_once(conn, clock, rails)
    bank.items.clear()  # the bank lost it: it will never settle
    settles_by = datetime.fromisoformat(
        conn.execute("SELECT settles_by FROM rail_attempt").fetchone()[0]
    )
    clock.advance(settles_by - clock.now() - timedelta(seconds=1))
    reconcile(conn, clock, rails, ReconConfig())
    assert open_breaks(conn) == []
    clock.advance(seconds=1)
    reconcile(conn, clock, rails, ReconConfig())
    assert [b["kind"] for b in open_breaks(conn)] == ["missing_at_rail"]


def test_a_late_worker_still_sends_the_eft_file(conn, batch):
    # Regression: found by the invariant test. A worker that first ran after
    # the cutoff rescheduled the item to the next cutoff, every day, forever.
    clock, bank, rails, api = batch
    payout_id = pay(api, speed="standard")["id"]
    clock.advance(hours=7, minutes=20)  # 21:20 Wednesday: 20 minutes late
    service.run_once(conn, clock, rails)
    body = payout(conn, payout_id)
    assert body["status"] == "paid"
    # The file missed Wednesday's cutoff, so the bank processes it Thursday
    # (Friday is a holiday here): 3 business days → Tuesday.
    assert body["arrives_by"] == "2026-12-02"
    [item] = bank.items
    assert item.settles_at.date() <= date(2026, 12, 2)


# --- Fraud block -------------------------------------------------------------------


def fraud_case_id(conn):
    return conn.execute("SELECT id FROM ops_case WHERE kind = 'fraud_reject'").fetchone()[0]


def test_fraud_reject_opens_a_case_and_blocks_instant(api, conn, clock, rails, rtr, eft):
    rtr.outcomes.append(reject(RejectClass.FRAUD, "FRAD"))
    first = pay(api, amount_cents=1_000, key="k1")["id"]
    service.run_once(conn, clock, rails)
    assert payout(conn, first)["status"] == "released"
    assert ops_cases(conn) == ["fraud_reject"]

    blocked = pay(api, amount_cents=1_000, key="k2")
    assert blocked["status"] == "declined"
    assert ("platform", "instant_not_blocked", "fail", "fraud_block") in [
        (c["layer"], c["check_name"], c["outcome"], c["reason_code"]) for c in blocked["checks"]
    ]
    # Standard payouts continue: slower, so lower risk.
    assert pay(api, amount_cents=1_000, key="k3", speed="standard")["status"] == "funds_held"
    assert len(rtr.sent) == 1  # nothing else went near RTR


def test_fraud_reject_found_by_inquiry_also_blocks(api, conn, clock, rails, rtr):
    from app.rails.base import InquiryOutcome, InquiryStatus

    rtr.outcomes.append(TIMEOUT)
    rtr.inquiry_answers.append(InquiryOutcome(InquiryStatus.REJECTED, RejectClass.FRAUD, "FRAD"))
    payout_id = pay(api, key="k1")["id"]
    service.run_once(conn, clock, rails)
    clock.advance(seconds=30)
    service.run_once(conn, clock, rails)
    assert payout(conn, payout_id)["status"] == "released"
    assert pay(api, amount_cents=1_000, key="k2")["status"] == "declined"


def test_only_ops_clears_the_block_and_only_with_a_reason(api, conn, clock, rails, rtr):
    rtr.outcomes.append(reject(RejectClass.FRAUD, "FRAD"))
    pay(api, amount_cents=1_000, key="k1")
    service.run_once(conn, clock, rails)
    case_id = fraud_case_id(conn)

    assert api.get("/ops/cases").json()[0]["kind"] == "fraud_reject"
    assert api.post(f"/ops/cases/{case_id}/clear", json={"reason": ""}).status_code == 422
    cleared = api.post(f"/ops/cases/{case_id}/clear", json={"reason": "merchant verified by phone"})
    assert cleared.status_code == 200
    assert cleared.json()["cleared_reason"] == "merchant verified by phone"
    assert api.post(f"/ops/cases/{case_id}/clear", json={"reason": "again"}).status_code == 409
    assert api.post("/ops/cases/999/clear", json={"reason": "x"}).status_code == 404
    assert api.get("/ops/cases").json() == []

    # The block was derived from the open case, so instant works again.
    assert pay(api, amount_cents=1_000, key="k2")["status"] == "funds_held"


def test_clearing_a_case_never_moves_money(api, conn, clock, rails, rtr):
    rtr.outcomes.append(reject(RejectClass.FRAUD, "FRAD"))
    pay(api, amount_cents=1_000, key="k1")
    service.run_once(conn, clock, rails)
    entries = conn.execute("SELECT count(*) FROM ledger_entry").fetchone()[0]
    service.clear_ops_case(conn, clock, fraud_case_id(conn), "false positive")
    assert conn.execute("SELECT count(*) FROM ledger_entry").fetchone()[0] == entries


def test_a_fraud_block_is_per_merchant(api, conn, clock, rails, rtr):
    with transaction(conn):
        ledger.create_merchant(conn, clock, "m2", "North Shore Bikes")
        service.add_bank_account(
            conn, clock, merchant_id="m2", institution_id="901", account_number="2",
            holder_name="North Shore Bikes",
        )  # fmt: skip
        ledger.record_sale(conn, clock, "m2", 10_000)
    rtr.outcomes.append(reject(RejectClass.FRAUD, "FRAD"))
    pay(api, amount_cents=1_000, key="k1")
    service.run_once(conn, clock, rails)
    other = api.post(
        "/merchants/m2/payouts", json={"amount_cents": 1_000}, headers={"Idempotency-Key": "k"}
    ).json()
    assert other["status"] == "funds_held"
