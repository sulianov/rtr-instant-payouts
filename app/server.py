"""The web app: payout API + ops dashboard on one seeded sandbox.

Local (`make dashboard`) and hosted run this same code; configuration comes
from environment variables only:
  SCENARIO  scenario file (default scenarios/happy-path.yaml)
  DB_PATH   SQLite path (default :memory:, so every start is a clean demo)

Run with: uvicorn --factory app.server:build_app
"""

from __future__ import annotations

import os

from fastapi import FastAPI

from app.clock import SystemClock
from app.dashboard.routes import add_dashboard
from app.demo import run_demo
from app.main import create_app
from app.world import DEFAULT_SCENARIO, build_world


def build_app() -> FastAPI:
    world = build_world(
        SystemClock(),
        os.environ.get("SCENARIO", DEFAULT_SCENARIO),
        os.environ.get("DB_PATH", ":memory:"),
    )
    run_demo(world, out=lambda *_: None, run_id="startup")  # so the page opens with data
    app = create_app(world.conn, world.clock, world.rails, world.holdback)
    add_dashboard(app, world, run_demo)
    return app
