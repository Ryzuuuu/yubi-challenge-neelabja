"""Zero curves: bootstrapping from par yields, discounting, and Z-spreads.

Interpolation is linear in log discount factor (piecewise-flat instantaneous forwards).
That keeps discount factors positive and decreasing whenever forwards are positive, never
overshoots between pillars, and makes each bootstrap step depend only on earlier pillars,
so inputs are repriced exactly.
"""

from __future__ import annotations

import bisect
import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from .errors import MarketDataError, NoSolutionError, ValidationError
from .numerics import bisect_increasing, safeguarded_newton
from .pricing import BondContext


@dataclass(frozen=True)
class ParInstrument:
    """A benchmark bond assumed to trade at par: tenor in years, par yield, coupon frequency."""

    tenor: float
    par_yield: float
    frequency: int = 2


@dataclass(frozen=True)
class ZeroCurve:
    as_of: date
    times: tuple[float, ...]  # pillar times in ACT/365F years, strictly increasing
    log_dfs: tuple[float, ...]  # ln of the discount factor at each pillar

    def __post_init__(self) -> None:
        if not self.times or len(self.times) != len(self.log_dfs):
            raise MarketDataError("curve needs matching, non-empty times and discount factors")
        if any(t <= 0 for t in self.times):
            raise MarketDataError("curve pillar times must be positive")
        if any(b <= a for a, b in zip(self.times, self.times[1:], strict=False)):
            raise MarketDataError("curve pillar times must be strictly increasing")
        if not all(math.isfinite(x) for x in self.log_dfs):
            raise MarketDataError("curve discount factors must be finite and positive")

    def log_discount(self, t: float) -> float:
        if t <= 0:
            return 0.0
        times, logs = self.times, self.log_dfs
        if t <= times[0]:  # flat zero rate back to t = 0
            return logs[0] * t / times[0]
        i = bisect.bisect_left(times, t)
        if i == len(times):  # flat forward beyond the last pillar
            if len(times) == 1:
                return logs[0] * t / times[0]
            slope = (logs[-1] - logs[-2]) / (times[-1] - times[-2])
            return logs[-1] + slope * (t - times[-1])
        t0, t1 = times[i - 1], times[i]
        w = (t - t0) / (t1 - t0)
        return logs[i - 1] + w * (logs[i] - logs[i - 1])

    def discount(self, t: float) -> float:
        return math.exp(self.log_discount(t))

    def zero_rate(self, t: float) -> float:
        """Continuously compounded zero rate to time ``t``."""
        if t <= 0:
            t = self.times[0]
        return -self.log_discount(t) / t

    def forward_rate(self, t1: float, t2: float) -> float:
        if t2 <= t1:
            raise ValidationError("forward_rate needs t2 > t1")
        return (self.log_discount(t1) - self.log_discount(t2)) / (t2 - t1)


def _par_bond_value(curve_times: list[float], curve_logs: list[float], inst: ParInstrument,
                    log_df_last: float, as_of: date) -> float:
    """Value of the par instrument (per 100) with the last pillar set to ``log_df_last``."""
    trial = ZeroCurve(as_of, tuple([*curve_times, inst.tenor]),
                      tuple([*curve_logs, log_df_last]))
    periods = inst.tenor * inst.frequency
    if periods < 1:  # money-market instrument: simple interest paid at maturity
        return 100.0 * (1.0 + inst.par_yield * inst.tenor) * trial.discount(inst.tenor)
    n = round(periods)
    coupon = 100.0 * inst.par_yield / inst.frequency
    pv = [coupon * trial.discount(k / inst.frequency) for k in range(1, n + 1)]
    pv.append(100.0 * trial.discount(inst.tenor))
    return math.fsum(pv)


def bootstrap(as_of: date, instruments: Sequence[ParInstrument]) -> ZeroCurve:
    """Bootstrap a zero curve so every instrument prices to exactly 100.

    Instruments are sorted by tenor. Each step solves one unknown (the new pillar's
    discount factor) by bisection on a function that is increasing in it, so a solution
    exists for any positive par yield and is found to machine precision.
    """
    if not instruments:
        raise MarketDataError("cannot bootstrap a curve from no instruments")
    ordered = sorted(instruments, key=lambda x: x.tenor)
    seen: set[float] = set()
    for inst in ordered:
        if not (math.isfinite(inst.tenor) and inst.tenor > 0):
            raise MarketDataError(f"bad tenor {inst.tenor}")
        if not (math.isfinite(inst.par_yield) and -0.05 < inst.par_yield < 1.0):
            raise MarketDataError(f"par yield {inst.par_yield} out of range for tenor {inst.tenor}")
        if inst.frequency not in (1, 2, 4, 12):
            raise MarketDataError(f"bad frequency {inst.frequency} for tenor {inst.tenor}")
        periods = inst.tenor * inst.frequency
        if periods >= 1 and abs(periods - round(periods)) > 1e-9:
            raise MarketDataError(
                f"tenor {inst.tenor} is not a whole number of coupon periods at frequency "
                f"{inst.frequency}"
            )
        if inst.tenor in seen:
            raise MarketDataError(f"duplicate tenor {inst.tenor}")
        seen.add(inst.tenor)

    times: list[float] = []
    logs: list[float] = []
    for inst in ordered:
        def value_minus_par(log_df: float, inst: ParInstrument = inst) -> float:
            return _par_bond_value(times, logs, inst, log_df, as_of) - 100.0

        try:
            root = bisect_increasing(value_minus_par, -60.0, 5.0)
        except ArithmeticError as exc:
            raise MarketDataError(f"cannot bootstrap tenor {inst.tenor}: {exc}") from exc
        times.append(inst.tenor)
        logs.append(root)
    return ZeroCurve(as_of=as_of, times=tuple(times), log_dfs=tuple(logs))


def _curve_times(ctx: BondContext, curve: ZeroCurve) -> list[float]:
    offset = (ctx.settle - curve.as_of).days / 365
    if offset < 0:
        raise ValidationError(f"settlement {ctx.settle} is before the curve date {curve.as_of}")
    return [offset + t for t in ctx.t_actual]


def price_on_curve(ctx: BondContext, curve: ZeroCurve, z_spread: float = 0.0) -> float:
    """Dirty price per 100 discounting each flow on the curve plus a continuous spread."""
    times = _curve_times(ctx, curve)
    offset = (ctx.settle - curve.as_of).days / 365
    base = curve.log_discount(offset)  # discount from curve date to settlement removed
    pv = [
        a * math.exp(curve.log_discount(t) - base - z_spread * (t - offset))
        for a, t in zip(ctx.amounts, times, strict=True)
    ]
    return math.fsum(pv)


def z_spread(ctx: BondContext, curve: ZeroCurve, dirty: float) -> float:
    """Continuous spread over the curve that reproduces ``dirty`` (per 100)."""
    if not math.isfinite(dirty) or dirty <= 0:
        raise ValidationError(f"dirty price must be positive and finite, got {dirty}")
    times = _curve_times(ctx, curve)
    offset = (ctx.settle - curve.as_of).days / 365
    base = curve.log_discount(offset)
    taus = [t - offset for t in times]
    disc = [math.exp(curve.log_discount(t) - base) for t in times]

    def residual(z: float) -> tuple[float, float]:
        pv = [a * d * math.exp(-z * tau) for a, d, tau in zip(ctx.amounts, disc, taus, strict=True)]
        dpv = [-tau * v for v, tau in zip(pv, taus, strict=True)]
        return math.fsum(pv) - dirty, math.fsum(dpv)

    if max(taus) <= 0:
        raise NoSolutionError(f"{ctx.termsheet.id}: all cash flows are due at settlement")
    lo, hi = -1.0, 1.0
    while residual(hi)[0] > 0:
        hi *= 2
        if hi > 1e4:
            raise NoSolutionError(f"{ctx.termsheet.id}: price {dirty} needs a spread > 1e6 bp")
    while residual(lo)[0] < 0:
        lo *= 2
        if lo < -1e2:
            raise NoSolutionError(f"{ctx.termsheet.id}: price {dirty} needs a spread < -1e4 bp")
    return safeguarded_newton(residual, lo, hi, tol=1e-12 * max(1.0, dirty)).value
