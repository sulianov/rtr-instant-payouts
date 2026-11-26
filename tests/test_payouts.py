import pytest
from fastapi.testclient import TestClient

from app.db import transaction
from app.ledger import ledger
from app.payouts import service
from app.rails.base import PayeeMatch, RejectClass
from tests.fakes import TIMEOUT, FakeRail, WorkerCrash, reject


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
    clock.advance(minutes=10)
    service.run_once(conn, clock, {"rtr": rtr})
    assert payout_status(conn, payout_id) == "paying"
    assert attempt_statuses(conn, payout_id) == ["timed_out"]
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000  # still held
    assert len(rtr.sent) == 1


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
