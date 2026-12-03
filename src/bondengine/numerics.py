"""Root finding shared by the yield, spread and curve solvers."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from .errors import ConvergenceError

MAX_ITERATIONS = 200


@dataclass(frozen=True)
class Root:
    value: float
    iterations: int


def safeguarded_newton(
    func: Callable[[float], tuple[float, float]],
    lo: float,
    hi: float,
    *,
    tol: float,
    guess: float | None = None,
    max_iterations: int = MAX_ITERATIONS,
) -> Root:
    """Root of a strictly decreasing function on a bracket [lo, hi].

    ``func(x)`` returns ``(value, derivative)``; the caller guarantees
    ``value(lo) >= 0 >= value(hi)``. Each step tries Newton and falls back to bisection
    when the Newton point leaves the bracket or the error has not halved, so the bracket
    shrinks every iteration and the method cannot diverge or cycle. Overflow inside
    ``func`` is treated as +inf (the function is decreasing, so that means "x too low").
    """
    x = guess if guess is not None and lo < guess < hi else 0.5 * (lo + hi)
    prev_err = math.inf
    for it in range(1, max_iterations + 1):
        try:
            err, slope = func(x)
        except (OverflowError, ZeroDivisionError):
            err, slope = math.inf, -math.inf
        if abs(err) <= tol:
            return Root(x, it)
        if err > 0:
            lo = x
        else:
            hi = x
        newton = x - err / slope if math.isfinite(err) and slope < 0 else math.nan
        x_next = newton if lo < newton < hi and abs(err) < 0.5 * prev_err else 0.5 * (lo + hi)
        prev_err = abs(err)
        if x_next == x or hi - lo <= 4 * math.ulp(max(1.0, abs(x))):
            return Root(x_next, it)
        x = x_next
    raise ConvergenceError(f"root not found in {max_iterations} iterations")  # pragma: no cover


def bisect_increasing(
    func: Callable[[float], float], lo: float, hi: float, *, iterations: int = 200
) -> float:
    """Root of an increasing function by plain bisection (used where no derivative exists)."""
    f_lo = func(lo)
    if f_lo > 0 or func(hi) < 0:
        raise ConvergenceError("bisection bracket does not contain a root")
    for _ in range(iterations):
        mid = 0.5 * (lo + hi)
        if mid in (lo, hi):
            break
        if func(mid) < 0:
            lo = mid
        else:
            hi = mid
    return 0.5 * (lo + hi)
