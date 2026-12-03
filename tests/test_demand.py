"""Demand elasticity: statistics against known values and recovery of planted models."""

from __future__ import annotations

import math
import random

import pytest
from hypothesis import given
from hypothesis import strategies as st

from bondengine.demand import (
    arc_elasticity,
    cumulative_demand,
    discrete_cutoff,
    fit_constant_elasticity,
    fit_linear_demand,
    t_cdf,
    t_quantile,
)
from bondengine.errors import ValidationError


@pytest.mark.parametrize(
    ("df", "expected"),
    [(1, 12.7062047362), (2, 4.3026527297), (5, 2.5705818366), (10, 2.2281388520),
     (30, 2.0422724563), (1000, 1.9623390808)],
)
def test_t_quantile_matches_tables(df: int, expected: float) -> None:
    assert t_quantile(0.975, df) == pytest.approx(expected, abs=1e-8)


@given(t=st.floats(-50, 50), df=st.integers(1, 200))
def test_t_cdf_is_symmetric_and_monotone(t: float, df: int) -> None:
    assert t_cdf(t, df) + t_cdf(-t, df) == pytest.approx(1.0, abs=1e-12)
    assert t_cdf(t + 0.1, df) >= t_cdf(t, df)


def test_recovers_planted_constant_elasticity_exactly() -> None:
    prices = [96.0, 97.5, 99.0, 100.0, 101.2, 102.5]
    quantities = [math.exp(4.0 - 3.5 * math.log(p)) for p in prices]
    fit = fit_constant_elasticity(prices, quantities)
    assert fit.elasticity == pytest.approx(-3.5, abs=1e-10)
    assert fit.r_squared == pytest.approx(1.0, abs=1e-12)
    assert fit.price_for_quantity(fit.quantity_at(98.7)) == pytest.approx(98.7, rel=1e-12)


def test_confidence_interval_covers_truth_at_nominal_rate() -> None:
    """Calibration: a 95% interval should contain the true elasticity ~95% of the time."""
    rng = random.Random(2027)
    hits, trials = 0, 400
    for _ in range(trials):
        prices = [95 + 10 * rng.random() for _ in range(12)]
        quantities = [math.exp(3.0 - 2.0 * math.log(p) + rng.gauss(0, 0.05)) for p in prices]
        fit = fit_constant_elasticity(prices, quantities)
        hits += fit.ci_low <= -2.0 <= fit.ci_high
    assert 0.92 <= hits / trials <= 0.98


def test_revenue_maximising_price() -> None:
    elastic = fit_constant_elasticity([98, 99, 100, 101], [400, 360, 330, 300])
    assert elastic.elasticity < -1
    assert elastic.revenue_maximising_price(97, 103) == 97
    linear = fit_linear_demand([90, 95, 100, 105], [1100, 1050, 1000, 950])
    p_star = linear.revenue_maximising_price(50, 150)
    assert p_star == pytest.approx(100.0)  # Q = 2000 - 10P peaks at P = 100
    assert linear.elasticity_at(p_star) == pytest.approx(-1.0)
    assert linear.revenue_maximising_price(50, 80) == 80  # clipped to bounds


def test_yield_semi_elasticity_links_demand_to_duration() -> None:
    fit = fit_constant_elasticity([98, 99, 100, 101], [400, 360, 330, 300])
    # a 4-year duration bond: +1bp yield -> price -0.04% -> demand +|e| * 0.04%
    assert fit.yield_semi_elasticity(4.0) * 1e-4 == pytest.approx(-fit.elasticity * 4e-4)


def test_arc_elasticity_symmetric() -> None:
    assert arc_elasticity(100, 50, 110, 40) == pytest.approx(arc_elasticity(110, 40, 100, 50))
    with pytest.raises(ValidationError):
        arc_elasticity(100, 1, 100, 2)


def test_cumulative_demand_and_cutoff() -> None:
    bids = [(99.5, 100), (100.0, 50), (99.0, 200), (100.0, 25)]
    prices, totals = cumulative_demand(bids)
    assert prices == [100.0, 99.5, 99.0]
    assert totals == [75, 175, 375]
    assert discrete_cutoff(bids, 150) == 99.5
    assert discrete_cutoff(bids, 1000) is None


@pytest.mark.parametrize(
    ("prices", "quantities"),
    [([1, 2], [1, 2]), ([1, 1, 1], [1, 2, 3]), ([1, 2, -3], [1, 2, 3]),
     ([1, 2, 3], [1, 2, 0]), ([1, 2, math.nan], [1, 2, 3]), ([1, 2, 3], [1, 2])],
)
def test_bad_inputs_rejected(prices: list[float], quantities: list[float]) -> None:
    with pytest.raises(ValidationError):
        fit_constant_elasticity(prices, quantities)


def test_bad_bids_rejected() -> None:
    with pytest.raises(ValidationError):
        cumulative_demand([])
    with pytest.raises(ValidationError):
        cumulative_demand([(100.0, -5.0)])
