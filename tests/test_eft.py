from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path

import pytest

from app.business_days import BusinessCalendar
from app.clock import SimClock
from app.rails.base import CreditTransfer, InquiryStatus, PayeeMatch, SubmitStatus
from app.rails.eft_batch.adapter import EftBatchAdapter
from app.rails.eft_batch.bank import EftBank, EftConfig
from app.world import build_world

SCENARIOS = Path(__file__).resolve().parent.parent / "scenarios"
CALENDAR = BusinessCalendar(holidays=frozenset({date(2026, 12, 25), date(2026, 12, 28)}))


def utc(*args):
    return datetime(*args, tzinfo=UTC)


# --- Business days -------------------------------------------------------------


def test_weekends_and_holidays_are_not_business_days():
    assert CALENDAR.is_business_day(date(2026, 11, 25))  # Wednesday
    assert not CALENDAR.is_business_day(date(2026, 11, 28))  # Saturday
    assert not CALENDAR.is_business_day(date(2026, 12, 25))  # holiday


@pytest.mark.parametrize(
    ("at", "cutoff"),
    [
        (utc(2026, 11, 25, 14, 0), utc(2026, 11, 25, 21, 0)),  # same day
        (utc(2026, 11, 25, 21, 0), utc(2026, 11, 25, 21, 0)),  # exactly at the cutoff
        (utc(2026, 11, 25, 21, 1), utc(2026, 11, 26, 21, 0)),  # missed it: tomorrow
        (utc(2026, 11, 27, 22, 0), utc(2026, 11, 30, 21, 0)),  # Friday night → Monday
        (utc(2026, 12, 24, 22, 0), utc(2026, 12, 29, 21, 0)),  # past two holidays
    ],
)
def test_next_cutoff(at, cutoff):
    assert CALENDAR.next_cutoff(at) == cutoff


def test_add_business_days_skips_weekends_and_holidays():
    assert CALENDAR.add_business_days(date(2026, 11, 25), 3) == date(2026, 11, 30)
    assert CALENDAR.add_business_days(date(2026, 12, 24), 1) == date(2026, 12, 29)
    assert CALENDAR.add_business_days(date(2026, 11, 25), 0) == date(2026, 11, 25)


def test_calendar_from_scenario_settings():
    calendar = BusinessCalendar.from_dict({"cutoff_utc": "20:30", "holidays": ["2026-12-25"]})
    assert calendar.cutoff == time(20, 30)
    assert date(2026, 12, 25) in calendar.holidays
    with pytest.raises(ValueError, match="holiday"):
        BusinessCalendar.from_dict({"holiday": []})


def test_happy_path_scenario_has_an_eft_calendar():
    world = build_world(SimClock(utc(2026, 11, 25, 14, 0)), SCENARIOS / "happy-path.yaml")
    assert date(2026, 12, 25) in world.eft_bank.config.calendar.holidays


# --- The EFT bank and adapter ------------------------------------------------------


def build(clock, **settings):
    bank = EftBank(EftConfig(calendar=CALENDAR, **settings), clock)
    return bank, EftBatchAdapter(bank, clock)


def transfer(e2e="e-1"):
    return CreditTransfer(e2e, 5_000, "Prairie Tea House", "951", "2000001")


def test_eft_takes_payments_only_at_the_cutoff():
    clock = SimClock(utc(2026, 11, 25, 14, 0))
    _, eft = build(clock)
    assert eft.accepts_at(clock.now()) == utc(2026, 11, 25, 21, 0)
    assert eft.is_reachable("anything")
    assert eft.confirm_payee("951", "2000001", "X").result is PayeeMatch.UNAVAILABLE


def test_eft_settles_inside_its_promise_and_not_before():
    clock = SimClock(utc(2026, 11, 25, 21, 0))
    bank, eft = build(clock, seed=3)
    assert eft.submit_credit_transfer(transfer()).status is SubmitStatus.ACCEPTED
    settles_by = eft.settles_by(clock.now())
    assert settles_by == utc(2026, 12, 1, 0, 0)  # end of Mon Nov 30: 3 business days
    assert eft.settlement_report(clock.now()) == []  # accepted is not settled
    clock.advance(settles_by - clock.now())
    [line] = eft.settlement_report(clock.now())
    assert line.end_to_end_id == "e-1" and line.settled_at < settles_by
    assert len(bank.settlements) == 1


def test_eft_settlement_days_are_spread_and_repeatable():
    def run():
        clock = SimClock(utc(2026, 11, 25, 21, 0))
        bank, eft = build(clock, seed=5)
        for n in range(30):
            eft.submit_credit_transfer(transfer(f"e-{n}"))
        return [item.settles_at.date() for item in bank.items]

    days = run()
    assert days == run()
    assert set(days) == {date(2026, 11, 26), date(2026, 11, 27), date(2026, 11, 30)}


def test_eft_has_no_dedup_a_resend_settles_twice():
    clock = SimClock(utc(2026, 11, 25, 21, 0))
    bank, eft = build(clock)
    eft.submit_credit_transfer(transfer())
    eft.submit_credit_transfer(transfer())
    clock.advance(timedelta(days=10))
    assert len(bank.settlements) == 2


def test_eft_inquiry_knows_what_it_accepted():
    clock = SimClock(utc(2026, 11, 25, 21, 0))
    _, eft = build(clock)
    eft.submit_credit_transfer(transfer())
    assert eft.status_inquiry("e-1").status is InquiryStatus.ACCEPTED
    assert eft.status_inquiry("e-2").status is InquiryStatus.NOT_FOUND


def test_eft_settlement_days_must_make_sense():
    with pytest.raises(ValueError):
        EftConfig(settle_min_business_days=3, settle_max_business_days=1)
    with pytest.raises(ValueError, match="setle"):
        EftConfig.from_dict({"setle_max_business_days": 2})
