"""HTTP API. Thin: validation and status codes only; the logic is in app.payouts.

Endpoints are `async def` on purpose: they run one at a time on the event
loop, so the single SQLite connection is never used by two requests at once.
"""

from __future__ import annotations

import sqlite3
from typing import Literal

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, StrictInt

from app.clock import Clock
from app.config import HoldbackConfig
from app.payouts import service
from app.rails.base import RailAdapter


class ClearCaseRequest(BaseModel):
    reason: str = Field(min_length=1)


class PayoutRequest(BaseModel):
    # StrictInt: 10.5 or "1000" are rejected, never coerced. Integer cents only.
    amount_cents: StrictInt = Field(gt=0)
    speed: Literal["instant", "standard"] = "instant"


def create_app(
    conn: sqlite3.Connection,
    clock: Clock,
    rails: dict[str, RailAdapter],
    holdback: HoldbackConfig | None = None,
) -> FastAPI:
    app = FastAPI(title="Instant payouts sandbox")
    holdback = holdback or HoldbackConfig()

    @app.post("/merchants/{merchant_id}/payouts", status_code=201)
    async def create_payout(
        merchant_id: str,
        request: PayoutRequest,
        idempotency_key: str | None = Header(default=None),
    ):
        if not idempotency_key:
            raise HTTPException(400, "Idempotency-Key header is required")
        try:
            result = service.request_payout(
                conn,
                clock,
                rails,
                merchant_id=merchant_id,
                amount_cents=request.amount_cents,
                speed=request.speed,
                idempotency_key=idempotency_key,
                holdback=holdback,
            )
        except service.PayoutError as error:
            raise HTTPException(error.status_code, str(error)) from error
        return JSONResponse(result.body, status_code=result.status_code)

    @app.get("/ops/cases")
    async def list_ops_cases():
        return service.open_ops_cases(conn)

    @app.post("/ops/cases/{case_id}/clear")
    async def clear_ops_case(case_id: int, request: ClearCaseRequest):
        # Sandbox: no auth. A real ops action would need an authenticated,
        # audited operator.
        try:
            return service.clear_ops_case(conn, clock, case_id, request.reason)
        except service.PayoutError as error:
            raise HTTPException(error.status_code, str(error)) from error

    @app.get("/payouts/{payout_id}")
    async def read_payout(payout_id: str):
        payout = service.get_payout(conn, payout_id)
        if payout is None:
            raise HTTPException(404, f"no payout {payout_id}")
        return payout

    return app
