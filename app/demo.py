"""`make demo`: payouts through every component, printed step by step.

Runs on a simulated clock, so every run prints the same story. EFT payouts
wait for the business-day cutoff and settle days later; on a simulated clock
the demo moves time forward to show both. On the real clock (the hosted app)
they wait for the real cutoff.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta

from app.clock import SimClock
from app.ledger import ledger
from app.payouts import service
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
        speed = item.get("speed", "instant")
        out(f"\n[{n}] {merchant_id} asks for a{'n' if speed == 'instant' else ''} {speed}"
            f" payout of {dollars(amount)}")  # fmt: skip
        body = world.request_payout(merchant_id, amount, key=f"{run_id}-{n}", speed=speed)
        payout_ids.append(body["id"])
        for check in body["checks"]:
            reason = f" ({check['reason_code']})" if check["reason_code"] else ""
            name = f"{check['layer']:<8} {check['check_name']:<24}"
            out(f"    check  {name} {check['outcome']}{reason}")
        out(f"    status {body['status']}")
        if body["status"] == "declined":
            continue

        world.run_worker()
        _print_attempts(world, body["id"], out)

    waiting = _waiting_for_eft(world, payout_ids)
    advance = getattr(world.clock, "advance", None)  # only a simulated clock moves
    if waiting and advance:
        cutoff = world.rails["eft"].accepts_at(world.clock.now())
        advance(cutoff - world.clock.now())
        out(f"\n{cutoff:%a %b %d %H:%M} UTC: the EFT batch file goes out")
        world.run_worker()
        for payout_id in waiting:
            _print_attempts(world, payout_id, out)

    _print_reconciliation(world, payout_ids, out)
    if waiting and advance:
        settles_by = max(
            datetime.fromisoformat(world.conn.execute(
                "SELECT settles_by FROM rail_attempt WHERE payout_id = ? AND rail = 'eft'",
                (payout_id,),
            ).fetchone()[0])
            for payout_id in waiting
        )  # fmt: skip
        advance(settles_by - world.clock.now())
        last_day = settles_by - timedelta(microseconds=1)
        out(f"\nEnd of {last_day:%a %b %d}: the last EFT settlement day is over")
        _print_reconciliation(world, payout_ids, out)

    out("\nLedger")
    for merchant_id in sorted({i["merchant_id"] for i in world.scenario["demo_payouts"]}):
        b = ledger.balances(world.conn, merchant_id)
        out(
            f"    {merchant_id}: available {dollars(b['available'])},"
            f" in transit {dollars(b['payouts_in_transit'])}"
        )
    out(f"    paid out over RTR: {dollars(ledger.balance(world.conn, None, 'rtr_settlement'))}")
    out(f"    paid out over EFT: {dollars(ledger.balance(world.conn, None, 'eft_settlement'))}")
    out(f"    settled at the exchange: {len(world.exchange.settlements)} payment(s)")
    out(f"    settled over EFT: {len(world.eft_bank.settlements)} payment(s)")
    balanced = not ledger.unbalanced_txns(world.conn)
    out(f"    every ledger transaction sums to zero: {'yes' if balanced else 'NO'}")
    return payout_ids


def _print_attempts(world: World, payout_id: str, out) -> None:
    attempts = world.conn.execute(
        "SELECT rail, status, reason_code FROM rail_attempt WHERE payout_id = ?"
        " ORDER BY created_at, rowid",
        (payout_id,),
    ).fetchall()
    for attempt in attempts:
        code = f" ({attempt['reason_code']})" if attempt["reason_code"] else ""
        out(f"    rail   {attempt['rail']} attempt {attempt['status']}{code}")
    payout = service.get_payout(world.conn, payout_id)
    if payout.get("fallback_reason"):
        out(f"    note   on EFT instead of RTR: {payout['fallback_reason']}")
    if payout.get("arrives_by"):
        out(f"    note   arrives by {payout['arrives_by']}")
    if not attempts and payout["status"] in ("funds_held", "paying"):
        cutoff = world.rails["eft"].accepts_at(world.clock.now())
        out(f"    rail   eft: waits for the batch cutoff, {cutoff:%a %b %d %H:%M} UTC")
    out(f"    status {payout['status']}")


def _waiting_for_eft(world: World, payout_ids: list[str]) -> list[str]:
    return [
        p
        for p in payout_ids
        if world.conn.execute(
            "SELECT 1 FROM outbox WHERE payout_id = ? AND done_at IS NULL AND rail = 'eft'", (p,)
        ).fetchone()
    ]


def _print_reconciliation(world: World, payout_ids: list[str], out) -> None:
    result = world.reconcile()
    out(f"\nReconciliation: {len(result.reconciled)} reconciled, "
        f"{len(result.breaks_opened)} breaks")  # fmt: skip
    for payout_id in payout_ids:
        out(f"    {payout_id[:11]}…  {_status(world, payout_id)}")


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
