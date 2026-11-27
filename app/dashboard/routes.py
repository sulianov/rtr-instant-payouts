"""Ops dashboard: one HTML page plus the JSON it reads.

Read-only except the demo button. The numbers come straight from the tables
(payout, rail_attempt, check_result, recon_break, ledger), never from a cache.
"""

from __future__ import annotations

from pathlib import Path

from fastapi import FastAPI
from fastapi.responses import HTMLResponse

from app.ledger import ledger
from app.recon.match import open_breaks
from app.world import World

PAGE = Path(__file__).with_name("index.html")


def summary(world: World) -> dict:
    conn = world.conn

    def counts(sql: str) -> dict[str, int]:
        return {row[0]: row[1] for row in conn.execute(sql)}

    recent = conn.execute(
        "SELECT p.id, p.merchant_id, p.amount_cents, p.status, p.created_at,"
        " (SELECT a.rail FROM rail_attempt a WHERE a.payout_id = p.id"
        "  ORDER BY a.created_at DESC LIMIT 1) AS rail"
        " FROM payout p ORDER BY p.created_at DESC, p.rowid DESC LIMIT 20"
    ).fetchall()
    institutions = world.exchange.config.institutions
    return {
        "payouts_by_status": counts("SELECT status, count(*) FROM payout GROUP BY status"),
        "attempts_by_status": counts("SELECT status, count(*) FROM rail_attempt GROUP BY status"),
        "failed_checks_by_reason": counts(
            "SELECT reason_code, count(*) FROM check_result WHERE outcome = 'fail'"
            " GROUP BY reason_code"
        ),
        "open_breaks": open_breaks(conn),
        "open_ops_cases": conn.execute(
            "SELECT count(*) FROM ops_case WHERE cleared_at IS NULL"
        ).fetchone()[0],
        "recent_payouts": [dict(row) for row in recent],
        "paid_out_cents": ledger.balance(conn, None, "rtr_settlement"),
        "paid_out_eft_cents": ledger.balance(conn, None, "eft_settlement"),
        "instant_fell_back_to_eft": conn.execute(
            "SELECT count(*) FROM payout WHERE fallback_reason IS NOT NULL"
        ).fetchone()[0],
        "ledger_balanced": not ledger.unbalanced_txns(conn),
        "rtr_reachable": sum(world.exchange.is_reachable(i.id) for i in institutions),
        "rtr_participants": len(institutions),
        "now": world.clock.now().isoformat(),
    }


def add_dashboard(app: FastAPI, world: World, run_demo) -> None:
    runs = {"count": 0}

    @app.get("/", response_class=HTMLResponse)
    async def page():
        return PAGE.read_text()

    @app.get("/api/summary")
    async def api_summary():
        return summary(world)

    @app.post("/api/demo/run")
    async def api_demo_run():
        # Thin path: no cap or rate limit yet; both arrive before the first deploy.
        runs["count"] += 1
        payout_ids = run_demo(world, out=lambda *_: None, run_id=f"button-{runs['count']}")
        return {"payouts": payout_ids}
