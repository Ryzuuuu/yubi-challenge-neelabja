"""Calendar arithmetic that does not depend on holidays."""

from __future__ import annotations

import calendar
from datetime import date


def is_leap_year(year: int) -> bool:
    return calendar.isleap(year)


_MONTH_DAYS = (31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)


def days_in_month(year: int, month: int) -> int:
    if month == 2 and calendar.isleap(year):
        return 29
    return _MONTH_DAYS[month - 1]


def is_month_end(d: date) -> bool:
    return d.day == days_in_month(d.year, d.month)


def add_months(d: date, months: int, *, eom: bool = False) -> date:
    """Shift ``d`` by a whole number of months.

    The day is clamped to the target month's length (31 Jan + 1M = 28/29 Feb). With
    ``eom=True`` a month-end start always lands on a month end (28 Feb + 1M = 31 Mar),
    which is the end-of-month rule used by bond schedules.
    """
    total = d.year * 12 + (d.month - 1) + months
    year, month0 = divmod(total, 12)
    month = month0 + 1
    last = days_in_month(year, month)
    day = last if eom and is_month_end(d) else min(d.day, last)
    return date(year, month, day)


def contains_feb29(start: date, end: date) -> bool:
    """True if a 29 February lies in the half-open interval (start, end]."""
    if end <= start:
        return False
    for year in range(start.year, end.year + 1):
        if is_leap_year(year) and start < date(year, 2, 29) <= end:
            return True
    return False


def one_year_before(d: date) -> date:
    """Same calendar date one year earlier (29 Feb maps to 28 Feb)."""
    return add_months(d, -12)
