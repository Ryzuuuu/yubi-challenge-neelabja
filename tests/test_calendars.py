"""Business-day calendars and adjustment conventions."""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.calendars import (
    INDIA_BANKING,
    NO_HOLIDAYS,
    WEEKENDS_ONLY,
    BusinessDayConvention,
    HolidayCalendar,
    get_calendar,
)
from bondengine.dates import add_months, contains_feb29
from bondengine.errors import ValidationError

BDC = BusinessDayConvention


def test_india_second_and_fourth_saturdays_are_holidays() -> None:
    # December 2024 Saturdays: 7, 14, 21, 28
    assert INDIA_BANKING.is_business_day(date(2024, 12, 7))
    assert not INDIA_BANKING.is_business_day(date(2024, 12, 14))
    assert INDIA_BANKING.is_business_day(date(2024, 12, 21))
    assert not INDIA_BANKING.is_business_day(date(2024, 12, 28))
    assert not INDIA_BANKING.is_business_day(date(2024, 12, 15))  # Sunday


def test_sebi_illustration_dates() -> None:
    # 14 Dec 2024 is the 2nd Saturday: coupon moves to Monday 16 Dec.
    assert INDIA_BANKING.adjust(date(2024, 12, 14), BDC.FOLLOWING) == date(2024, 12, 16)
    # 14 Dec 2025 is a Sunday and 13 Dec the 2nd Saturday: redemption on Friday 12 Dec.
    assert INDIA_BANKING.adjust(date(2025, 12, 14), BDC.PRECEDING) == date(2025, 12, 12)


def test_modified_following_stays_in_month() -> None:
    sat = date(2024, 8, 31)
    assert WEEKENDS_ONLY.adjust(sat, BDC.FOLLOWING) == date(2024, 9, 2)
    assert WEEKENDS_ONLY.adjust(sat, BDC.MODIFIED_FOLLOWING) == date(2024, 8, 30)


def test_modified_preceding_stays_in_month() -> None:
    sun = date(2024, 9, 1)
    assert WEEKENDS_ONLY.adjust(sun, BDC.PRECEDING) == date(2024, 8, 30)
    assert WEEKENDS_ONLY.adjust(sun, BDC.MODIFIED_PRECEDING) == date(2024, 9, 2)


def test_listed_holidays() -> None:
    cal = WEEKENDS_ONLY.with_holidays([date(2025, 1, 27)])
    assert cal.adjust(date(2025, 1, 25), BDC.FOLLOWING) == date(2025, 1, 28)


def test_add_business_days() -> None:
    fri = date(2025, 1, 3)
    assert WEEKENDS_ONLY.add_business_days(fri, 1) == date(2025, 1, 6)
    assert WEEKENDS_ONLY.add_business_days(date(2025, 1, 6), -1) == fri
    assert WEEKENDS_ONLY.add_business_days(date(2025, 1, 4), 0) == date(2025, 1, 6)


def test_unknown_calendar() -> None:
    with pytest.raises(ValidationError):
        get_calendar("XX")


def test_invalid_calendar_definitions() -> None:
    with pytest.raises(ValidationError):
        HolidayCalendar(name="bad", weekend=frozenset(range(7)))
    with pytest.raises(ValidationError):
        HolidayCalendar(name="bad", holiday_saturdays=frozenset({6}))


def test_calendar_with_no_business_days_in_reach_fails_loudly() -> None:
    start = date(2025, 1, 1)
    cal = NO_HOLIDAYS.with_holidays(start + timedelta(days=i) for i in range(40))
    with pytest.raises(ValidationError):
        cal.adjust(start, BDC.FOLLOWING)


def test_from_json_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "cal.json"
    path.write_text(json.dumps({"name": "T", "weekend": [6], "holiday_saturdays": [2, 4],
                                "holidays": ["2025-01-26"]}), encoding="utf-8")
    cal = HolidayCalendar.from_json(path)
    assert not cal.is_business_day(date(2025, 1, 26))
    assert cal.holiday_saturdays == frozenset({2, 4})


def test_from_json_rejects_unknown_keys(tmp_path: Path) -> None:
    path = tmp_path / "cal.json"
    path.write_text(json.dumps({"name": "T", "weekends": [6]}), encoding="utf-8")
    with pytest.raises(ValidationError):
        HolidayCalendar.from_json(path)


def test_sample_india_calendar_file_loads() -> None:
    path = Path(__file__).resolve().parents[1] / "data" / "calendars" / "IN.json"
    cal = HolidayCalendar.from_json(path)
    assert cal.name == "IN"
    assert not cal.is_business_day(date(2025, 8, 15))  # Independence Day (a Friday)


@given(d=st.dates(min_value=date(1990, 1, 1), max_value=date(2080, 12, 31)),
       conv=st.sampled_from([c for c in BDC if c is not BDC.UNADJUSTED]))
def test_adjusted_dates_are_business_days_close_by(d: date, conv: BusinessDayConvention) -> None:
    out = INDIA_BANKING.adjust(d, conv)
    assert INDIA_BANKING.is_business_day(out)
    assert abs((out - d).days) <= 3
    if conv in (BDC.MODIFIED_FOLLOWING, BDC.MODIFIED_PRECEDING):
        assert out.month == d.month


@given(d=st.dates(min_value=date(1990, 1, 1), max_value=date(2080, 12, 31)),
       n=st.integers(-400, 400))
def test_add_months_round_trips_without_eom(d: date, n: int) -> None:
    out = add_months(d, n)
    assert (out.year * 12 + out.month) - (d.year * 12 + d.month) == n
    assert out.day <= d.day


def test_add_months_eom_rule() -> None:
    assert add_months(date(2024, 2, 29), 6, eom=True) == date(2024, 8, 31)
    assert add_months(date(2024, 2, 29), 6, eom=False) == date(2024, 8, 29)
    assert add_months(date(2024, 8, 31), -6) == date(2024, 2, 29)


def test_contains_feb29_half_open() -> None:
    assert contains_feb29(date(2024, 2, 28), date(2024, 2, 29))
    assert not contains_feb29(date(2024, 2, 29), date(2024, 3, 1))
    assert not contains_feb29(date(2025, 1, 1), date(2025, 1, 1))
