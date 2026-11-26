from datetime import UTC, datetime, timedelta, timezone

import pytest
from hypothesis import given
from hypothesis import strategies as st

from app.clock import SimClock, SystemClock, to_iso
from tests.conftest import SIM_START


def test_sim_clock_stands_still_until_advanced(clock):
    assert clock.now() == SIM_START
    assert clock.now() == SIM_START


def test_sim_clock_advances_by_keyword_or_timedelta(clock):
    clock.advance(seconds=30)
    assert clock.now() == SIM_START + timedelta(seconds=30)
    clock.advance(timedelta(days=60))
    assert clock.now() == SIM_START + timedelta(days=60, seconds=30)


def test_sim_clock_never_goes_backward(clock):
    with pytest.raises(ValueError):
        clock.advance(seconds=-1)
    assert clock.now() == SIM_START


def test_clocks_refuse_naive_or_non_utc_times():
    with pytest.raises(ValueError):
        SimClock(datetime(2026, 11, 25, 14, 0))
    with pytest.raises(ValueError):
        SimClock(datetime(2026, 11, 25, 9, 0, tzinfo=timezone(timedelta(hours=-5))))


def test_system_clock_returns_aware_utc():
    now = SystemClock().now()
    assert now.tzinfo is not None
    assert now.utcoffset() == timedelta(0)


def test_to_iso_uses_utc_z_suffix_and_fixed_width():
    assert to_iso(datetime(2026, 11, 25, 14, 3, tzinfo=UTC)) == "2026-11-25T14:03:00.000Z"
    later = datetime(2026, 11, 25, 14, 3, 0, 500_000, tzinfo=UTC)
    assert to_iso(later) == "2026-11-25T14:03:00.500Z"
    assert to_iso(later) > to_iso(datetime(2026, 11, 25, 14, 3, tzinfo=UTC))


@given(steps=st.lists(st.integers(min_value=0, max_value=10**7), max_size=50))
def test_sim_clock_is_monotonic_and_exact(steps):
    clock = SimClock(SIM_START)
    previous = clock.now()
    for seconds in steps:
        clock.advance(seconds=seconds)
        assert clock.now() >= previous
        previous = clock.now()
    assert clock.now() == SIM_START + timedelta(seconds=sum(steps))
