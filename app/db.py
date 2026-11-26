"""SQLite access: plain sqlite3 and hand-written SQL, no ORM.

Transactions are explicit. Code that moves money wraps its reads and writes
in one `with transaction(conn):` block, so "check eligibility and hold the
funds" is visibly a single atomic step.
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def connect(path: str | Path = ":memory:") -> sqlite3.Connection:
    """Open a connection. Defaults to an in-memory database (used by tests)."""
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    # isolation_level=None: sqlite3 never opens transactions on its own;
    # every transaction is started explicitly by `transaction()`.
    # check_same_thread=False: the API serves requests on one event-loop
    # thread, which isn't the thread that opened the connection.
    conn = sqlite3.connect(path, isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA_PATH.read_text())


@contextmanager
def transaction(conn: sqlite3.Connection) -> Iterator[sqlite3.Connection]:
    """One atomic unit of work. Commits on success, rolls back on any error.

    BEGIN IMMEDIATE takes the write lock up front, so two payouts for the
    same merchant can't both read the same balance, both pass the
    eligibility check, and both hold the funds.
    """
    conn.execute("BEGIN IMMEDIATE")
    try:
        yield conn
    except BaseException:
        conn.execute("ROLLBACK")
        raise
    else:
        conn.execute("COMMIT")
