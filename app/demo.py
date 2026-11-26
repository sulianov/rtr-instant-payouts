"""`make demo`: instant payouts through every component, printed step by step.

Runs on a simulated clock, so every run prints the same story.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime

from app.clock import SimClock
from app.ledger import ledger
from app.world import DEFAULT_SCENARIO, World, build_world

DEMO_START = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)


def dollars(cents: int) -> str:
    sign = "-" if cents < 0 else ""
    cents = abs(cents)
    return f"{sign}${cents // 100:,}.{cents % 100:02d}"


def run_demo(world: World, out=print, run_id: str = "demo") -> list[str]:
    """Runs the scenario's demo payouts. Returns the payout IDs."""
    payout_ids = []
    for n, item in enumerate(world.scenario.get("demo_payouts", []), start=1):
        merchant_id, amount = item["merchant_id"], int(item["amount_cents"])
        out(f"\n[{n}] {merchant_id} asks for an instant payout of {dollars(amount)}")
        body = world.request_payout(merchant_id, amount, key=f"{run_id}-{n}")
        payout_ids.append(body["id"])
        for check in body["checks"]:
            reason = f" ({check['reason_code']})" if check["reason_code"] else ""
            name = f"{check['layer']:<8} {check['check_name']:<24}"
            out(f"    check  {name} {check['outcome']}{reason}")
        out(f"    status {body['status']}")
        if body["status"] == "declined":
            continue

        world.run_worker()
        attempt = world.conn.execute(
            "SELECT rail, status, reason_code FROM rail_attempt WHERE payout_id = ?",
            (body["id"],),
        ).fetchone()
        status = _status(world, body["id"])
        if attempt:
            code = f" ({attempt['reason_code']})" if attempt["reason_code"] else ""
            out(f"    rail   {attempt['rail']} attempt {attempt['status']}{code}")
        else:
            out("    rail   none: bank not reachable on RTR, no fallback rail yet")
        out(f"    status {status}")

    result = world.reconcile()
    out(f"\nReconciliation: {len(result.reconciled)} reconciled, "
        f"{len(result.breaks_opened)} breaks")  # fmt: skip
    for payout_id in payout_ids:
        out(f"    {payout_id[:11]}…  {_status(world, payout_id)}")

    out("\nLedger")
    for merchant_id in sorted({i["merchant_id"] for i in world.scenario["demo_payouts"]}):
        b = ledger.balances(world.conn, merchant_id)
        out(
            f"    {merchant_id}: available {dollars(b['available'])},"
            f" in transit {dollars(b['payouts_in_transit'])}"
        )
    out(f"    paid out over RTR: {dollars(ledger.balance(world.conn, None, 'rtr_settlement'))}")
    out(f"    settled at the exchange: {len(world.exchange.settlements)} payment(s)")
    balanced = not ledger.unbalanced_txns(world.conn)
    out(f"    every ledger transaction sums to zero: {'yes' if balanced else 'NO'}")
    return payout_ids


def _status(world: World, payout_id: str) -> str:
    row = world.conn.execute("SELECT status FROM payout WHERE id = ?", (payout_id,)).fetchone()
    return row[0]


def main(argv: list[str]) -> int:
    scenario = argv[1] if len(argv) > 1 else DEFAULT_SCENARIO
    world = build_world(SimClock(DEMO_START), scenario)
    print(f"Scenario: {world.scenario.get('name')} — {world.scenario.get('description', '')}")
    run_demo(world)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
