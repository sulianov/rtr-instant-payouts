"""The web app: payout API + ops dashboard on one seeded sandbox.

Local (`make dashboard`) and hosted run this same code; configuration comes
from environment variables only:
  SCENARIO        scenario file for the live sandbox (default scenarios/happy-path.yaml)
  DB_PATH         SQLite path (default :memory:, so every start is a clean demo)
  POSTS_PER_MIN   POST requests allowed per client IP per minute (default 30)

Run with: uvicorn --factory app.server:build_app
"""

from __future__ import annotations

import os
from datetime import timedelta

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

from app.clock import SystemClock
from app.dashboard.routes import add_dashboard
from app.demo import run_demo
from app.main import create_app
from app.ratelimit import RateLimiter
from app.world import DEFAULT_SCENARIO, build_world


def build_app() -> FastAPI:
    world = build_world(
        SystemClock(),
        os.environ.get("SCENARIO", DEFAULT_SCENARIO),
        os.environ.get("DB_PATH", ":memory:"),
    )
    run_demo(world, out=lambda *_: None, run_id="startup")  # so the page opens with data
    app = create_app(world.conn, world.clock, world.rails, world.holdback)
    add_dashboard(app, world)

    # Public and without auth: cap what one address can do. Every write is a POST.
    limiter = RateLimiter(
        world.clock, int(os.environ.get("POSTS_PER_MIN", "30")), timedelta(minutes=1)
    )

    @app.middleware("http")
    async def limit_posts(request: Request, call_next):
        if request.method == "POST" and not limiter.allow(client_ip(request)):
            return JSONResponse(
                {"detail": "Too many requests from your address. Try again in a minute."},
                status_code=429,
            )
        return await call_next(request)

    @app.get("/healthz")
    async def healthz():
        return {"ok": True}

    return app


def client_ip(request: Request) -> str:
    # Fly's proxy puts the visitor's address in this header.
    return request.headers.get("fly-client-ip") or (
        request.client.host if request.client else "unknown"
    )
