"""Price elasticity of demand for a bond issue.

The use case is primary issuance on a debt platform: investors bid (yield, amount) into a
book. Each bid accepts any cut-off at or above its yield, i.e. any price at or below the
price its yield implies, so cumulative demand at price p is the sum of bids whose price
is >= p. That curve slopes down in price; this module fits it and answers:

* how elastic is demand (% change in amount for a 1% change in price)?
* what price, and so what cut-off yield, raises a target issue size?
* which price maximises proceeds inside the issuer's bounds?

Two models: constant elasticity (ln Q = a + e ln P), whose slope *is* the elasticity,
and linear (Q = a + b P), which has an interior revenue maximum. Confidence intervals use
the Student-t distribution, implemented here from the regularised incomplete beta
function so the engine needs no statistics library.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from .errors import ValidationError
from .numerics import bisect_increasing


# --------------------------------------------------------------------------------------
# Student-t quantiles
# --------------------------------------------------------------------------------------
def _betacf(a: float, b: float, x: float) -> float:
    """Continued fraction for the incomplete beta function (modified Lentz)."""
    tiny = 1e-300
    qab, qap, qam = a + b, a + 1.0, a - 1.0
    c, d = 1.0, 1.0 - qab * x / qap
    d = 1.0 / (d if abs(d) > tiny else tiny)
    h = d
    for m in range(1, 300):
        m2 = 2 * m
        aa = m * (b - m) * x / ((qam + m2) * (a + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > tiny else tiny
        h *= d * c
        aa = -(a + m) * (qab + m) * x / ((a + m2) * (qap + m2))
        d = 1.0 + aa * d
        d = 1.0 / (d if abs(d) > tiny else tiny)
        c = 1.0 + aa / c if abs(1.0 + aa / c) > tiny else tiny
        delta = d * c
        h *= delta
        if abs(delta - 1.0) < 1e-15:
            break
    return h


def regularized_beta(a: float, b: float, x: float) -> float:
    if x <= 0.0:
        return 0.0
    if x >= 1.0:
        return 1.0
    log_front = (math.lgamma(a + b) - math.lgamma(a) - math.lgamma(b)
                 + a * math.log(x) + b * math.log1p(-x))
    if x < (a + 1.0) / (a + b + 2.0):
        return math.exp(log_front) * _betacf(a, b, x) / a
    return 1.0 - math.exp(log_front) * _betacf(b, a, 1.0 - x) / b


def t_cdf(t: float, df: float) -> float:
    x = df / (df + t * t)
    tail = 0.5 * regularized_beta(df / 2.0, 0.5, x)
    return 1.0 - tail if t >= 0 else tail


def t_quantile(p: float, df: float) -> float:
    if not 0.0 < p < 1.0 or df <= 0:
        raise ValidationError("t_quantile needs 0 < p < 1 and df > 0")
    if p == 0.5:
        return 0.0
    return bisect_increasing(lambda t: t_cdf(t, df) - p, -1e3, 1e3)


# --------------------------------------------------------------------------------------
# Fits
# --------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ElasticityFit:
    """ln Q = intercept + elasticity * ln P, fitted by ordinary least squares."""

    elasticity: float
    intercept: float
    std_error: float
    ci_low: float
    ci_high: float
    r_squared: float
    n: int

    def quantity_at(self, price: float) -> float:
        return math.exp(self.intercept + self.elasticity * math.log(price))

    def price_for_quantity(self, quantity: float) -> float:
        if quantity <= 0:
            raise ValidationError("target quantity must be positive")
        if self.elasticity == 0:
            raise ValidationError("demand is perfectly inelastic; no price clears a new size")
        return math.exp((math.log(quantity) - self.intercept) / self.elasticity)

    def revenue_maximising_price(self, lo: float, hi: float) -> float:
        """With constant elasticity revenue ~ P^(1+e): monotone, so an end of the range."""
        _check_bounds(lo, hi)
        return lo if self.elasticity < -1.0 else hi

    def yield_semi_elasticity(self, modified_duration: float) -> float:
        """d ln Q / d y: proportional change in demand per unit change in yield.

        d ln P / d y = -modified duration, so this is -e * D_mod. Multiply by 1e-4 for the
        change per basis point.
        """
        return -self.elasticity * modified_duration


@dataclass(frozen=True)
class LinearDemandFit:
    """Q = intercept + slope * P (slope < 0 for normal demand)."""

    intercept: float
    slope: float
    slope_std_error: float
    r_squared: float
    n: int

    def quantity_at(self, price: float) -> float:
        return self.intercept + self.slope * price

    def elasticity_at(self, price: float) -> float:
        q = self.quantity_at(price)
        if q <= 0:
            raise ValidationError(f"model demand at price {price} is not positive")
        return self.slope * price / q

    def revenue_maximising_price(self, lo: float, hi: float) -> float:
        """R(P) = P (a + b P) peaks at -a / (2b) for b < 0; clipped to [lo, hi]."""
        _check_bounds(lo, hi)
        if self.slope >= 0:
            return hi
        return min(max(-self.intercept / (2.0 * self.slope), lo), hi)


def _check_bounds(lo: float, hi: float) -> None:
    if not (math.isfinite(lo) and math.isfinite(hi)) or not 0 < lo < hi:
        raise ValidationError(f"price bounds must satisfy 0 < lo < hi, got [{lo}, {hi}]")


def _validate_points(prices: Sequence[float], quantities: Sequence[float]) -> None:
    if len(prices) != len(quantities):
        raise ValidationError("prices and quantities must have the same length")
    if len(prices) < 3:
        raise ValidationError("need at least 3 observations to fit demand with an error bar")
    for p, q in zip(prices, quantities, strict=True):
        if not (math.isfinite(p) and math.isfinite(q)) or p <= 0 or q <= 0:
            raise ValidationError(f"prices and quantities must be positive and finite: {p}, {q}")
    if len(set(prices)) < 2:
        raise ValidationError("need at least two distinct prices to estimate a slope")


def _ols(x: Sequence[float], y: Sequence[float]) -> tuple[float, float, float, float]:
    """Slope, intercept, slope standard error and R^2 (centred sums, fsum)."""
    n = len(x)
    mx, my = math.fsum(x) / n, math.fsum(y) / n
    sxx = math.fsum((xi - mx) ** 2 for xi in x)
    sxy = math.fsum((xi - mx) * (yi - my) for xi, yi in zip(x, y, strict=True))
    syy = math.fsum((yi - my) ** 2 for yi in y)
    slope = sxy / sxx
    intercept = my - slope * mx
    ssr = math.fsum((yi - intercept - slope * xi) ** 2 for xi, yi in zip(x, y, strict=True))
    se = math.sqrt(ssr / (n - 2) / sxx) if n > 2 else math.inf
    r2 = 1.0 - ssr / syy if syy > 0 else 1.0
    return slope, intercept, se, r2


def fit_constant_elasticity(
    prices: Sequence[float], quantities: Sequence[float], confidence: float = 0.95
) -> ElasticityFit:
    _validate_points(prices, quantities)
    x = [math.log(p) for p in prices]
    y = [math.log(q) for q in quantities]
    slope, intercept, se, r2 = _ols(x, y)
    half = t_quantile(0.5 + confidence / 2.0, len(x) - 2) * se
    return ElasticityFit(slope, intercept, se, slope - half, slope + half, r2, len(x))


def fit_linear_demand(prices: Sequence[float], quantities: Sequence[float]) -> LinearDemandFit:
    _validate_points(prices, quantities)
    slope, intercept, se, r2 = _ols(list(prices), list(quantities))
    return LinearDemandFit(intercept, slope, se, r2, len(prices))


def arc_elasticity(p1: float, q1: float, p2: float, q2: float) -> float:
    """Midpoint (arc) elasticity between two observations; symmetric in the two points."""
    if p1 == p2:
        raise ValidationError("arc elasticity needs two different prices")
    return ((q2 - q1) / (0.5 * (q1 + q2))) / ((p2 - p1) / (0.5 * (p1 + p2)))


def cumulative_demand(bids: Sequence[tuple[float, float]]) -> tuple[list[float], list[float]]:
    """Turn (price, amount) bids into a demand curve: prices descending, cumulative amounts.

    A bidder at price p takes the bond at any cut-off price <= p, so demand at a cut-off
    is the sum of all bids at or above it. Bids at the same price are merged.
    """
    if not bids:
        raise ValidationError("the order book is empty")
    merged: dict[float, float] = {}
    for price, amount in bids:
        if not (math.isfinite(price) and math.isfinite(amount)) or price <= 0 or amount <= 0:
            raise ValidationError(f"bad bid: price {price}, amount {amount}")
        merged[price] = merged.get(price, 0.0) + amount
    prices = sorted(merged, reverse=True)
    totals: list[float] = []
    running: list[float] = []
    for p in prices:
        running.append(merged[p])
        totals.append(math.fsum(running))
    return prices, totals


def discrete_cutoff(bids: Sequence[tuple[float, float]], size: float) -> float | None:
    """Highest price at which the book covers ``size`` (None if the book is too small)."""
    prices, totals = cumulative_demand(bids)
    for p, total in zip(prices, totals, strict=True):
        if total >= size:
            return p
    return None
