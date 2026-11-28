"""Ops dashboard: one HTML page plus the JSON it reads.

Two views. "Live" reads the running sandbox on the real clock (the one the
payout API at /docs writes to). A scenario run builds a fresh world from a
file in `scenarios/` on a simulated clock, plays the whole story (minutes of
status inquiries, days of EFT settlement) and returns its summary and printed
story, the same output as `make scenario`. Nothing is stored between runs, so
each visitor sees their own run.

The numbers come straight from the tables (payout, rail_attempt,
check_result, recon_break, ledger), never from a cache.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

import yaml
from fastapi import FastAPI, HTTPException
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse

from app.clock import SimClock
from app.demo import DEMO_START, run_demo
from app.ledger import ledger
from app.payouts import service
from app.recon.match import open_breaks
from app.world import SCENARIOS, World, build_world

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
        "open_ops_cases": len(cases := service.open_ops_cases(conn)),
        "ops_cases": cases,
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


def scenarios() -> list[dict]:
    """Only the scenario files in the repo can run: their size is fixed."""
    found = []
    for path in sorted(SCENARIOS.glob("*.yaml")):
        document = yaml.safe_load(path.read_text()) or {}
        found.append({"name": path.stem, "description": document.get("description", "")})
    return found


def run_scenario(name: str) -> dict:
    """A fresh world on a simulated clock, played to the end. Runs in one
    thread from start to finish, so its SQLite connection never changes thread."""
    path = SCENARIOS / f"{name}.yaml"
    world = build_world(SimClock(DEMO_START), path)
    story = [f"Scenario: {world.scenario.get('name')} — {world.scenario.get('description', '')}"]
    run_demo(world, out=story.append, run_id=f"scenario-{name}")
    return {"scenario": name, "story": story, "summary": summary(world)}


def add_dashboard(app: FastAPI, world: World) -> None:
    one_run_at_a_time = asyncio.Lock()

    @app.get("/", response_class=HTMLResponse)
    async def page():
        return PAGE.read_text()

    @app.get("/api/summary")
    async def api_summary():
        return summary(world)

    @app.get("/api/scenarios")
    async def api_scenarios():
        return scenarios()

    @app.post("/api/scenarios/{name}/run")
    async def api_run_scenario(name: str):
        if name not in {s["name"] for s in scenarios()}:
            raise HTTPException(404, f"No scenario named {name!r}")
        if one_run_at_a_time.locked():
            raise HTTPException(429, "Another scenario is running. Try again in a moment.")
        async with one_run_at_a_time:
            return await run_in_threadpool(run_scenario, name)
