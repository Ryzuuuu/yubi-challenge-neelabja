"""Exact numerical parity with published reference implementations.

* Microsoft Excel's documented examples for PRICE, YIELD, DURATION, MDURATION, ACCRINT.
* The SEBI circular's Actual/Actual rules for accrued interest on Indian NCDs.
* Closed-form identities (T-bill discounting, XIRR) evaluated independently.
"""

from __future__ import annotations

import math
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from bondengine.pricing import (
    build_context,
    price_from_yield,
    risk_metrics,
    yield_from_price,
)
from bondengine.schedule import build_schedule
from bondengine.termsheet import termsheet_from_dict


def excel_bond(maturity: str, rate: str, frequency: int, day_count: str,
               **over: Any) -> Any:
    raw: dict[str, Any] = {
        "id": "XL", "market": "EXCEL", "issue_date": "1990-01-01", "maturity_date": maturity,
        "coupon_rate": rate, "frequency": frequency, "day_count": day_count,
    }
    raw.update(over)
    return build_schedule(termsheet_from_dict(raw))


def test_excel_price_example() -> None:
    """PRICE(2/15/2008, 11/15/2017, 5.75%, 6.5%, 100, 2, 0) = 94.63436162"""
    ctx = build_context(excel_bond("2017-11-15", "0.0575", 2, "30/360_US"), date(2008, 2, 15))
    assert price_from_yield(ctx, 0.065).clean == pytest.approx(94.63436162, abs=5e-9)


def test_excel_yield_example() -> None:
    """YIELD(2/15/2008, 11/15/2016, 5.75%, 95.04287, 100, 2, 0) = 6.5%"""
    ctx = build_context(excel_bond("2016-11-15", "0.0575", 2, "30/360_US"), date(2008, 2, 15))
    assert yield_from_price(ctx, 95.04287) == pytest.approx(0.065, abs=1e-7)


def test_excel_duration_example() -> None:
    """DURATION(7/1/2018, 1/1/2048, 8%, 9%, 2, 1) = 10.9191453"""
    ctx = build_context(excel_bond("2048-01-01", "0.08", 2, "ACT/ACT_ISDA"), date(2018, 7, 1))
    assert risk_metrics(ctx, 0.09).macaulay_duration == pytest.approx(10.9191453, abs=5e-8)


def test_excel_mduration_example() -> None:
    """MDURATION(1/1/2008, 1/1/2016, 8%, 9%, 2, 1) = 5.73567"""
    ctx = build_context(excel_bond("2016-01-01", "0.08", 2, "ACT/ACT_ISDA"), date(2008, 1, 1))
    assert risk_metrics(ctx, 0.09).modified_duration == pytest.approx(5.73567, abs=5e-6)


def test_excel_accrint_example() -> None:
    """ACCRINT(3/1/2008, 8/31/2008, 5/1/2008, 10%, 1000, 2, 0) = 16.666667"""
    sched = excel_bond("2010-08-31", "0.10", 2, "30/360_US", issue_date="2008-03-01",
                       first_coupon_date="2008-08-31", face_value=1000)
    ctx = build_context(sched, date(2008, 5, 1))
    assert float(ctx.accrued.amount) == pytest.approx(16.666667, abs=5e-7)


def test_excel_final_period_simple_interest_formula() -> None:
    """Excel's N = 1 branch: P = (R + C) / (1 + DSR/E * y/f) - A/E * C."""
    sched = excel_bond("2008-11-15", "0.0575", 2, "30/360_US")
    ctx = build_context(sched, date(2008, 7, 1))
    y, c, a_over_e = 0.065, 100 * 0.0575 / 2, 46 / 180
    expected = (100 + c) / (1 + (1 - a_over_e) * y / 2) - a_over_e * c
    assert price_from_yield(ctx, y).clean == pytest.approx(expected, abs=1e-12)


def sebi_xyz() -> Any:
    return build_schedule(termsheet_from_dict({
        "id": "SEBI-XYZ", "market": "INR_CORPORATE", "issue_date": "2020-12-14",
        "maturity_date": "2025-12-14", "coupon_rate": "0.0895", "frequency": 1,
        "face_value": 1000000,
    }))


def test_sebi_accrued_inside_leap_period() -> None:
    # 14 Dec 2023 -> 14 Jun 2024 = 183 days over 366: exactly half the coupon
    ctx = build_context(sebi_xyz(), date(2024, 6, 14))
    assert ctx.accrued.amount == Decimal(44750)
    assert ctx.accrued.elapsed_days == 183
    assert not ctx.accrued.ex_interest


def test_sebi_ex_interest_accrued_is_negative() -> None:
    # Record date is 29 Nov 2024 (15 days before 14 Dec); 5 Dec settles ex-interest.
    ctx = build_context(sebi_xyz(), date(2024, 12, 5))
    assert ctx.accrued.ex_interest
    expected = -Decimal(89500) * 9 / 366
    assert ctx.accrued.amount == pytest.approx(expected, abs=Decimal("1e-20"))
    assert ctx.next_index == 4  # the 2024 coupon goes to the holder of record


def test_sebi_record_date_itself_is_cum_interest() -> None:
    ctx = build_context(sebi_xyz(), date(2024, 11, 29))
    assert not ctx.accrued.ex_interest
    assert ctx.next_index == 3


def test_indian_corporate_yield_is_xirr_to_actual_payment_dates() -> None:
    sched = sebi_xyz()
    settle = date(2023, 3, 10)
    ctx = build_context(sched, settle)
    y = 0.0812
    expected = math.fsum(
        float(f.amount) / 10000 / (1 + y) ** ((f.payment_date - settle).days / 365)
        for f in sched.flows[2:]
    )
    assert price_from_yield(ctx, y).dirty == pytest.approx(expected, rel=1e-14)


def test_tbill_simple_discount_identity() -> None:
    sched = build_schedule(termsheet_from_dict({
        "id": "TB91", "market": "INR_TBILL", "issue_date": "2025-01-02",
        "maturity_date": "2025-04-03",
    }))
    ctx = build_context(sched, date(2025, 1, 2))
    assert price_from_yield(ctx, 0.065).clean == pytest.approx(100 / (1 + 0.065 * 91 / 365),
                                                              rel=1e-15)
    assert yield_from_price(ctx, 98.4) == pytest.approx((100 / 98.4 - 1) * 365 / 91, rel=1e-12)


def test_settlement_amount_rounds_to_paise() -> None:
    ctx = build_context(sebi_xyz(), date(2024, 6, 14))
    res = price_from_yield(ctx, 0.08)
    amount = res.settlement_amount(ctx, units=3)
    assert amount == (Decimal(repr(res.dirty)) / 100 * 1000000 * 3).quantize(Decimal("0.01"))
    assert amount.as_tuple().exponent == -2
