from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.db import transaction
from app.ledger import ledger
from app.payouts import service
from app.rails.base import InquiryOutcome, InquiryStatus, PayeeMatch, RejectClass
from tests.fakes import (
    FOUND_ACCEPTED,
    NO_ANSWER,
    NOT_FOUND,
    TIMEOUT,
    FakeRail,
    WorkerCrash,
    reject,
)


@pytest.fixture
def rtr():
    return FakeRail("rtr")


@pytest.fixture
def seeded(conn, clock):
    """Merchant m1 with a bank account and $100.00 of sales."""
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
    return "m1"


@pytest.fixture
def api(conn, clock, rtr, seeded):
    from app.main import create_app

    return TestClient(create_app(conn, clock, {"rtr": rtr}))


def pay(api, amount_cents=5_000, key="key-1"):
    return api.post(
        "/merchants/m1/payouts",
        json={"amount_cents": amount_cents},
        headers={"Idempotency-Key": key},
    )


def payout_status(conn, payout_id):
    return conn.execute("SELECT status FROM payout WHERE id = ?", (payout_id,)).fetchone()[0]


def attempt_statuses(conn, payout_id):
    rows = conn.execute(
        "SELECT status FROM rail_attempt WHERE payout_id = ? ORDER BY created_at", (payout_id,)
    )
    return [r[0] for r in rows]


# --- Happy path: one instant payout through every step -----------------------


def test_instant_payout_end_to_end(api, conn, clock, rtr):
    response = pay(api)
    assert response.status_code == 201
    body = response.json()
    assert body["status"] == "funds_held"
    assert ledger.balances(conn, "m1") == {
        "pending": 0,
        "available": 5_000,
        "payouts_in_transit": 5_000,
    }

    assert service.run_once(conn, clock, {"rtr": rtr}) == 1
    assert payout_status(conn, body["id"]) == "paid"
    assert attempt_statuses(conn, body["id"]) == ["accepted"]
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 0
    assert len(rtr.sent) == 1 and rtr.sent[0].amount_cents == 5_000
    assert ledger.unbalanced_txns(conn) == []

    checks = api.get(f"/payouts/{body['id']}").json()["checks"]
    assert [(c["layer"], c["check_name"], c["outcome"]) for c in checks] == [
        ("platform", "bank_account_on_file", "pass"),
        ("receiver", "confirmation_of_payee", "pass"),
        ("platform", "within_instant_eligible", "pass"),
        ("rail", "credit_transfer", "pass"),
    ]


# --- Idempotency -------------------------------------------------------------


def test_same_key_same_payload_returns_same_response_and_holds_once(api, conn):
    first = pay(api)
    second = pay(api)
    assert second.status_code == first.status_code == 201
    assert second.json() == first.json()
    assert conn.execute("SELECT count(*) FROM payout").fetchone()[0] == 1
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000


def test_same_key_different_payload_is_409(api, conn):
    pay(api, amount_cents=5_000)
    assert pay(api, amount_cents=4_000).status_code == 409
    assert conn.execute("SELECT count(*) FROM payout").fetchone()[0] == 1


def test_request_validation(api):
    assert api.post("/merchants/m1/payouts", json={"amount_cents": 100}).status_code == 400
    assert pay(api, amount_cents=10.5).status_code == 422
    assert pay(api, amount_cents=0).status_code == 422
    unknown = api.post(
        "/merchants/nope/payouts", json={"amount_cents": 100}, headers={"Idempotency-Key": "k"}
    )
    assert unknown.status_code == 404


# --- Declines (platform and receiver checks) ---------------------------------


def test_over_eligible_is_declined_with_no_money_moved(api, conn):
    # $100 sales, 10% holdback → $90 eligible.
    response = pay(api, amount_cents=9_001)
    assert response.json()["status"] == "declined"
    assert ledger.balances(conn, "m1")["available"] == 10_000
    assert conn.execute("SELECT count(*) FROM outbox").fetchone()[0] == 0
    # The same key returns the same decline; a retry needs a new key.
    assert pay(api, amount_cents=9_001).json() == response.json()
    assert pay(api, amount_cents=9_000, key="key-2").json()["status"] == "funds_held"


def test_payee_no_match_declines(api, rtr):
    rtr.payee = PayeeMatch.NO_MATCH
    body = pay(api).json()
    assert body["status"] == "declined"
    assert ("receiver", "confirmation_of_payee", "fail") in [
        (c["layer"], c["check_name"], c["outcome"]) for c in body["checks"]
    ]


def test_payee_close_match_warns_and_proceeds(api, rtr):
    rtr.payee = PayeeMatch.CLOSE_MATCH
    body = pay(api).json()
    assert body["status"] == "funds_held"
    assert ("receiver", "confirmation_of_payee", "warn") in [
        (c["layer"], c["check_name"], c["outcome"]) for c in body["checks"]
    ]


# --- Rail outcomes -----------------------------------------------------------


def test_reject_releases_the_funds(api, conn, clock, rtr):
    rtr.outcomes.append(reject(RejectClass.ACCOUNT, "AC04"))  # closed account
    payout_id = pay(api).json()["id"]
    service.run_once(conn, clock, {"rtr": rtr})
    assert payout_status(conn, payout_id) == "released"
    assert attempt_statuses(conn, payout_id) == ["rejected"]
    assert ledger.balances(conn, "m1")["available"] == 10_000
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 0


def test_timeout_is_not_a_failure_and_is_never_resent(api, conn, clock, rtr):
    rtr.outcomes.append(TIMEOUT)
    payout_id = pay(api).json()["id"]
    service.run_once(conn, clock, {"rtr": rtr})
    clock.advance(seconds=10)  # before the first inquiry is due
    service.run_once(conn, clock, {"rtr": rtr})
    assert payout_status(conn, payout_id) == "paying"
    assert attempt_statuses(conn, payout_id) == ["timed_out"]
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000  # still held
    assert len(rtr.sent) == 1
    assert rtr.inquiries == []


def test_worker_crash_mid_send_becomes_a_timeout_not_a_resend(api, conn, clock, rtr):
    rtr.outcomes.append(WorkerCrash())
    payout_id = pay(api).json()["id"]
    with pytest.raises(WorkerCrash):
        service.run_once(conn, clock, {"rtr": rtr})
    assert attempt_statuses(conn, payout_id) == ["submitted"]  # outcome never saved

    clock.advance(seconds=31)  # past the submit timeout
    service.run_once(conn, clock, {"rtr": rtr})
    assert attempt_statuses(conn, payout_id) == ["timed_out"]
    assert payout_status(conn, payout_id) == "paying"
    assert len(rtr.sent) == 1


def test_unreachable_bank_with_no_fallback_rail_releases(api, conn, clock, rtr):
    rtr.unreachable.add("901")
    payout_id = pay(api).json()["id"]
    service.run_once(conn, clock, {"rtr": rtr})
    assert payout_status(conn, payout_id) == "released"
    assert rtr.sent == []
    assert ledger.balances(conn, "m1")["available"] == 10_000


# --- Status inquiry after a timeout (ADR-3) ------------------------------------
# Placeholder schedule (InquiryConfig): first inquiry 30 s after the timeout,
# then every 2 minutes; a budget of 5 inconclusive inquiries.


def timed_out_payout(api, conn, clock, rtr):
    rtr.outcomes.append(TIMEOUT)
    payout_id = pay(api).json()["id"]
    service.run_once(conn, clock, {"rtr": rtr})
    return payout_id


def tick(conn, clock, rtr, seconds):
    clock.advance(seconds=seconds)
    service.run_once(conn, clock, {"rtr": rtr})


def attempt_row(conn, payout_id):
    return conn.execute("SELECT * FROM rail_attempt WHERE payout_id = ?", (payout_id,)).fetchone()


def test_inquiry_that_finds_the_payment_marks_it_paid(api, conn, clock, rtr):
    payout_id = timed_out_payout(api, conn, clock, rtr)
    rtr.inquiry_answers.append(FOUND_ACCEPTED)
    tick(conn, clock, rtr, 30)
    assert payout_status(conn, payout_id) == "paid"
    assert attempt_statuses(conn, payout_id) == ["accepted"]
    assert ledger.balance(conn, None, "rtr_settlement") == 5_000
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 0
    assert len(rtr.sent) == 1 and len(rtr.inquiries) == 1


def test_inquiry_that_finds_a_reject_releases(api, conn, clock, rtr):
    payout_id = timed_out_payout(api, conn, clock, rtr)
    rtr.inquiry_answers.append(InquiryOutcome(InquiryStatus.REJECTED, RejectClass.ACCOUNT, "AC04"))
    tick(conn, clock, rtr, 30)
    assert payout_status(conn, payout_id) == "released"
    row = attempt_row(conn, payout_id)
    assert (row["status"], row["reject_class"], row["reason_code"]) == (
        "rejected", "account", "AC04",
    )  # fmt: skip
    assert ledger.balances(conn, "m1")["available"] == 10_000


def test_crash_mid_send_is_resolved_by_inquiry_not_resend(api, conn, clock, rtr):
    rtr.outcomes.append(WorkerCrash())
    payout_id = pay(api).json()["id"]
    with pytest.raises(WorkerCrash):
        service.run_once(conn, clock, {"rtr": rtr})
    tick(conn, clock, rtr, 31)  # past the submit timeout: timed_out
    rtr.inquiry_answers.append(FOUND_ACCEPTED)
    tick(conn, clock, rtr, 30)
    assert payout_status(conn, payout_id) == "paid"
    assert len(rtr.sent) == 1


def test_not_found_inside_a_known_window_waits_and_asks_again(api, conn, clock, rtr):
    rtr.window = timedelta(minutes=10)
    payout_id = timed_out_payout(api, conn, clock, rtr)
    for _ in range(4):  # 0:30, 2:30, 4:30, 6:30: all "not found", all inside the window
        tick(conn, clock, rtr, 30 if not rtr.inquiries else 120)
    assert payout_status(conn, payout_id) == "paying"
    assert attempt_row(conn, payout_id)["inquiries_counted"] == 0  # expected, not counted
    rtr.inquiry_answers.append(FOUND_ACCEPTED)  # a late settlement, inside the window
    tick(conn, clock, rtr, 120)
    assert payout_status(conn, payout_id) == "paid"
    assert len(rtr.sent) == 1


def test_not_found_after_a_known_window_closes_releases(api, conn, clock, rtr):
    rtr.window = timedelta(minutes=5)
    payout_id = timed_out_payout(api, conn, clock, rtr)
    tick(conn, clock, rtr, 30)  # 0:30
    tick(conn, clock, rtr, 120)  # 2:30
    tick(conn, clock, rtr, 120)  # 4:30
    assert payout_status(conn, payout_id) == "paying"
    # The next inquiry is booked for the moment the window closes, not 6:30.
    assert attempt_row(conn, payout_id)["next_inquiry_at"].startswith(
        (clock.now() + timedelta(seconds=30)).isoformat()[:19]
    )
    tick(conn, clock, rtr, 30)  # 5:00, the window has closed: proof it never settled
    assert payout_status(conn, payout_id) == "released"
    row = attempt_row(conn, payout_id)
    assert row["status"] == "not_found"
    assert ledger.balances(conn, "m1")["available"] == 10_000
    assert len(rtr.sent) == 1


def test_unknown_window_goes_to_in_review_when_the_budget_is_spent(api, conn, clock, rtr):
    payout_id = timed_out_payout(api, conn, clock, rtr)  # FakeRail: window unknown
    tick(conn, clock, rtr, 30)
    for _ in range(3):
        tick(conn, clock, rtr, 120)
    assert payout_status(conn, payout_id) == "paying"  # 4 inquiries so far
    entries_before = conn.execute("SELECT count(*) FROM ledger_entry").fetchone()[0]

    tick(conn, clock, rtr, 120)  # the 5th: budget spent
    assert payout_status(conn, payout_id) == "in_review"
    assert attempt_statuses(conn, payout_id) == ["not_found"]
    # Entering in_review moves no money: the funds stay held.
    assert conn.execute("SELECT count(*) FROM ledger_entry").fetchone()[0] == entries_before
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000

    # No automatic process moves it out, however long we wait.
    for _ in range(5):
        tick(conn, clock, rtr, 3_600)
    assert payout_status(conn, payout_id) == "in_review"
    assert len(rtr.inquiries) == 5 and len(rtr.sent) == 1


def test_a_silent_rail_after_the_window_still_goes_to_in_review(api, conn, clock, rtr):
    # Known window, but the inquiries go unanswered: without a "not found" there
    # is no proof, so the window alone never releases the funds.
    rtr.window = timedelta(minutes=1)
    rtr.inquiry_answers.extend([NO_ANSWER] * 10)
    payout_id = timed_out_payout(api, conn, clock, rtr)
    tick(conn, clock, rtr, 30)  # 0:30, inside the window: not counted
    tick(conn, clock, rtr, 30)  # 1:00, window closed: counted from here
    for _ in range(4):
        tick(conn, clock, rtr, 120)
    assert payout_status(conn, payout_id) == "in_review"
    assert attempt_row(conn, payout_id)["inquiries_counted"] == 5


def test_every_inquiry_writes_a_check_result(api, conn, clock, rtr):
    payout_id = timed_out_payout(api, conn, clock, rtr)
    rtr.inquiry_answers.extend([NOT_FOUND, NO_ANSWER, FOUND_ACCEPTED])
    tick(conn, clock, rtr, 30)
    tick(conn, clock, rtr, 120)
    tick(conn, clock, rtr, 120)
    rows = conn.execute(
        "SELECT layer, outcome, reason_code, rail_attempt_id IS NOT NULL AS linked"
        " FROM check_result WHERE check_name = 'status_inquiry' AND payout_id = ? ORDER BY id",
        (payout_id,),
    ).fetchall()
    assert [tuple(r) for r in rows] == [
        ("rail", "warn", "NOTF", 1),
        ("rail", "warn", "no_answer", 1),
        ("rail", "pass", None, 1),
    ]
