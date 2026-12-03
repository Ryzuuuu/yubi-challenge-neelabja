"""Curve bootstrapping, interpolation and Z-spreads."""

from __future__ import annotations

import math
from datetime import date
from itertools import pairwise

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.curve import ParInstrument, ZeroCurve, bootstrap, price_on_curve, z_spread
from bondengine.errors import MarketDataError, ValidationError
from bondengine.pricing import build_context
from bondengine.schedule import build_schedule
from bondengine.termsheet import termsheet_from_dict

AS_OF = date(2025, 1, 15)
GSEC_PAR = [
    ParInstrument(0.25, 0.0655, 2), ParInstrument(0.5, 0.0662, 2), ParInstrument(1, 0.0668, 2),
    ParInstrument(2, 0.0675, 2), ParInstrument(3, 0.0681, 2), ParInstrument(5, 0.0690, 2),
    ParInstrument(7, 0.0698, 2), ParInstrument(10, 0.0705, 2), ParInstrument(15, 0.0712, 2),
    ParInstrument(30, 0.0718, 2),
]


def par_value(curve: ZeroCurve, inst: ParInstrument) -> float:
    if inst.tenor * inst.frequency < 1:
        return 100 * (1 + inst.par_yield * inst.tenor) * curve.discount(inst.tenor)
    n = round(inst.tenor * inst.frequency)
    c = 100 * inst.par_yield / inst.frequency
    return math.fsum([c * curve.discount(k / inst.frequency) for k in range(1, n + 1)]
                     + [100 * curve.discount(inst.tenor)])


def test_bootstrap_reprices_every_input_to_par() -> None:
    curve = bootstrap(AS_OF, GSEC_PAR)
    for inst in GSEC_PAR:
        assert par_value(curve, inst) == pytest.approx(100.0, abs=1e-9)


def test_flat_annual_par_curve_has_flat_zero_rates() -> None:
    y = 0.07
    curve = bootstrap(AS_OF, [ParInstrument(float(t), y, 1) for t in range(1, 11)])
    for t in (1.0, 2.5, 7.0, 10.0):
        assert curve.zero_rate(t) == pytest.approx(math.log1p(y), abs=1e-12)


def test_discount_factors_decrease_with_positive_rates() -> None:
    curve = bootstrap(AS_OF, GSEC_PAR)
    grid = [i / 12 for i in range(1, 12 * 40)]
    dfs = [curve.discount(t) for t in grid]
    assert all(b < a for a, b in pairwise(dfs))
    assert curve.discount(0) == 1.0
    assert curve.forward_rate(5, 6) > 0


def test_bootstrap_input_validation() -> None:
    with pytest.raises(MarketDataError):
        bootstrap(AS_OF, [])
    with pytest.raises(MarketDataError, match="duplicate"):
        bootstrap(AS_OF, [ParInstrument(1, 0.07), ParInstrument(1, 0.071)])
    with pytest.raises(MarketDataError, match="whole number"):
        bootstrap(AS_OF, [ParInstrument(1.3, 0.07, 2)])
    with pytest.raises(MarketDataError):
        bootstrap(AS_OF, [ParInstrument(1, math.nan)])
    with pytest.raises(MarketDataError):
        ZeroCurve(AS_OF, (2.0, 1.0), (-0.1, -0.05))


@given(start=st.floats(0.0, 0.20),
       steps=st.lists(st.floats(-0.01, 0.01), min_size=2, max_size=12))
def test_bootstrap_reprices_random_curves(start: float, steps: list[float]) -> None:
    rates = [start]
    for step in steps:
        rates.append(min(max(rates[-1] + step, 0.0), 0.3))
    insts = [ParInstrument(float(i + 1), r, 2) for i, r in enumerate(rates)]
    curve = bootstrap(AS_OF, insts)
    for inst in insts:
        assert par_value(curve, inst) == pytest.approx(100.0, abs=1e-8)


def corp() -> object:
    return build_schedule(termsheet_from_dict({
        "id": "NCD", "market": "INR_CORPORATE", "issue_date": "2023-03-20",
        "maturity_date": "2030-03-20", "coupon_rate": "0.0875", "frequency": 1,
        "face_value": 100000,
    }))


def test_z_spread_round_trip() -> None:
    curve = bootstrap(AS_OF, GSEC_PAR)
    ctx = build_context(corp(), date(2025, 1, 16))  # type: ignore[arg-type]
    for z in (-0.002, 0.0, 0.0125, 0.05):
        dirty = price_on_curve(ctx, curve, z)
        assert z_spread(ctx, curve, dirty) == pytest.approx(z, abs=1e-11)


def test_corporate_bond_above_gsec_curve_has_positive_spread() -> None:
    curve = bootstrap(AS_OF, GSEC_PAR)
    ctx = build_context(corp(), date(2025, 1, 16))  # type: ignore[arg-type]
    assert z_spread(ctx, curve, price_on_curve(ctx, curve) - 2.0) > 0


def test_settlement_before_curve_date_is_rejected() -> None:
    curve = bootstrap(AS_OF, GSEC_PAR)
    ctx = build_context(corp(), date(2024, 6, 3))  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        price_on_curve(ctx, curve)


def test_arbitrage_curve_without_positive_discount_factors_is_rejected() -> None:
    # Coupons up to year 4 at 0%, then a 25% par yield: even DF(5) -> 0 leaves the 5y
    # bond worth more than par, so no positive discount factor can exist.
    insts = [ParInstrument(float(t), 0.0, 2) for t in range(1, 5)]
    with pytest.raises(MarketDataError, match="cannot bootstrap tenor 5"):
        bootstrap(AS_OF, [*insts, ParInstrument(5.0, 0.25, 2)])
