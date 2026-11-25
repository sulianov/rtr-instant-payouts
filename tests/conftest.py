from datetime import UTC, datetime

import pytest

from app import db
from app.clock import SimClock

# A fixed, known start time for every test: a Wednesday, a business day.
SIM_START = datetime(2026, 11, 25, 14, 0, tzinfo=UTC)


@pytest.fixture
def clock() -> SimClock:
    return SimClock(SIM_START)


@pytest.fixture
def conn():
    connection = db.connect()
    db.init_schema(connection)
    yield connection
    connection.close()
