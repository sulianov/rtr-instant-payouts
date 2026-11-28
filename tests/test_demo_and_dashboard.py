import pytest
from fastapi.testclient import TestClient

from app.clock import SimClock
from app.dashboard.routes import add_dashboard
from app.demo import DEMO_START, _scenario_path, run_demo
from app.main import create_app
from app.payouts import service
from app.rails.rtr_emulator import iso20022 as iso
from app.world import SCENARIOS, build_world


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


def test_dashboard_page_and_live_summary(clock):
    world = build_world(clock)
    run_demo(world, out=lambda *_: None)
    app = create_app(world.conn, world.clock, world.rails, world.holdback)
    add_dashboard(app, world)
    client = TestClient(app)

    assert "Instant payouts sandbox" in client.get("/").text
    summary = client.get("/api/summary").json()
    assert summary["payouts_by_status"] == {"reconciled": 3, "declined": 1}
    assert summary["open_ops_cases"] == 0
    assert summary["paid_out_cents"] == 125_000
    assert summary["paid_out_eft_cents"] == 10_000
    assert summary["instant_fell_back_to_eft"] == 0
    assert summary["ledger_balanced"] is True
    assert summary["open_breaks"] == []
    assert (summary["rtr_reachable"], summary["rtr_participants"]) == (8, 14)


def test_dashboard_runs_a_scenario_on_a_fresh_simulated_world(clock):
    world = build_world(clock)
    app = create_app(world.conn, world.clock, world.rails, world.holdback)
    add_dashboard(app, world)
    client = TestClient(app)

    names = [s["name"] for s in client.get("/api/scenarios").json()]
    assert names == ["happy-path", "lost-answers"]

    body = client.post("/api/scenarios/lost-answers/run").json()
    assert body["summary"]["payouts_by_status"] == {
        "reconciled": 3, "released": 1, "declined": 1,
    }  # fmt: skip
    assert body["summary"]["instant_fell_back_to_eft"] == 1
    assert body["summary"]["open_ops_cases"] == 1
    assert body["summary"]["ledger_balanced"] is True
    assert "       +30s  rtr  status inquiry: found, it settled" in body["story"]
    # The run is its own world: the live sandbox is untouched.
    assert client.get("/api/summary").json()["payouts_by_status"] == {}

    assert client.post("/api/scenarios/no-such/run").status_code == 404
    assert client.post("/api/scenarios/..%2Fhappy-path/run").status_code == 404


def test_lost_answers_scenario_pays_once_and_never_resends():
    world = build_world(SimClock(DEMO_START), SCENARIOS / "lost-answers.yaml")
    lines = []
    payout_ids = run_demo(world, out=lines.append)
    # m1: answer lost, the inquiry finds it settled. m2: stuck, "not found"
    # inside the window, then settled. m3: lost, dead once the window closed,
    # paid by EFT. m4: fraud reject, released; its retry is declined.
    assert statuses(world, payout_ids) == [
        "reconciled", "reconciled", "reconciled", "released", "declined",
    ]  # fmt: skip
    assert len(world.exchange.settlements) == 2  # m1 and m2, once each
    assert len(world.eft_bank.settlements) == 1  # m3
    sends = [
        message.end_to_end_id
        for message in map(iso.parse, world.exchange.received)
        if isinstance(message, iso.CreditTransferMsg)
    ]
    assert len(sends) == len(set(sends)) == 4  # one pacs.008 each, never resent
    assert [c["kind"] for c in service.open_ops_cases(world.conn)] == ["fraud_reject"]
    assert "       +30s  rtr  status inquiry: found, it settled" in lines
    assert "     +5m00s  rtr  finality window closed: the attempt is dead" in lines
    assert "    every ledger transaction sums to zero: yes" in lines


def test_scenarios_are_found_by_name_or_path():
    assert _scenario_path("lost-answers") == SCENARIOS / "lost-answers.yaml"
    assert _scenario_path(str(SCENARIOS / "happy-path.yaml")).name == "happy-path.yaml"
    with pytest.raises(SystemExit, match="Known scenarios: happy-path, lost-answers"):
        _scenario_path("no-such-scenario")
