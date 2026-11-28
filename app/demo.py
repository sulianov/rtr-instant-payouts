"""`make demo`: payouts through every component, printed step by step.

Runs on a simulated clock, so every run prints the same story. EFT payouts
wait for the business-day cutoff and settle days later; on a simulated clock
the demo moves time forward to show both. On the real clock (the hosted app)
they wait for the real cutoff.
"""

from __future__ import annotations

import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.clock import SimClock
from app.ledger import ledger
from app.payouts import service
from app.rails.rtr_emulator import iso20022 as iso
from app.world import DEFAULT_SCENARIO, SCENARIOS, World, build_world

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
        _wait_for_answers(world, body["id"])
        _print_timeline(world, body["id"], out)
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

    _print_ops_cases(world, out)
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


def _wait_for_answers(world: World, payout_id: str) -> None:
    """After a timeout, move a simulated clock to each status inquiry the
    worker has booked, until the attempt is decided (ADR-3)."""
    advance = getattr(world.clock, "advance", None)
    if not advance:
        return  # on the real clock, the worker loop does this in real time
    for _ in range(100):
        due = world.conn.execute(
            "SELECT MIN(next_inquiry_at) FROM rail_attempt WHERE payout_id = ?"
            " AND status IN ('timed_out', 'inquiry')",
            (payout_id,),
        ).fetchone()[0]
        if due is None:
            return
        wait = datetime.fromisoformat(due) - world.clock.now()
        if wait > timedelta(0):
            advance(wait)
        world.run_worker()


_ATTEMPT_EVENTS = {
    "timed_out": "no answer: timed out. Never resend; ask first",
    "not_found_past_finality_window": "finality window closed: the attempt is dead",
    "inquiry_budget_spent": "inquiry budget spent: nobody can prove where the money is",
}


def _print_timeline(world: World, payout_id: str, out) -> None:
    """What happened after a timeout, second by second. Prints nothing for
    payouts that got an answer straight away."""
    conn = world.conn
    attempts = {
        row["id"]: row["rail"]
        for row in conn.execute(
            "SELECT id, rail FROM rail_attempt WHERE payout_id = ? AND timed_out_at IS NOT NULL",
            (payout_id,),
        )
    }
    if not attempts:
        return
    marks = ",".join("?" * len(attempts))
    events = []
    for row in conn.execute(
        f"SELECT entity_id, to_status, reason, at FROM state_event WHERE entity = 'rail_attempt'"
        f" AND entity_id IN ({marks}) AND to_status IN ('timed_out', 'not_found')",
        list(attempts),
    ):
        text = _ATTEMPT_EVENTS[row["reason"] if row["to_status"] == "not_found" else "timed_out"]
        events.append((row["at"], 1, attempts[row["entity_id"]], text))
    for row in conn.execute(
        f"SELECT rail_attempt_id, outcome, reason_code, at FROM check_result"
        f" WHERE check_name = 'status_inquiry' AND rail_attempt_id IN ({marks})",
        list(attempts),
    ):
        if row["outcome"] == "pass":
            answer = "found, it settled"
        elif row["outcome"] == "fail":
            answer = f"found, it was rejected ({row['reason_code']})"
        elif row["reason_code"] == iso.NOT_FOUND:
            answer = "not found"
        else:
            answer = "no answer"
        events.append((row["at"], 0, attempts[row["rail_attempt_id"]], f"status inquiry: {answer}"))
    for row in conn.execute(
        "SELECT to_status, at FROM state_event WHERE entity = 'payout' AND entity_id = ?"
        " AND to_status = 'in_review'",
        (payout_id,),
    ):
        events.append((row["at"], 2, "ops", "payout goes to in_review: a human decides"))

    start = datetime.fromisoformat(
        conn.execute("SELECT created_at FROM payout WHERE id = ?", (payout_id,)).fetchone()[0]
    )
    # Same moment: the inquiry first, then what it led to.
    for at, _, rail, text in sorted(events, key=lambda e: (e[0], e[1])):
        out(f"    {_elapsed(datetime.fromisoformat(at) - start):>7}  {rail:<4} {text}")


def _elapsed(delta: timedelta) -> str:
    seconds = int(delta.total_seconds())
    minutes, seconds = divmod(seconds, 60)
    return f"+{minutes}m{seconds:02d}s" if minutes else f"+{seconds}s"


def _print_ops_cases(world: World, out) -> None:
    cases = service.open_ops_cases(world.conn)
    if not cases:
        return
    out("\nOpen ops cases")
    for case in cases:
        out(f"    #{case['id']} {case['kind']} for {case['merchant_id']}")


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
    if payout["status"] in ("funds_held", "paying") and _waiting_for_eft(world, [payout_id]):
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
    scenario = _scenario_path(argv[1]) if len(argv) > 1 else DEFAULT_SCENARIO
    world = build_world(SimClock(DEMO_START), scenario)
    print(f"Scenario: {world.scenario.get('name')} — {world.scenario.get('description', '')}")
    run_demo(world)
    return 0


def _scenario_path(name: str) -> Path:
    """A scenario by name (`lost-answers`) or by path."""
    path = Path(name)
    if path.is_file():
        return path
    path = SCENARIOS / f"{name}.yaml"
    if not path.is_file():
        known = ", ".join(sorted(p.stem for p in SCENARIOS.glob("*.yaml")))
        raise SystemExit(f"No scenario named {name!r}. Known scenarios: {known}")
    return path


if __name__ == "__main__":
    sys.exit(main(sys.argv))
