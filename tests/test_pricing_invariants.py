"""Property-based invariants over randomly generated (out-of-sample) bonds."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import localcontext

import pytest
from hypothesis import assume, given
from hypothesis import strategies as st

from bondengine.errors import ValidationError
from bondengine.pricing import (
    BondContext,
    build_context,
    dirty_price,
    price_from_yield,
    risk_metrics,
    yield_floor,
    yield_from_price,
)
from bondengine.schedule import DECIMAL_PRECISION, build_schedule
from bondengine.termsheet import CouponBasis, TermSheet, YieldConvention

from .conftest import settle_inside, term_sheets

fractions = st.floats(min_value=0.0, max_value=0.999)
yields = st.floats(min_value=-0.03, max_value=0.60)


def context_or_skip(ts: TermSheet, fraction: float) -> BondContext:
    try:
        return build_context(build_schedule(ts), settle_inside(ts, fraction))
    except ValidationError:
        assume(False)  # e.g. settling after the final record date: nothing to price
        raise


def valid_yield(ctx: BondContext, y: float) -> float:
    floor = yield_floor(ctx)
    assume(y > floor + 0.01)
    return y


@given(ts=term_sheets(), frac=fractions, y=yields)
def test_round_trip_yield_price_yield(ts: TermSheet, frac: float, y: float) -> None:
    ctx = context_or_skip(ts, frac)
    y = valid_yield(ctx, y)
    clean = price_from_yield(ctx, y).clean
    assume(clean > 1e-6)  # deep-discount + ex-interest can leave almost nothing to buy
    assert yield_from_price(ctx, clean) == pytest.approx(y, abs=1e-9)


@given(ts=term_sheets(), frac=fractions, y=yields, bump=st.floats(1e-4, 0.5))
def test_price_strictly_decreasing_in_yield(
    ts: TermSheet, frac: float, y: float, bump: float
) -> None:
    ctx = context_or_skip(ts, frac)
    y = valid_yield(ctx, y)
    assert dirty_price(ctx, y) > dirty_price(ctx, y + bump)


@given(ts=term_sheets(), frac=fractions, y=yields)
def test_risk_measures_are_consistent(ts: TermSheet, frac: float, y: float) -> None:
    ctx = context_or_skip(ts, frac)
    y = valid_yield(ctx, y)
    risk = risk_metrics(ctx, y)
    assert risk.convexity > 0
    assert risk.modified_duration > 0
    assert risk.macaulay_duration > 0
    h = 1e-5
    fd = (dirty_price(ctx, y - h) - dirty_price(ctx, y + h)) / (2 * h) * 1e-4
    assert risk.dv01 == pytest.approx(fd, rel=1e-5, abs=1e-12)
    assert risk.yield_elasticity == pytest.approx(-risk.modified_duration * y, rel=1e-12)


@given(ts=term_sheets(), frac=fractions, y=yields)
def test_dirty_equals_clean_plus_accrued(ts: TermSheet, frac: float, y: float) -> None:
    ctx = context_or_skip(ts, frac)
    y = valid_yield(ctx, y)
    res = price_from_yield(ctx, y)
    assert res.clean + res.accrued == pytest.approx(res.dirty, abs=1e-12)


@given(ts=term_sheets(), frac=fractions)
def test_accrued_is_bounded_by_the_current_coupon(ts: TermSheet, frac: float) -> None:
    ctx = context_or_skip(ts, frac)
    sched = build_schedule(ts)
    cur = sched.flows[sched.period_index(ctx.settle)]
    acc = ctx.accrued.amount
    with localcontext() as dctx:
        dctx.prec = DECIMAL_PRECISION
        if ctx.accrued.ex_interest:
            assert -cur.coupon <= acc <= 0
        else:
            assert 0 <= acc <= cur.coupon


@given(ts=term_sheets(), y=st.floats(0.0, 0.3))
def test_pull_to_par(ts: TermSheet, y: float) -> None:
    ts = ts.with_changes(record_date_days=0)
    sched = build_schedule(ts)
    last = sched.flows[-1]
    settle = ts.maturity_date - timedelta(days=1)
    assume(settle >= last.accrual_start and last.payment_date >= settle)
    ctx = build_context(sched, settle)
    final_cash = float(last.amount / last.notional) * 100
    # With one day left the dirty price converges to the final cash flow. 30/360's E - A
    # rule can count up to 3 days at the end of February, so allow 4 days of discounting.
    slack = final_cash * y * 4 / 360 + 1e-9
    assert price_from_yield(ctx, y).dirty == pytest.approx(final_cash, abs=slack)


@given(ts=term_sheets(allow_zero=False), k=st.integers(1, 40))
def test_bond_at_yield_equal_to_coupon_prices_at_par_on_coupon_dates(
    ts: TermSheet, k: int
) -> None:
    ts = ts.with_changes(
        coupon_basis=CouponBasis.PERIODIC, yield_convention=YieldConvention.PERIODIC,
        final_period_simple=False, record_date_days=0, redemption_premium=0 * ts.coupon_rate,
    )
    sched = build_schedule(ts)
    assume(len(sched.flows) >= 2)
    idx = min(k, len(sched.flows) - 1)
    ctx = build_context(sched, sched.flows[idx].accrual_start)
    assert ctx.accrued.per_100 == 0
    clean = price_from_yield(ctx, float(ts.coupon_rate)).clean
    assert clean == pytest.approx(100.0, abs=1e-9)


@given(ts=term_sheets(), frac=fractions, y=yields)
def test_pricing_is_deterministic(ts: TermSheet, frac: float, y: float) -> None:
    a = context_or_skip(ts, frac)
    b = build_context(build_schedule(ts), a.settle)
    y = valid_yield(a, y)
    assert a == b
    pa, pb = price_from_yield(a, y), price_from_yield(b, y)
    assert (pa.clean, pa.dirty, pa.accrued) == (pb.clean, pb.dirty, pb.accrued)
    assert math.copysign(1, pa.dirty) == 1


def test_discount_times_are_positive_and_increasing() -> None:
    from .test_pricing_parity import sebi_xyz

    ctx = build_context(sebi_xyz(), date(2022, 1, 10))
    assert ctx.t_simple == ()  # only computed for SIMPLE-yield bonds
    for times in (ctx.t_periodic, ctx.t_actual):
        assert all(t > 0 for t in times)
        assert list(times) == sorted(times)
