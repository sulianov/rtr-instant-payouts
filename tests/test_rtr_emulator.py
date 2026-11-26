from dataclasses import replace
from pathlib import Path

import pytest

from app.config import HoldbackConfig
from app.db import transaction
from app.ledger import ledger
from app.payouts import service
from app.rails.base import CreditTransfer, PayeeMatch, RejectClass, SubmitStatus
from app.rails.rtr_emulator import iso20022 as iso
from app.rails.rtr_emulator.adapter import RtrEmulatorAdapter, classify
from app.rails.rtr_emulator.config import (
    Account,
    EmulatorConfig,
    Faults,
    Institution,
    PayeeMatching,
)
from app.rails.rtr_emulator.exchange import Exchange

SCENARIOS = Path(__file__).resolve().parent.parent / "scenarios"

CONFIG = EmulatorConfig(
    dedupe_e2e=False,
    institutions=(
        Institution("901", "Launch participant 1"),
        Institution("951", "Large bank 1", joins_at=None),
    ),
    accounts=(
        Account("901", "1000001", "Maple Candle Co"),
        Account("901", "1000002", "Closed Shop Ltd", status="closed"),
        Account("901", "1000003", "Frozen Goods Inc", status="blocked"),
        Account("901", "1000004", "Mule Account Co", fraud=True),
    ),
)


def build(clock, config=CONFIG):
    exchange = Exchange(config, clock)
    return exchange, RtrEmulatorAdapter(exchange, clock, config.finality_window)


def transfer(e2e="e2e-1", account="1000001", name="Maple Candle Co", institution="901"):
    return CreditTransfer(e2e, 5_000, name, institution, account)


# --- Config ------------------------------------------------------------------


def test_happy_path_scenario_loads():
    config = EmulatorConfig.from_yaml(SCENARIOS / "happy-path.yaml")
    assert config.dedupe_e2e is False and config.finality_window is None
    assert len(config.institutions) == 14
    assert config.institutions[8].joins_at is not None
    assert config.accounts[0].number == "1000001"
    assert config.payee_matching == PayeeMatching()  # the file states the defaults


def test_unknown_settings_fail_loudly():
    with pytest.raises(ValueError, match="dedupe_e2ee"):
        EmulatorConfig.from_dict({"dedupe_e2ee": False})
    with pytest.raises(ValueError, match="lost_reponse_rate"):
        EmulatorConfig.from_dict({"faults": {"lost_reponse_rate": 0.1}})
    with pytest.raises(ValueError):
        EmulatorConfig(faults=Faults(lost_request_rate=1.5))


# --- Directory and confirmation of payee -------------------------------------


def test_reachability_grows_when_a_bank_joins(clock):
    joins = clock.now().replace(year=2027)
    config = replace(CONFIG, institutions=(Institution("951", "Large bank 1", joins_at=joins),))
    _, rtr = build(clock, config)
    assert not rtr.is_reachable("951")
    clock.advance(days=366)
    assert rtr.is_reachable("951")
    assert not rtr.is_reachable("999")  # not a participant at all


@pytest.mark.parametrize(
    "name, expected",
    [
        ("Maple Candle Co", PayeeMatch.MATCH),
        ("maple candle co", PayeeMatch.MATCH),
        ("Maple Candle Company", PayeeMatch.CLOSE_MATCH),
        ("Maple Candel Co", PayeeMatch.CLOSE_MATCH),
        ("Someone Else", PayeeMatch.NO_MATCH),
    ],
)
def test_confirmation_of_payee(clock, name, expected):
    _, rtr = build(clock)
    assert rtr.confirm_payee("901", "1000001", name).result is expected


def test_payee_matching_comes_from_config(clock):
    strict = replace(CONFIG, payee_matching=PayeeMatching(close_match_ratio=1.0, ignored_words=()))
    _, rtr = build(clock, strict)
    # A stricter receiving bank: a typo and a different suffix are no longer close.
    assert rtr.confirm_payee("901", "1000001", "Maple Candel Co").result is PayeeMatch.NO_MATCH
    assert rtr.confirm_payee("901", "1000001", "Maple Candle Company").result is (
        PayeeMatch.NO_MATCH
    )
    with pytest.raises(ValueError, match="close_match_ratio"):
        EmulatorConfig(payee_matching=PayeeMatching(close_match_ratio=0))


def test_payee_check_is_unavailable_for_an_unreachable_bank(clock):
    _, rtr = build(clock)
    assert rtr.confirm_payee("999", "1", "X").result is PayeeMatch.UNAVAILABLE
    assert rtr.confirm_payee("901", "nope", "X").result is PayeeMatch.NO_MATCH


# --- Credit transfers --------------------------------------------------------


def test_accepted_transfer_settles_once(clock):
    exchange, rtr = build(clock)
    assert rtr.submit_credit_transfer(transfer()).status is SubmitStatus.ACCEPTED
    assert [(s.end_to_end_id, s.amount_cents) for s in exchange.settlements] == [("e2e-1", 5_000)]
    assert iso.parse(exchange.received[0]).end_to_end_id == "e2e-1"


@pytest.mark.parametrize(
    "account, name, institution, code, reject_class",
    [
        ("9999999", "Maple Candle Co", "901", "AC01", RejectClass.ACCOUNT),
        ("1000002", "Closed Shop Ltd", "901", "AC04", RejectClass.ACCOUNT),
        ("1000003", "Frozen Goods Inc", "901", "AC06", RejectClass.ACCOUNT),
        ("1000001", "Someone Else", "901", "BE01", RejectClass.ACCOUNT),
        ("1000004", "Mule Account Co", "901", "FRAD", RejectClass.FRAUD),
        ("1000001", "Maple Candle Co", "999", "AB08", RejectClass.RAIL_AVAILABILITY),
    ],
)
def test_rejects_are_classified_and_move_no_money(
    clock, account, name, institution, code, reject_class
):
    exchange, rtr = build(clock)
    payment = transfer(account=account, name=name, institution=institution)
    outcome = rtr.submit_credit_transfer(payment)
    assert (outcome.status, outcome.reason_code, outcome.reject_class) == (
        SubmitStatus.REJECTED,
        code,
        reject_class,
    )
    assert exchange.settlements == []


def test_unknown_reject_codes_count_as_message_errors():
    assert classify("ZZ99") is RejectClass.MESSAGE
    assert classify(None) is RejectClass.MESSAGE


def test_malformed_message_gets_admi002(clock):
    exchange, _ = build(clock)
    answer = iso.parse(exchange.handle(b"<garbage"))
    assert isinstance(answer, iso.MessageRejectMsg) and answer.reason_code == "FF01"
    assert exchange.settlements == []


def test_admi002_maps_to_the_message_class(clock):
    exchange, rtr = build(clock)
    # An end-to-end ID over 35 characters is a malformed message.
    outcome = rtr.submit_credit_transfer(transfer(e2e="x" * 36))
    assert (outcome.status, outcome.reject_class) == (SubmitStatus.REJECTED, RejectClass.MESSAGE)
    assert exchange.settlements == []


# --- Dedup: the setting the headline invariant tests rely on -----------------


def test_dedup_off_a_resend_really_pays_twice(clock):
    exchange, rtr = build(clock, replace(CONFIG, dedupe_e2e=False))
    rtr.submit_credit_transfer(transfer())
    rtr.submit_credit_transfer(transfer())
    assert len(exchange.settlements) == 2  # the double payout a blind resend causes


def test_dedup_on_a_resend_gets_the_same_answer_and_settles_once(clock):
    exchange, rtr = build(clock, replace(CONFIG, dedupe_e2e=True))
    first = rtr.submit_credit_transfer(transfer())
    second = rtr.submit_credit_transfer(transfer())
    assert first == second
    assert len(exchange.settlements) == 1


# --- Faults ------------------------------------------------------------------


def test_lost_response_means_money_moved_but_we_saw_a_timeout(clock):
    exchange, rtr = build(clock, replace(CONFIG, faults=Faults(lost_response_rate=1.0)))
    assert rtr.submit_credit_transfer(transfer()).status is SubmitStatus.TIMEOUT
    assert len(exchange.settlements) == 1


def test_lost_request_means_nothing_moved_and_we_saw_a_timeout(clock):
    exchange, rtr = build(clock, replace(CONFIG, faults=Faults(lost_request_rate=1.0)))
    assert rtr.submit_credit_transfer(transfer()).status is SubmitStatus.TIMEOUT
    assert exchange.settlements == []


def test_faults_are_repeatable_for_a_seed(clock):
    def run():
        config = replace(CONFIG, faults=Faults(lost_response_rate=0.5), seed=7)
        _, rtr = build(clock, config)
        return [rtr.submit_credit_transfer(transfer(e2e=f"e{i}")).status for i in range(20)]

    assert run() == run()
    assert {SubmitStatus.ACCEPTED, SubmitStatus.TIMEOUT} <= set(run())


# --- Status inquiry (pacs.028); the orchestrator side comes next -------------


def inquire(exchange, clock, e2e):
    return iso.parse(exchange.handle(iso.build(iso.StatusRequestMsg("Q-1", clock.now(), e2e))))


def test_inquiry_after_a_lost_response_finds_the_settlement(clock):
    exchange, rtr = build(clock, replace(CONFIG, faults=Faults(lost_response_rate=1.0)))
    rtr.submit_credit_transfer(transfer())
    answer = inquire(exchange, clock, "e2e-1")
    assert isinstance(answer, iso.StatusReportMsg) and answer.status == iso.ACSC


def test_inquiry_after_a_lost_request_says_not_found(clock):
    exchange, rtr = build(clock, replace(CONFIG, faults=Faults(lost_request_rate=1.0)))
    rtr.submit_credit_transfer(transfer())
    answer = inquire(exchange, clock, "e2e-1")
    assert isinstance(answer, iso.MessageRejectMsg) and answer.reason_code == iso.NOT_FOUND


# --- Through the orchestrator: one instant payout on the emulated rail -------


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


def request(conn, clock, rails, key="k1", amount_cents=5_000):
    return service.request_payout(
        conn,
        clock,
        rails,
        merchant_id="m1",
        amount_cents=amount_cents,
        speed="instant",
        idempotency_key=key,
        holdback=HoldbackConfig(),
    ).body


def test_instant_payout_end_to_end_on_the_emulator(conn, clock, merchant):
    exchange, rtr = build(clock)
    rails = {"rtr": rtr}
    body = request(conn, clock, rails)
    assert body["status"] == "funds_held"
    service.run_once(conn, clock, rails)

    assert service.get_payout(conn, body["id"])["status"] == "paid"
    # The platform's record and the exchange's record of money moved agree.
    e2e = conn.execute(
        "SELECT end_to_end_id FROM rail_attempt WHERE payout_id = ?", (body["id"],)
    ).fetchone()[0]
    assert [(s.end_to_end_id, s.amount_cents) for s in exchange.settlements] == [(e2e, 5_000)]
    assert ledger.balance(conn, None, "rtr_settlement") == 5_000
    assert ledger.unbalanced_txns(conn) == []


def test_closed_account_releases_the_funds(conn, clock, merchant):
    accounts = (Account("901", "1000001", "Maple Candle Co", status="closed"),)
    _, rtr = build(clock, replace(CONFIG, accounts=accounts))
    rails = {"rtr": rtr}
    body = request(conn, clock, rails)
    service.run_once(conn, clock, rails)
    attempt = conn.execute(
        "SELECT status, reject_class, reason_code FROM rail_attempt WHERE payout_id = ?",
        (body["id"],),
    ).fetchone()
    assert tuple(attempt) == ("rejected", "account", "AC04")
    assert service.get_payout(conn, body["id"])["status"] == "released"
    assert ledger.balances(conn, "m1")["available"] == 10_000


def test_lost_response_leaves_the_payout_held_not_resent(conn, clock, merchant):
    exchange, rtr = build(clock, replace(CONFIG, faults=Faults(lost_response_rate=1.0)))
    rails = {"rtr": rtr}
    body = request(conn, clock, rails)
    service.run_once(conn, clock, rails)
    clock.advance(minutes=5)
    service.run_once(conn, clock, rails)
    # Money moved at the exchange; the platform keeps it held and never resends.
    assert len(exchange.settlements) == 1
    assert len(exchange.received) == 1
    assert service.get_payout(conn, body["id"])["status"] == "paying"
    assert ledger.balance(conn, "m1", "payouts_in_transit") == 5_000
