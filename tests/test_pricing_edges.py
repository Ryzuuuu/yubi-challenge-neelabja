"""Edge and adversarial inputs for pricing and yield solving."""

from __future__ import annotations

import math
from datetime import date
from typing import Any

import pytest

from bondengine.errors import NoSolutionError, ValidationError
from bondengine.pricing import (
    build_context,
    dirty_price,
    price_from_yield,
    solve_yield,
    yield_floor,
    yield_from_price,
)
from bondengine.schedule import build_schedule
from bondengine.termsheet import termsheet_from_dict

from .test_pricing_parity import sebi_xyz


def gsec(**over: Any) -> Any:
    raw: dict[str, Any] = {
        "id": "GS2034", "market": "INR_GSEC", "issue_date": "2024-04-15",
        "maturity_date": "2034-04-15", "coupon_rate": "0.0718",
    }
    raw.update(over)
    return build_schedule(termsheet_from_dict(raw))


def test_settlement_on_coupon_date_has_zero_accrued() -> None:
    ctx = build_context(gsec(), date(2025, 4, 15))
    assert ctx.accrued.amount == 0
    assert ctx.accrued.elapsed_days == 0


@pytest.mark.parametrize("settle", [date(2034, 4, 15), date(2040, 1, 1), date(2024, 4, 14)])
def test_settlement_outside_bond_life_is_rejected(settle: date) -> None:
    with pytest.raises(ValidationError):
        build_context(gsec(), settle)


def test_settlement_after_final_record_date_is_rejected() -> None:
    with pytest.raises(ValidationError, match="final record date"):
        build_context(sebi_xyz(), date(2025, 12, 5))


@pytest.mark.parametrize("y", [-0.02, 0.0, 0.5, 2.0, 10.0])
def test_extreme_but_valid_yields_round_trip(y: float) -> None:
    ctx = build_context(gsec(), date(2026, 7, 1))
    clean = price_from_yield(ctx, y).clean
    assert yield_from_price(ctx, clean) == pytest.approx(y, abs=1e-10)


@pytest.mark.parametrize("y", [math.nan, math.inf, -math.inf, -2.0, -5.0])
def test_invalid_yields_are_rejected(y: float) -> None:
    ctx = build_context(gsec(), date(2026, 7, 1))
    with pytest.raises(ValidationError):
        dirty_price(ctx, y)


@pytest.mark.parametrize("price", [0.0, -1.0, math.nan, math.inf])
def test_invalid_prices_are_rejected(price: float) -> None:
    ctx = build_context(gsec(), date(2026, 7, 1))
    with pytest.raises(ValidationError):
        yield_from_price(ctx, price)


def test_unreachably_high_price_continuous() -> None:
    ctx = build_context(gsec(yield_convention="CONTINUOUS"), date(2026, 7, 1))
    with pytest.raises(NoSolutionError, match="above the highest price"):
        yield_from_price(ctx, 1e12)


def test_vanishingly_small_price() -> None:
    ctx = build_context(gsec(), date(2026, 7, 1))
    with pytest.raises(NoSolutionError):
        solve_yield(ctx, 1e-300)


def test_floors_per_convention() -> None:
    settle = date(2026, 7, 1)
    assert yield_floor(build_context(gsec(), settle)) == -2.0
    assert yield_floor(build_context(gsec(yield_convention="ANNUAL_ACT365"), settle)) == -1.0
    assert yield_floor(build_context(gsec(yield_convention="CONTINUOUS"), settle)) == -1.0


def test_solver_converges_quickly_for_ordinary_bonds() -> None:
    ctx = build_context(gsec(), date(2026, 7, 1))
    result = solve_yield(ctx, dirty_price(ctx, 0.0712))
    assert result.value == pytest.approx(0.0712, abs=1e-12)
    assert result.iterations <= 12


def test_solver_honours_guess_and_still_converges_from_bad_guess() -> None:
    ctx = build_context(gsec(), date(2026, 7, 1))
    target = dirty_price(ctx, 0.0712)
    assert solve_yield(ctx, target, guess=0.0712).iterations <= 3
    assert solve_yield(ctx, target, guess=9.0).value == pytest.approx(0.0712, abs=1e-12)


def test_single_remaining_flow_bond() -> None:
    sched = gsec(maturity_date="2024-10-15")
    ctx = build_context(sched, date(2024, 7, 1))
    assert ctx.n_flows == 1
    clean = price_from_yield(ctx, 0.07).clean
    assert yield_from_price(ctx, clean) == pytest.approx(0.07, abs=1e-12)


def test_zero_coupon_bond_periodic_yield() -> None:
    sched = build_schedule(termsheet_from_dict({
        "id": "ZCB", "issue_date": "2025-01-01", "maturity_date": "2030-01-01",
        "coupon_rate": 0, "frequency": 0, "day_count": "ACT/365F",
        "yield_frequency": 1,
    }))
    ctx = build_context(sched, date(2025, 1, 1))
    t = 1826 / 365
    assert price_from_yield(ctx, 0.07).clean == pytest.approx(100 / 1.07**t, rel=1e-14)
