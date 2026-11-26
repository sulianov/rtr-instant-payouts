"""The headline invariants, first version.

Hypothesis generates random runs: payouts of random sizes to banks in random
states, replayed requests (same Idempotency-Key), lost requests and lost
answers at the rail, and random gaps of time, with rail dedup OFF and the
finality window both known and unknown. After every run:

  1. Zero double payouts: no payout settled at the rail more than once.
  2. Money leaves only for `paid`/`reconciled` payouts, exactly once;
     a `released` or `declined` payout never had money settle.
  3. The ledger balances: every transaction sums to zero.
  4. Conservation: for each merchant, sales = available + in transit + paid out.
  5. Idempotency: one payout per key, however often the key was replayed.
  6. The ledger and the rail agree on how much left.

Grows at the weekend: status inquiries, EFT fallback, worker crashes,
duplicate acknowledgements, 10,000 runs.
"""

from __future__ import annotations

from collections import Counter

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from app import db
from app.clock import SimClock
from app.config import HoldbackConfig
from app.ledger import ledger
from app.payouts import service
from app.rails.rtr_emulator.adapter import RtrEmulatorAdapter
from app.rails.rtr_emulator.config import Account, EmulatorConfig, Faults, Institution
from app.rails.rtr_emulator.exchange import Exchange
from app.recon.match import reconcile
from tests.conftest import SIM_START

MERCHANTS = {
    # merchant: (institution, account, holder name on file at the bank)
    "m_open": ("901", "1000001", "Open Account Co"),
    "m_closed": ("901", "1000002", "Closed Account Co"),
    "m_fraud": ("901", "1000003", "Flagged Account Co"),
    "m_unreachable": ("999", "1000004", "Elsewhere Co"),
}
ACCOUNTS = (
    Account("901", "1000001", "Open Account Co"),
    Account("901", "1000002", "Closed Account Co", status="closed"),
    Account("901", "1000003", "Flagged Account Co", fraud=True),
)

payout_request = st.fixed_dictionaries(
    {
        "merchant": st.sampled_from(sorted(MERCHANTS)),
        "amount_cents": st.integers(min_value=1, max_value=60_000),
        "replays": st.integers(min_value=0, max_value=2),  # same key sent again
        "wait_s": st.integers(min_value=0, max_value=7_200),  # time before the next step
    }
)

run = st.fixed_dictionaries(
    {
        "requests": st.lists(payout_request, min_size=1, max_size=12),
        "sales_cents": st.integers(min_value=0, max_value=200_000),
        "lost_request_rate": st.sampled_from([0.0, 0.2, 0.5]),
        "lost_response_rate": st.sampled_from([0.0, 0.2, 0.5]),
        "finality_window_s": st.sampled_from([None, 60, 3_600]),
        "seed": st.integers(min_value=0, max_value=2**16),
    }
)


@settings(max_examples=200, deadline=None, suppress_health_check=[HealthCheck.too_slow])
@given(run)
def test_no_double_payouts_and_the_books_balance(scenario):
    clock = SimClock(SIM_START)
    config = EmulatorConfig(
        dedupe_e2e=False,  # the headline: never rely on the rail to dedupe (ADR-3)
        finality_window_s=scenario["finality_window_s"],
        institutions=(Institution("901", "Participant 1"),),
        accounts=ACCOUNTS,
        faults=Faults(scenario["lost_request_rate"], scenario["lost_response_rate"]),
        seed=scenario["seed"],
    )
    exchange = Exchange(config, clock)
    rails = {"rtr": RtrEmulatorAdapter(exchange, clock, config.finality_window)}

    conn = db.connect()
    db.init_schema(conn)
    with db.transaction(conn):
        for merchant_id, (institution, account, holder) in MERCHANTS.items():
            ledger.create_merchant(conn, clock, merchant_id, holder)
            service.add_bank_account(
                conn,
                clock,
                merchant_id=merchant_id,
                institution_id=institution,
                account_number=account,
                holder_name=holder,
            )
            if scenario["sales_cents"]:
                ledger.record_sale(conn, clock, merchant_id, scenario["sales_cents"])

    keys_sent = set()
    for n, item in enumerate(scenario["requests"]):
        key = f"key-{n}"
        for _ in range(1 + item["replays"]):
            service.request_payout(
                conn,
                clock,
                rails,
                merchant_id=item["merchant"],
                amount_cents=item["amount_cents"],
                speed="instant",
                idempotency_key=key,
                holdback=HoldbackConfig(),
            )
            service.run_once(conn, clock, rails)
        keys_sent.add((item["merchant"], key))
        clock.advance(seconds=item["wait_s"])
        service.run_once(conn, clock, rails)
        reconcile(conn, clock, rails)

    _assert_invariants(conn, exchange, keys_sent, scenario["sales_cents"])
    conn.close()


def _assert_invariants(conn, exchange, keys_sent, sales_cents) -> None:
    attempts = {
        row["end_to_end_id"]: row["payout_id"]
        for row in conn.execute("SELECT end_to_end_id, payout_id FROM rail_attempt")
    }
    settled_per_payout = Counter(attempts.get(s.end_to_end_id) for s in exchange.settlements)
    payouts = conn.execute("SELECT id, merchant_id, amount_cents, status FROM payout").fetchall()

    # 1. Zero double payouts, and nothing settles that we didn't send.
    assert None not in settled_per_payout, "the rail settled an ID we never sent"
    assert all(n == 1 for n in settled_per_payout.values()), settled_per_payout

    for p in payouts:
        settled = settled_per_payout.get(p["id"], 0)
        # 2. Money left only for paid payouts, exactly once; never for released/declined.
        if p["status"] in ("paid", "reconciled"):
            assert settled == 1, (p["id"], p["status"])
        if p["status"] in ("released", "declined"):
            assert settled == 0, (p["id"], p["status"], "released money that moved")

    # 3. Every ledger transaction sums to zero.
    assert ledger.unbalanced_txns(conn) == []

    # 4. Conservation per merchant: nothing created or lost.
    for merchant_id in {p["merchant_id"] for p in payouts}:
        b = ledger.balances(conn, merchant_id)
        paid_out = sum(
            p["amount_cents"]
            for p in payouts
            if p["merchant_id"] == merchant_id and p["status"] in ("paid", "reconciled")
        )
        assert b["available"] + b["payouts_in_transit"] + paid_out == sales_cents
        assert b["available"] >= 0 and b["payouts_in_transit"] >= 0

    # 5. One payout per key, however many times it was sent.
    assert len(payouts) == len(keys_sent)

    # 6. The ledger and the rail agree on how much money left over RTR.
    paid_on_rail = sum(s.amount_cents for s in exchange.settlements)
    assert ledger.balance(conn, None, "rtr_settlement") <= paid_on_rail
    in_doubt = sum(
        p["amount_cents"] for p in payouts if p["status"] == "paying"
    )  # lost answers: money may have moved, still held in transit
    assert paid_on_rail - ledger.balance(conn, None, "rtr_settlement") <= in_doubt
