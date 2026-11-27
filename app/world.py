"""Builds a running sandbox from a scenario file: database, rails, seed data.

`make demo`, the dashboard and the hosted app all start here, so they run the
same code; only configuration differs (scenario file, clock, database path).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass
from pathlib import Path

import yaml

from app import db
from app.clock import Clock
from app.config import HoldbackConfig, ReconConfig
from app.ledger import ledger
from app.payouts import service
from app.rails.base import RailAdapter
from app.rails.eft_batch.adapter import EftBatchAdapter
from app.rails.eft_batch.bank import EftBank, EftConfig
from app.rails.rtr_emulator.adapter import RtrEmulatorAdapter
from app.rails.rtr_emulator.config import EmulatorConfig
from app.rails.rtr_emulator.exchange import Exchange
from app.recon.match import reconcile

SCENARIOS = Path(__file__).resolve().parent.parent / "scenarios"
DEFAULT_SCENARIO = SCENARIOS / "happy-path.yaml"


@dataclass
class World:
    conn: sqlite3.Connection
    clock: Clock
    exchange: Exchange
    eft_bank: EftBank
    rails: dict[str, RailAdapter]
    scenario: dict
    holdback: HoldbackConfig
    recon: ReconConfig

    def request_payout(
        self, merchant_id: str, amount_cents: int, key: str, speed: str = "instant"
    ) -> dict:
        return service.request_payout(
            self.conn,
            self.clock,
            self.rails,
            merchant_id=merchant_id,
            amount_cents=amount_cents,
            speed=speed,
            idempotency_key=key,
            holdback=self.holdback,
        ).body

    def run_worker(self) -> int:
        return service.run_once(self.conn, self.clock, self.rails)

    def reconcile(self):
        return reconcile(self.conn, self.clock, self.rails, self.recon)


def build_world(
    clock: Clock, scenario_path: str | Path = DEFAULT_SCENARIO, db_path: str = ":memory:"
) -> World:
    scenario = yaml.safe_load(Path(scenario_path).read_text()) or {}
    emulator = EmulatorConfig.from_dict(scenario.get("emulator", {}))
    exchange = Exchange(emulator, clock)
    # The finality window reaches the adapter as rail config, not from the exchange.
    eft_bank = EftBank(EftConfig.from_dict(scenario.get("eft")), clock)
    rails: dict[str, RailAdapter] = {
        "rtr": RtrEmulatorAdapter(exchange, clock, emulator.finality_window),
        "eft": EftBatchAdapter(eft_bank, clock),
    }

    conn = db.connect(db_path)
    db.init_schema(conn)
    seed_merchants(conn, clock, scenario.get("merchants", []))
    return World(conn, clock, exchange, eft_bank, rails, scenario, HoldbackConfig(), ReconConfig())


def seed_merchants(conn: sqlite3.Connection, clock: Clock, merchants: list[dict]) -> None:
    with db.transaction(conn):
        for m in merchants:
            if conn.execute("SELECT 1 FROM merchant WHERE id = ?", (m["id"],)).fetchone():
                continue  # already seeded (a file database that survived a restart)
            ledger.create_merchant(conn, clock, m["id"], m["name"])
            account = m["bank_account"]
            service.add_bank_account(
                conn,
                clock,
                merchant_id=m["id"],
                institution_id=str(account["institution_id"]),
                account_number=str(account["number"]),
                holder_name=account["holder_name"],
            )
            if m.get("sales_cents"):
                ledger.record_sale(conn, clock, m["id"], int(m["sales_cents"]))
