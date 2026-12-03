"""Day-count conventions against published reference values and algebraic invariants."""

from __future__ import annotations

from datetime import date, timedelta
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.dates import add_months
from bondengine.daycount import (
    DayCount,
    day_count,
    period_fraction,
    sebi_denominator,
    year_fraction,
)
from bondengine.errors import ValidationError

# ISDA memo "EMU and market conventions" worked examples: (start, end, ref_start, ref_end,
# frequency) -> expected fraction under ISDA, ICMA, AFB.
ISDA_MEMO_CASES = [
    # regular semi-annual period spanning a leap year boundary
    (date(2003, 11, 1), date(2004, 5, 1), date(2003, 11, 1), date(2004, 5, 1), 2,
     Fraction(61, 365) + Fraction(121, 366), Fraction(1, 2), Fraction(182, 366)),
    # short first period, annual
    (date(1999, 2, 1), date(1999, 7, 1), date(1998, 7, 1), date(1999, 7, 1), 1,
     Fraction(150, 365), Fraction(150, 365), Fraction(150, 365)),
    # semi-annual period crossing into 2000
    (date(1999, 7, 15), date(2000, 1, 15), date(1999, 7, 15), date(2000, 1, 15), 2,
     Fraction(170, 365) + Fraction(14, 366), Fraction(1, 2), Fraction(184, 365)),
]


@pytest.mark.parametrize(("start", "end", "rs", "re", "freq", "isda", "icma", "afb"),
                         ISDA_MEMO_CASES)
def test_act_act_family_matches_isda_memo(  # noqa: PLR0917 - one argument per table column
    start: date, end: date, rs: date, re: date, freq: int,
    isda: Fraction, icma: Fraction, afb: Fraction,
) -> None:
    assert year_fraction(DayCount.ACT_ACT_ISDA, start, end) == isda
    assert year_fraction(DayCount.ACT_ACT_ICMA, start, end, ref_start=rs, ref_end=re,
                         frequency=freq) == icma
    assert year_fraction(DayCount.ACT_ACT_AFB, start, end) == afb


def test_isda_memo_first_case_decimal_value() -> None:
    value = float(year_fraction(DayCount.ACT_ACT_ISDA, date(2003, 11, 1), date(2004, 5, 1)))
    assert value == pytest.approx(0.497724380567, abs=1e-12)


@pytest.mark.parametrize(
    ("convention", "start", "end", "days"),
    [
        # 30/360 US: D1=31 -> 30, then D2=31 with D1>=30 -> 30
        (DayCount.THIRTY_360_US, date(2007, 1, 31), date(2007, 3, 31), 60),
        # 30/360 US: last day of February treated as the 30th
        (DayCount.THIRTY_360_US, date(2007, 2, 28), date(2007, 3, 31), 30),
        (DayCount.THIRTY_360_US, date(2007, 2, 28), date(2008, 2, 29), 360),
        # 30E/360: only the 31st is capped, February is left alone
        (DayCount.THIRTY_E_360, date(2007, 2, 28), date(2007, 3, 31), 32),
        (DayCount.THIRTY_E_360, date(2007, 1, 31), date(2007, 3, 31), 60),
        # 30E/360 ISDA: every month end becomes the 30th...
        (DayCount.THIRTY_E_360_ISDA, date(2007, 2, 28), date(2007, 3, 31), 30),
        (DayCount.THIRTY_E_360_ISDA, date(2007, 8, 31), date(2008, 2, 29), 180),
        (DayCount.ACT_365F, date(2024, 1, 1), date(2025, 1, 1), 366),
    ],
)
def test_day_count_numerators(convention: DayCount, start: date, end: date, days: int) -> None:
    assert day_count(convention, start, end) == days


def test_30e_360_isda_keeps_february_maturity_unadjusted() -> None:
    start, end = date(2007, 8, 31), date(2008, 2, 29)
    assert day_count(DayCount.THIRTY_E_360_ISDA, start, end, maturity=end) == 179


@pytest.mark.parametrize(
    ("period_end", "denominator"),
    [
        (date(2021, 12, 14), 365),
        (date(2024, 12, 14), 366),  # year ending here contains 29 Feb 2024
        (date(2025, 12, 14), 365),
        (date(2024, 2, 28), 365),  # 29 Feb 2024 not yet reached
        (date(2024, 2, 29), 366),
        (date(2024, 3, 1), 366),
        (date(2025, 2, 28), 366),  # (28 Feb 2024, 28 Feb 2025] contains 29 Feb 2024
        (date(2025, 3, 1), 365),
    ],
)
def test_sebi_denominator(period_end: date, denominator: int) -> None:
    assert sebi_denominator(period_end) == denominator


def test_sebi_full_leap_period_is_exactly_one_year() -> None:
    yf = year_fraction(DayCount.ACT_ACT_SEBI, date(2023, 12, 14), date(2024, 12, 14))
    assert yf == 1


def test_sebi_accrued_uses_period_end_for_denominator() -> None:
    # Accruing inside the leap coupon period uses 366 even before 29 Feb is reached.
    yf = year_fraction(
        DayCount.ACT_ACT_SEBI, date(2023, 12, 14), date(2024, 1, 13), ref_end=date(2024, 12, 14)
    )
    assert yf == Fraction(30, 366)


def test_icma_requires_reference_period() -> None:
    with pytest.raises(ValidationError):
        year_fraction(DayCount.ACT_ACT_ICMA, date(2024, 1, 1), date(2024, 6, 1))


def test_reversed_interval_is_negative() -> None:
    a, b = date(2024, 1, 1), date(2024, 3, 1)
    assert year_fraction(DayCount.ACT_365F, b, a) == -year_fraction(DayCount.ACT_365F, a, b)


def test_period_fraction_thirty_360_uses_nominal_period() -> None:
    frac = period_fraction(
        DayCount.THIRTY_360_US, date(2007, 11, 15), date(2008, 2, 15), date(2008, 5, 15), 2
    )
    assert frac == Fraction(90, 180)


def test_period_fraction_actual_uses_real_period() -> None:
    frac = period_fraction(
        DayCount.ACT_ACT_ICMA, date(2024, 1, 1), date(2024, 2, 1), date(2024, 7, 1), 2
    )
    assert frac == Fraction(31, 182)


dates = st.dates(min_value=date(1990, 1, 1), max_value=date(2080, 12, 31))
ADDITIVE = [DayCount.ACT_360, DayCount.ACT_365F, DayCount.ACT_364, DayCount.ACT_ACT_ISDA]


@pytest.mark.parametrize("convention", ADDITIVE)
@given(a=dates, gap1=st.integers(0, 4000), gap2=st.integers(0, 4000))
def test_actual_conventions_are_additive(
    convention: DayCount, a: date, gap1: int, gap2: int
) -> None:
    b = a + timedelta(days=gap1)
    c = b + timedelta(days=gap2)
    assert year_fraction(convention, a, b) + year_fraction(convention, b, c) == year_fraction(
        convention, a, c
    )


NON_ICMA = [c for c in DayCount if c is not DayCount.ACT_ACT_ICMA]


@pytest.mark.parametrize("convention", NON_ICMA)
@given(a=dates, gap=st.integers(1, 20000))
def test_year_fraction_close_to_actual_over_365(convention: DayCount, a: date, gap: int) -> None:
    b = a + timedelta(days=gap)
    yf = year_fraction(convention, a, b)
    assert yf >= 0
    # Every convention is within 1.5% (plus a few days of month-end slack) of ACT/365.
    assert abs(float(yf) - gap / 365) <= 0.015 * gap / 365 + 0.02


def test_period_fraction_stays_in_unit_interval_in_leap_years() -> None:
    # ACT/360 annual period over 2000 (366 days): Excel's A/E would give 365/360 > 1.
    frac = period_fraction(
        DayCount.ACT_360, date(2000, 1, 1), date(2000, 12, 31), date(2001, 1, 1), 1
    )
    assert frac == Fraction(365, 366)


@pytest.mark.parametrize("convention", NON_ICMA)
@given(start=dates, months=st.sampled_from([1, 3, 6, 12]), offset=st.integers(0, 400))
def test_period_fraction_bounded(convention: DayCount, start: date, months: int,
                                 offset: int) -> None:
    end = add_months(start, months)
    point = min(start + timedelta(days=offset), end - timedelta(days=1))
    frac = period_fraction(convention, start, point, end, 12 // months)
    assert 0 <= frac < 1 or (frac == 1 and convention.is_thirty_360)
