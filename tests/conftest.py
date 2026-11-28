import os
from datetime import UTC, datetime

import pytest
from hypothesis import settings

from app import db
from app.clock import SimClock

# How many random runs each property test gets. `make test` uses "default";
# `make soak` sets HYPOTHESIS_PROFILE=soak for the headline 10,000 runs of the
# invariant test. A test's own @settings can still lower its count.
settings.register_profile("default", max_examples=200)
settings.register_profile("soak", max_examples=10_000, print_blob=True)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "default"))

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
