"""Schedule generation: regulator parity, conventions and structural invariants."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from typing import Any

import pytest
from hypothesis import given

from bondengine.calendars import get_calendar
from bondengine.schedule import DECIMAL_PRECISION
from bondengine.errors import ValidationError
from bondengine.schedule import build_schedule, settlement_date
from bondengine.termsheet import TermSheet, termsheet_from_dict

from .conftest import term_sheets


@pytest.fixture(autouse=True)
def _engine_precision() -> Any:
    """Expected values are computed at the engine's fixed decimal precision."""
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PRECISION
        yield


def sebi_xyz(**over: Any) -> TermSheet:
    raw: dict[str, Any] = {
        "id": "SEBI-XYZ", "market": "INR_CORPORATE", "issue_date": "2020-12-14",
        "maturity_date": "2025-12-14", "coupon_rate": "0.0895", "frequency": 1,
        "face_value": 1000000,
    }
    raw.update(over)
    return termsheet_from_dict(raw)


def test_sebi_circular_illustration_exact() -> None:
    """SEBI NCS operational circular, Chapter III, Table 1 (XYZ Limited)."""
    flows = build_schedule(sebi_xyz()).flows
    expected = [
        (date(2021, 12, 14), Decimal(89500), Decimal(0)),
        (date(2022, 12, 14), Decimal(89500), Decimal(0)),
        (date(2023, 12, 14), Decimal(89500), Decimal(0)),
        (date(2024, 12, 16), Decimal(89500), Decimal(0)),  # 14th = 2nd Saturday
        (date(2025, 12, 12), Decimal(89500), Decimal(1000000)),  # 14th = Sunday
    ]
    assert [(f.payment_date, f.coupon, f.principal) for f in flows] == expected
    assert sum(f.amount for f in flows) == Decimal(1447500)
    # Interest is still computed to the original dates; the schedule does not drift.
    assert flows[3].accrual_end == date(2024, 12, 14)
    assert flows[4].accrual_start == date(2024, 12, 14)
    assert flows[4].accrual_end == date(2025, 12, 14)


def test_sebi_semi_annual_coupons_follow_actual_days() -> None:
    ts = sebi_xyz(frequency=2, issue_date="2023-06-15", maturity_date="2025-06-15")
    flows = build_schedule(ts).flows
    # 15 Jun 2023 -> 15 Dec 2023: 183 days; year ending 15 Dec 2023 has no 29 Feb
    assert flows[0].coupon == Decimal(1000000) * Decimal("0.0895") * 183 / 365
    # 15 Dec 2023 -> 15 Jun 2024: 183 days over 366 (29 Feb 2024 in the year)
    assert flows[1].coupon == Decimal(1000000) * Decimal("0.0895") * 183 / 366
    assert flows[0].coupon != flows[1].coupon


def test_month_end_maturity_does_not_drift() -> None:
    ts = termsheet_from_dict({
        "id": "EOM", "market": "EXCEL", "issue_date": "2020-08-31",
        "maturity_date": "2023-08-31", "coupon_rate": 0.05, "frequency": 2,
    })
    ends = [f.accrual_end for f in build_schedule(ts).flows]
    assert ends == [date(2021, 2, 28), date(2021, 8, 31), date(2022, 2, 28), date(2022, 8, 31),
                    date(2023, 2, 28), date(2023, 8, 31)]


def test_eom_rule_moves_february_end_to_month_end() -> None:
    ts = termsheet_from_dict({
        "id": "EOM2", "market": "EXCEL", "issue_date": "2021-02-28",
        "maturity_date": "2024-02-29", "coupon_rate": 0.05, "frequency": 2, "eom": True,
    })
    ends = [f.accrual_end for f in build_schedule(ts).flows]
    assert date(2023, 8, 31) in ends
    no_eom = build_schedule(ts.with_changes(eom=False)).flows
    assert date(2023, 8, 29) in [f.accrual_end for f in no_eom]


def test_short_and_long_first_stub() -> None:
    raw = {"id": "STUB", "market": "EXCEL", "issue_date": "2024-03-01",
           "maturity_date": "2026-01-15", "coupon_rate": 0.06, "frequency": 2}
    short = build_schedule(termsheet_from_dict(raw)).flows
    assert short[0].accrual_end == date(2024, 7, 15)
    assert not short[0].regular
    assert short[0].length < 1
    assert all(f.regular for f in short[1:])
    # stub coupon is pro-rated: 30/360 days from 1 Mar to 15 Jul = 134
    assert short[0].coupon == Decimal(100) * Decimal("0.06") * Decimal(134) / Decimal(360)

    long_ = build_schedule(termsheet_from_dict({**raw, "stub": "LONG_FIRST"})).flows
    assert long_[0].accrual_end == date(2025, 1, 15)
    assert long_[0].length > 1
    assert len(long_) == len(short) - 1


def test_icma_stub_length_uses_notional_periods() -> None:
    ts = termsheet_from_dict({
        "id": "ICMA", "market": "US_TREASURY", "issue_date": "2024-03-01",
        "maturity_date": "2026-01-15", "coupon_rate": 0.06, "stub": "LONG_FIRST",
    })
    first = build_schedule(ts).flows[0]
    # notional periods 15 Jan-15 Jul 2024 (182 days, 136 covered) + 15 Jul 2024-15 Jan 2025
    assert first.length == Fraction(136, 182) + 1
    assert first.coupon == (
        Decimal(100) * Decimal("0.06") * first.length.numerator / (first.length.denominator * 2)
    )


def test_first_coupon_date_must_be_on_grid() -> None:
    raw = {"id": "FC", "market": "EXCEL", "issue_date": "2024-03-01",
           "maturity_date": "2026-01-15", "coupon_rate": 0.06, "frequency": 2}
    ok = build_schedule(termsheet_from_dict({**raw, "first_coupon_date": "2025-01-15"}))
    assert ok.flows[0].accrual_end == date(2025, 1, 15)
    with pytest.raises(ValidationError, match="not on the regular schedule"):
        build_schedule(termsheet_from_dict({**raw, "first_coupon_date": "2024-09-30"}))


def test_amortization_conserves_face_and_reduces_coupons() -> None:
    ts = sebi_xyz(amortization=[{"on": "2023-12-14", "fraction": 0.25},
                                {"on": "2024-12-14", "fraction": 0.25}])
    flows = build_schedule(ts).flows
    assert sum(f.principal for f in flows) == Decimal(1000000)
    assert flows[3].notional == Decimal(750000)
    assert flows[4].notional == Decimal(500000)
    assert flows[4].coupon == Decimal(500000) * Decimal("0.0895")


def test_amortization_off_schedule_is_rejected() -> None:
    with pytest.raises(ValidationError, match="not coupon dates"):
        build_schedule(sebi_xyz(amortization=[{"on": "2023-06-30", "fraction": 0.5}]))


def test_redemption_premium_and_step_up() -> None:
    ts = sebi_xyz(redemption_premium="0.02",
                  coupon_steps=[{"effective": "2023-12-14", "rate": "0.10"}])
    flows = build_schedule(ts).flows
    assert flows[-1].principal == Decimal(1020000)
    assert flows[2].coupon == Decimal(89500)
    assert flows[3].coupon == Decimal(100000)


def test_zero_coupon_schedule() -> None:
    ts = termsheet_from_dict({"id": "TB", "market": "INR_TBILL", "issue_date": "2025-01-02",
                              "maturity_date": "2026-01-01"})
    (flow,) = build_schedule(ts).flows
    assert flow.coupon == 0
    assert flow.principal == Decimal(100)


def test_settlement_date_t_plus_one_on_indian_calendar() -> None:
    ts = sebi_xyz()
    # Friday 13 Dec 2024 + 1 business day skips the 2nd Saturday and Sunday
    assert settlement_date(ts, date(2024, 12, 13)) == date(2024, 12, 16)


def test_period_index_bounds() -> None:
    sched = build_schedule(sebi_xyz())
    assert sched.period_index(date(2020, 12, 14)) == 0
    assert sched.period_index(date(2021, 12, 14)) == 1  # coupon date starts the next period
    assert sched.period_index(date(2025, 12, 13)) == 4
    with pytest.raises(ValidationError, match="before the first accrual"):
        sched.period_index(date(2020, 12, 13))
    with pytest.raises(ValidationError, match="on or after maturity"):
        sched.period_index(date(2025, 12, 14))


@given(ts=term_sheets())
def test_schedule_invariants(ts: TermSheet) -> None:
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PRECISION
        _check_schedule_invariants(ts)


def _check_schedule_invariants(ts: TermSheet) -> None:
    try:
        sched = build_schedule(ts)
    except ValidationError as exc:
        # Only legitimate refusal: a holiday roll making two payments collide.
        assert "collide" in str(exc)
        return
    flows = sched.flows
    cal = get_calendar(ts.calendar)
    assert flows[0].accrual_start == ts.issue_date
    assert flows[-1].accrual_end == ts.maturity_date
    for prev, cur in zip(flows, flows[1:], strict=False):
        assert cur.accrual_start == prev.accrual_end  # contiguous, no gaps or overlaps
        assert cur.payment_date > prev.payment_date
    for f in flows:
        assert f.accrual_start < f.accrual_end
        assert f.coupon >= 0
        assert f.length > 0
        if ts.payment_convention.value != "UNADJUSTED":
            assert cal.is_business_day(f.payment_date) or f is flows[-1]
    expected_principal = ts.face_value * (1 + ts.redemption_premium)
    assert sched.total_principal == expected_principal
    # every regular period of a PERIODIC bond pays exactly rate / frequency
    if ts.coupon_basis.value == "PERIODIC" and ts.frequency:
        for f in flows:
            if f.regular:
                assert f.coupon == f.notional * f.rate / ts.frequency
