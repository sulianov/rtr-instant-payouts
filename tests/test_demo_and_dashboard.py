from fastapi.testclient import TestClient

from app.dashboard.routes import add_dashboard
from app.demo import run_demo
from app.main import create_app
from app.world import build_world


def statuses(world, payout_ids):
    return [
        world.conn.execute("SELECT status FROM payout WHERE id = ?", (p,)).fetchone()[0]
        for p in payout_ids
    ]


def test_demo_runs_payouts_through_every_component(clock):
    world = build_world(clock)
    lines = []
    payout_ids = run_demo(world, out=lines.append)
    # m1 and m2 bank on RTR. m3's bank isn't live yet, so the payee check is
    # unavailable, and on a new bank account that declines instant (ADR-5).
    # m3 then takes a standard payout: EFT at the cutoff, settled days later.
    assert statuses(world, payout_ids) == ["reconciled", "reconciled", "declined", "reconciled"]
    assert len(world.exchange.settlements) == 2
    assert len(world.eft_bank.settlements) == 1
    assert "    note   arrives by 2026-11-30" in lines
    assert "    every ledger transaction sums to zero: yes" in lines


def test_dashboard_page_and_summary(clock):
    world = build_world(clock)
    app = create_app(world.conn, world.clock, world.rails, world.holdback)
    add_dashboard(app, world, run_demo)
    client = TestClient(app)

    assert "Instant payouts sandbox" in client.get("/").text
    assert client.post("/api/demo/run").status_code == 200
    summary = client.get("/api/summary").json()
    assert summary["payouts_by_status"] == {"reconciled": 3, "declined": 1}
    assert summary["open_ops_cases"] == 0
    assert summary["paid_out_cents"] == 125_000
    assert summary["paid_out_eft_cents"] == 10_000
    assert summary["instant_fell_back_to_eft"] == 0
    assert summary["ledger_balanced"] is True
    assert summary["open_breaks"] == []
    assert (summary["rtr_reachable"], summary["rtr_participants"]) == (8, 14)

    # A second run uses new keys, so it creates new payouts rather than replaying.
    client.post("/api/demo/run")
    assert sum(client.get("/api/summary").json()["payouts_by_status"].values()) == 8
