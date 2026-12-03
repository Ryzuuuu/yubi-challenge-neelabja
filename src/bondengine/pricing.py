"""Pricing: accrued interest, price from yield, yield from price, and risk measures.

All prices are quoted per 100 of the face value outstanding at settlement. Each pricing
call first builds a :class:`BondContext` for one (schedule, settlement date) pair: the
buyer's remaining cash flows with their discount times. The scalar kernels below and the
vectorised kernels in :mod:`bondengine.batch` both consume that context, so the two paths
cannot disagree about which flows exist or when they are paid.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, localcontext
from fractions import Fraction

from .daycount import DayCount, period_fraction, year_fraction
from .errors import ConvergenceError, NoSolutionError, ValidationError
from .schedule import DECIMAL_PRECISION, Schedule, _notional_length
from .termsheet import CouponBasis, TermSheet, YieldConvention

_MAX_SOLVER_ITERATIONS = 200
_PRICE_TOLERANCE = 1e-13  # relative to max(1, target price)
_CONTINUOUS_FLOOR = -1.0  # -100% continuously compounded: below this nothing is meaningful


@dataclass(frozen=True)
class AccruedInterest:
    per_100: float  # accrued per 100 of quoted face (negative when ex-interest)
    amount: Decimal  # accrued in currency per bond held (negative when ex-interest)
    elapsed_days: int
    ex_interest: bool


@dataclass(frozen=True)
class BondContext:
    """Everything needed to discount the buyer's remaining cash flows."""

    termsheet: TermSheet
    settle: date
    amounts: tuple[float, ...]  # per 100 of quoted face
    t_periodic: tuple[float, ...]  # years to each flow in street convention (periods / f)
    t_actual: tuple[float, ...]  # ACT/365 years to each payment date
    t_simple: tuple[float, ...]  # day-count years to each payment date
    accrued: AccruedInterest
    quote_notional: Decimal  # outstanding face of one bond for the buyer: the base of "per 100"
    next_index: int  # index in the schedule of the first flow the buyer receives

    @property
    def n_flows(self) -> int:
        return len(self.amounts)

    def times(self) -> tuple[float, ...]:
        conv = self.termsheet.yield_convention
        if conv is YieldConvention.PERIODIC:
            return self.t_periodic
        if conv is YieldConvention.SIMPLE:
            return self.t_simple
        return self.t_actual


@dataclass(frozen=True)
class PriceResult:
    clean: float
    dirty: float
    accrued: float
    yield_: float

    def settlement_amount(self, ctx: BondContext, units: int | Decimal = 1) -> Decimal:
        """Cash the buyer pays for ``units`` bonds, rounded to the currency's minor unit."""
        with localcontext() as dctx:
            dctx.prec = DECIMAL_PRECISION
            value = Decimal(repr(self.dirty)) / 100 * ctx.quote_notional * Decimal(units)
            return value.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class RiskMetrics:
    dirty: float
    macaulay_duration: float  # years, PV-weighted time to cash flows
    modified_duration: float  # -dP/dy / P
    convexity: float  # d2P/dy2 / P
    dv01: float  # price change per 100 face for a 1bp fall in yield
    yield_elasticity: float  # (dP/P) / (dy/y): price elasticity with respect to yield


# --------------------------------------------------------------------------------------
# Context construction
# --------------------------------------------------------------------------------------
def _elapsed_fraction(ts: TermSheet, sched: Schedule, idx: int, settle: date) -> Fraction:
    """Share of period ``idx`` elapsed at ``settle``, in the street-convention sense."""
    cf = sched.flows[idx]
    if ts.is_zero_coupon:
        return Fraction(0)
    if cf.regular:
        return period_fraction(
            ts.day_count, cf.accrual_start, settle, cf.accrual_end, ts.frequency,
            maturity=ts.maturity_date,
        )
    remaining = _notional_length(ts, settle, len(sched.flows) - 1 - idx)
    return (cf.length - remaining) / cf.length


def _accrued_amount(ts: TermSheet, sched: Schedule, idx: int, settle: date) -> Decimal:
    """Interest accrued in period ``idx`` up to ``settle``, per unit of original face."""
    cf = sched.flows[idx]
    if ts.is_zero_coupon or cf.coupon == 0:
        return Decimal(0)
    if ts.day_count is DayCount.ACT_ACT_ICMA or (
        ts.coupon_basis is CouponBasis.PERIODIC and cf.regular
    ):
        frac = _elapsed_fraction(ts, sched, idx, settle)
        return cf.coupon * frac.numerator / frac.denominator
    yf = year_fraction(
        ts.day_count, cf.accrual_start, settle, ref_start=cf.ref_start, ref_end=cf.accrual_end,
        frequency=ts.frequency, maturity=ts.maturity_date,
    )
    return cf.notional * cf.rate * yf.numerator / yf.denominator


def build_context(sched: Schedule, settle: date) -> BondContext:
    ts = sched.termsheet
    idx = sched.period_index(settle)
    flows = sched.flows
    cur = flows[idx]
    record_date = date.fromordinal(cur.accrual_end.toordinal() - ts.record_date_days)
    ex_interest = ts.record_date_days > 0 and settle > record_date

    with localcontext() as dctx:
        dctx.prec = DECIMAL_PRECISION
        accrued = _accrued_amount(ts, sched, idx, settle)
        first = idx
        quote_notional = cur.notional
        if ex_interest:
            if idx == len(flows) - 1:
                raise ValidationError(
                    f"{ts.id}: settlement {settle} is after the final record date {record_date}; "
                    "the buyer receives no cash flows"
                )
            accrued -= cur.coupon
            quote_notional = cur.notional - cur.principal
            first = idx + 1
        scale = Decimal(100) / quote_notional
        amounts = tuple(float(f.amount * scale) for f in flows[first:])
        accrued_per_100 = float(accrued * scale)

    elapsed = _elapsed_fraction(ts, sched, idx, settle)
    f = ts.frequency
    t_periodic: list[float] = []
    t_actual: list[float] = []
    t_simple: list[float] = []
    simple_dc = DayCount.ACT_365F if ts.day_count is DayCount.ACT_ACT_ICMA else ts.day_count
    periods = cur.length - elapsed * cur.length  # remaining length of the current period
    for j in range(first, len(flows)):
        cf = flows[j]
        if j > idx:
            periods += cf.length
        if ts.is_zero_coupon:
            dc = DayCount.ACT_ACT_ISDA if ts.day_count is DayCount.ACT_ACT_ICMA else ts.day_count
            t_periodic.append(float(year_fraction(dc, settle, cf.accrual_end,
                                                  maturity=ts.maturity_date)))
        else:
            t_periodic.append(float(periods / f))
        days = (cf.payment_date - settle).days
        if days < 0:
            raise ValidationError(
                f"{ts.id}: settlement {settle} is after the payment date {cf.payment_date}"
            )
        t_actual.append(days / 365)
        t_simple.append(float(year_fraction(simple_dc, settle, cf.payment_date)))

    return BondContext(
        termsheet=ts, settle=settle, amounts=amounts, t_periodic=tuple(t_periodic),
        t_actual=tuple(t_actual), t_simple=tuple(t_simple),
        accrued=AccruedInterest(
            per_100=accrued_per_100, amount=accrued,
            elapsed_days=(settle - cur.accrual_start).days, ex_interest=ex_interest,
        ),
        quote_notional=quote_notional, next_index=first,
    )


# --------------------------------------------------------------------------------------
# Scalar kernel
# --------------------------------------------------------------------------------------
def _uses_final_simple(ctx: BondContext) -> bool:
    ts = ctx.termsheet
    return (
        ts.final_period_simple
        and ts.yield_convention is YieldConvention.PERIODIC
        and ctx.n_flows == 1
    )


def yield_floor(ctx: BondContext) -> float:
    """Lowest yield at which the discount factors are defined."""
    ts = ctx.termsheet
    conv = ts.yield_convention
    if conv is YieldConvention.CONTINUOUS:
        return _CONTINUOUS_FLOOR
    if conv is YieldConvention.ANNUAL_ACT365:
        return -1.0
    times = ctx.times()
    if conv is YieldConvention.SIMPLE or _uses_final_simple(ctx):
        t_max = max(times)
        return -1.0 / t_max if t_max > 0 else -math.inf
    return -float(ts.compounding)


def price_and_derivatives(ctx: BondContext, y: float) -> tuple[float, float, float]:
    """Dirty price per 100 and its first two derivatives with respect to yield.

    Sums use ``math.fsum`` (exactly rounded), so the result does not depend on the order
    of the cash flows. Raises OverflowError when ``y`` is so close to the floor that the
    discount factors overflow; the solver treats that as an infinitely high price.
    """
    ts = ctx.termsheet
    conv = ts.yield_convention
    times = ctx.times()
    amounts = ctx.amounts
    pv: list[float] = []
    d1: list[float] = []
    d2: list[float] = []
    if conv is YieldConvention.SIMPLE or _uses_final_simple(ctx):
        for a, t in zip(amounts, times, strict=True):
            base = 1.0 + y * t
            if base <= 0:
                raise OverflowError("simple-yield discount base is not positive")
            pv.append(a / base)
            d1.append(-a * t / base**2)
            d2.append(2.0 * a * t * t / base**3)
    elif conv is YieldConvention.PERIODIC:
        m = float(ts.compounding)
        base = 1.0 + y / m
        if base <= 0:
            raise OverflowError("periodic discount base is not positive")
        for a, t in zip(amounts, times, strict=True):
            e = t * m
            df = base ** (-e)
            pv.append(a * df)
            d1.append(-a * t * df / base)
            d2.append(a * t * (e + 1.0) / m * df / (base * base))
    elif conv is YieldConvention.ANNUAL_ACT365:
        base = 1.0 + y
        if base <= 0:
            raise OverflowError("annual discount base is not positive")
        for a, t in zip(amounts, times, strict=True):
            df = base ** (-t)
            pv.append(a * df)
            d1.append(-a * t * df / base)
            d2.append(a * t * (t + 1.0) * df / (base * base))
    else:  # CONTINUOUS
        for a, t in zip(amounts, times, strict=True):
            df = math.exp(-y * t)
            pv.append(a * df)
            d1.append(-a * t * df)
            d2.append(a * t * t * df)
    return math.fsum(pv), math.fsum(d1), math.fsum(d2)


def dirty_price(ctx: BondContext, y: float) -> float:
    if not math.isfinite(y):
        raise ValidationError(f"yield must be finite, got {y}")
    if y <= yield_floor(ctx):
        raise ValidationError(
            f"yield {y} is at or below the floor {yield_floor(ctx)} for "
            f"{ctx.termsheet.yield_convention.value} compounding"
        )
    return price_and_derivatives(ctx, y)[0]


def price_from_yield(ctx: BondContext, y: float) -> PriceResult:
    dirty = dirty_price(ctx, y)
    accrued = ctx.accrued.per_100
    return PriceResult(clean=dirty - accrued, dirty=dirty, accrued=accrued, yield_=y)


def _safe_price(ctx: BondContext, y: float) -> float:
    try:
        return price_and_derivatives(ctx, y)[0]
    except (OverflowError, ZeroDivisionError):
        return math.inf


@dataclass(frozen=True)
class SolveResult:
    value: float
    iterations: int


def solve_yield(ctx: BondContext, target_dirty: float, guess: float | None = None) -> SolveResult:
    """Yield that reproduces ``target_dirty`` (per 100).

    Price is strictly decreasing in yield (all flows positive), so the root is unique.
    The solver keeps a bracket [lo, hi] that always contains it and takes Newton steps
    with the analytic derivative, falling back to bisection whenever a step leaves the
    bracket or fails to halve the error. Bisection alone guarantees termination.
    """
    if not math.isfinite(target_dirty) or target_dirty <= 0:
        raise ValidationError(f"dirty price must be a positive finite number, got {target_dirty}")
    if max(ctx.times()) <= 0:
        raise NoSolutionError(f"{ctx.termsheet.id}: all cash flows are due at settlement")
    floor = yield_floor(ctx)

    # Upper end: price falls towards 0 as the yield grows.
    hi = 0.1
    while _safe_price(ctx, hi) > target_dirty:
        hi = hi * 2.0 + 1.0
        if hi > 1e6:
            raise NoSolutionError(f"{ctx.termsheet.id}: price {target_dirty} needs a yield > 1e8%")
    # Lower end: halve the distance to the floor until the price is high enough. Every
    # floor is finite here (a simple-yield floor is only infinite when all t are 0).
    lo = 0.0
    gap = lo - floor
    while _safe_price(ctx, lo) < target_dirty and gap > 0:
        gap /= 2.0
        lo = floor + gap
    if _safe_price(ctx, lo) < target_dirty:
        raise NoSolutionError(
            f"{ctx.termsheet.id}: dirty price {target_dirty} is above the highest price any "
            f"admissible yield gives ({_safe_price(ctx, lo):.10g} at y={lo:.6g})"
        )

    y = guess if guess is not None and lo < guess < hi else 0.5 * (lo + hi)
    tol = _PRICE_TOLERANCE * max(1.0, target_dirty)
    prev_err = math.inf
    for it in range(1, _MAX_SOLVER_ITERATIONS + 1):
        try:
            p, dp, _ = price_and_derivatives(ctx, y)
        except (OverflowError, ZeroDivisionError):
            p, dp = math.inf, -math.inf
        err = p - target_dirty
        if abs(err) <= tol:
            return SolveResult(y, it)
        if err > 0:
            lo = y
        else:
            hi = y
        newton = y - err / dp if math.isfinite(err) and dp < 0 else math.nan
        if lo < newton < hi and abs(err) < 0.5 * prev_err:
            y_next = newton
        else:
            y_next = 0.5 * (lo + hi)
        prev_err = abs(err)
        if y_next == y or hi - lo <= 4 * math.ulp(max(1.0, abs(y))):
            return SolveResult(y_next, it)
        y = y_next
    raise ConvergenceError(  # pragma: no cover - bisection converges in < 1100 steps
        f"{ctx.termsheet.id}: yield solver did not converge in {_MAX_SOLVER_ITERATIONS} steps"
    )


def yield_from_price(ctx: BondContext, clean_price: float) -> float:
    if not math.isfinite(clean_price) or clean_price <= 0:
        raise ValidationError(f"clean price must be a positive finite number, got {clean_price}")
    return solve_yield(ctx, clean_price + ctx.accrued.per_100).value


def flow_present_values(ctx: BondContext, y: float) -> list[float]:
    """Present value of each remaining cash flow (per 100) at yield ``y``."""
    ts = ctx.termsheet
    conv = ts.yield_convention
    times = ctx.times()
    pairs = zip(ctx.amounts, times, strict=True)
    if conv is YieldConvention.SIMPLE or _uses_final_simple(ctx):
        return [a / (1.0 + y * t) for a, t in pairs]
    if conv is YieldConvention.PERIODIC:
        m = float(ts.compounding)
        return [a * (1.0 + y / m) ** (-t * m) for a, t in pairs]
    if conv is YieldConvention.ANNUAL_ACT365:
        return [a * (1.0 + y) ** (-t) for a, t in pairs]
    return [a * math.exp(-y * t) for a, t in pairs]


def risk_metrics(ctx: BondContext, y: float) -> RiskMetrics:
    p = dirty_price(ctx, y)
    _, dp, d2p = price_and_derivatives(ctx, y)
    pvs = flow_present_values(ctx, y)
    macaulay = math.fsum(v * t for v, t in zip(pvs, ctx.times(), strict=True)) / p
    modified = -dp / p
    return RiskMetrics(
        dirty=p,
        macaulay_duration=macaulay,
        modified_duration=modified,
        convexity=d2p / p,
        dv01=-dp * 1e-4,
        yield_elasticity=-modified * y,
    )
