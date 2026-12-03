"""Day-count conventions.

Year fractions are returned as exact rationals (:class:`fractions.Fraction`). Every
convention here is a ratio of whole day counts, so this loses nothing, and it means a
fraction never depends on floating-point evaluation order. Callers convert to float only
at the point where they discount.
"""

from __future__ import annotations

from datetime import date
from enum import StrEnum
from fractions import Fraction

from .dates import contains_feb29, is_leap_year, is_month_end, one_year_before
from .errors import ValidationError


class DayCount(StrEnum):
    THIRTY_360_US = "30/360_US"  # SIA / NASD, Excel basis 0
    THIRTY_E_360 = "30E/360"  # Eurobond basis, Excel basis 4
    THIRTY_E_360_ISDA = "30E/360_ISDA"
    ACT_360 = "ACT/360"
    ACT_365F = "ACT/365F"
    ACT_364 = "ACT/364"
    ACT_ACT_ISDA = "ACT/ACT_ISDA"
    ACT_ACT_ICMA = "ACT/ACT_ICMA"
    ACT_ACT_AFB = "ACT/ACT_AFB"
    ACT_ACT_SEBI = "ACT/ACT_SEBI"  # Indian NCDs: 365 or 366 by the year ending on the period end

    @property
    def is_thirty_360(self) -> bool:
        return self in _THIRTY_360

    @property
    def is_actual_actual(self) -> bool:
        return self in _ACT_ACT

    @property
    def needs_reference_period(self) -> bool:
        return self in (DayCount.ACT_ACT_ICMA, DayCount.ACT_ACT_SEBI)


_THIRTY_360 = frozenset({DayCount.THIRTY_360_US, DayCount.THIRTY_E_360, DayCount.THIRTY_E_360_ISDA})
_ACT_ACT = frozenset(
    {DayCount.ACT_ACT_ISDA, DayCount.ACT_ACT_ICMA, DayCount.ACT_ACT_AFB, DayCount.ACT_ACT_SEBI}
)


def _is_last_of_feb(d: date) -> bool:
    return d.month == 2 and is_month_end(d)


def _days_30_360(  # noqa: PLR0917 - the textbook formula's six terms
    y1: int, m1: int, d1: int, y2: int, m2: int, d2: int
) -> int:
    return 360 * (y2 - y1) + 30 * (m2 - m1) + (d2 - d1)


def day_count(
    convention: DayCount, start: date, end: date, *, maturity: date | None = None
) -> int:
    """Numerator of the convention: the number of days it counts from start to end."""
    if convention is DayCount.THIRTY_360_US:
        d1, d2 = start.day, end.day
        if _is_last_of_feb(start) and _is_last_of_feb(end):
            d2 = 30
        if _is_last_of_feb(start):
            d1 = 30
        if d2 == 31 and d1 >= 30:
            d2 = 30
        if d1 == 31:
            d1 = 30
        return _days_30_360(start.year, start.month, d1, end.year, end.month, d2)
    if convention is DayCount.THIRTY_E_360:
        d1, d2 = min(start.day, 30), min(end.day, 30)
        return _days_30_360(start.year, start.month, d1, end.year, end.month, d2)
    if convention is DayCount.THIRTY_E_360_ISDA:
        d1 = 30 if is_month_end(start) else start.day
        d2 = end.day
        if is_month_end(end) and not (end == maturity and end.month == 2):
            d2 = 30
        return _days_30_360(start.year, start.month, d1, end.year, end.month, d2)
    return (end - start).days


def year_fraction(
    convention: DayCount,
    start: date,
    end: date,
    *,
    ref_start: date | None = None,
    ref_end: date | None = None,
    frequency: int | None = None,
    maturity: date | None = None,
) -> Fraction:
    """Year fraction from ``start`` to ``end``.

    ``ref_start``/``ref_end`` are the coupon period the interval sits in; ACT/ACT ICMA
    needs them (and ``frequency``), ACT/ACT SEBI uses ``ref_end`` to pick its denominator.
    ``start > end`` gives a negative fraction (used for ex-interest accrued).
    """
    if start > end:
        return -year_fraction(
            convention,
            end,
            start,
            ref_start=ref_start,
            ref_end=ref_end,
            frequency=frequency,
            maturity=maturity,
        )
    if start == end:
        return Fraction(0)

    if convention.is_thirty_360:
        return Fraction(day_count(convention, start, end, maturity=maturity), 360)

    days = (end - start).days
    if convention is DayCount.ACT_360:
        return Fraction(days, 360)
    if convention is DayCount.ACT_365F:
        return Fraction(days, 365)
    if convention is DayCount.ACT_364:
        return Fraction(days, 364)
    if convention is DayCount.ACT_ACT_ISDA:
        return _act_act_isda(start, end)
    if convention is DayCount.ACT_ACT_AFB:
        return _act_act_afb(start, end)
    if convention is DayCount.ACT_ACT_SEBI:
        anchor = ref_end if ref_end is not None else end
        return Fraction(days, sebi_denominator(anchor))
    if convention is DayCount.ACT_ACT_ICMA:
        if ref_start is None or ref_end is None or frequency is None:
            raise ValidationError("ACT/ACT ICMA needs ref_start, ref_end and frequency")
        period_days = (ref_end - ref_start).days
        if period_days <= 0:
            raise ValidationError("ACT/ACT ICMA reference period must be positive")
        return Fraction(days, frequency * period_days)
    raise ValidationError(f"unsupported day count {convention!r}")


def sebi_denominator(period_end: date) -> int:
    """366 if a 29 February falls in the year ending on ``period_end``, else 365.

    SEBI: when a leap day falls in the tenor, 366 days are reckoned for that whole year,
    whatever the coupon frequency.
    """
    return 366 if contains_feb29(one_year_before(period_end), period_end) else 365


def _act_act_isda(start: date, end: date) -> Fraction:
    total = Fraction(0)
    cursor = start
    while cursor < end:
        year_end = date(cursor.year + 1, 1, 1)
        stop = min(year_end, end)
        basis = 366 if is_leap_year(cursor.year) else 365
        total += Fraction((stop - cursor).days, basis)
        cursor = stop
    return total


def _act_act_afb(start: date, end: date) -> Fraction:
    """AFB / ACT/ACT (Euro): whole years counted back from the end, remainder over 365/366."""
    whole_years = 0
    cursor = end
    while True:
        prev = one_year_before(cursor)
        if prev < start:
            break
        whole_years += 1
        cursor = prev
    stub_days = (cursor - start).days
    basis = 366 if contains_feb29(start, cursor) else 365
    return whole_years + Fraction(stub_days, basis)


def period_fraction(
    convention: DayCount,
    period_start: date,
    point: date,
    period_end: date,
    frequency: int,
    *,
    maturity: date | None = None,
) -> Fraction:
    """Share of the coupon period elapsed at ``point``, always in [0, 1].

    Computed as A / (A + DSC), with A the convention's day count from the period start
    and DSC its day count to the period end. On regular 30/360 dates A + DSC = 360/f, so
    this equals Excel's A/E. It differs from Excel only where Excel's ratio leaves [0, 1]:
    with a nominal denominator (ACT/360 in a leap year, 30E/360 from 28 February) Excel
    can report A/E > 1, i.e. accrued interest above the coupon and a negative time to the
    next payment. ``frequency`` is accepted for signature stability and validated only.
    """
    if frequency <= 0:
        raise ValidationError("period_fraction needs a positive coupon frequency")
    if convention.is_actual_actual:
        return Fraction((point - period_start).days, (period_end - period_start).days)
    elapsed = day_count(convention, period_start, point, maturity=maturity)
    remaining = day_count(convention, point, period_end, maturity=maturity)
    if elapsed + remaining <= 0:
        raise ValidationError(
            f"coupon period {period_start}..{period_end} has no length under {convention.value}"
        )
    return Fraction(elapsed, elapsed + remaining)
