"""Vectorised pricing and yield solving for many bonds at once.

Contexts (one per bond and settlement date) are compiled into dense, zero-padded NumPy
matrices grouped by yield convention. A price evaluation is then a handful of array
operations over (bonds x flows); the yield solver runs the same safeguarded Newton /
bisection as the scalar path, element-wise, with a per-bond convergence mask.

Results agree with the scalar reference path to ~1e-12 (prices) and ~1e-10 (yields);
they are not bit-identical because NumPy's pairwise summation differs from ``math.fsum``.
Both paths are deterministic on their own: the same inputs give the same bits.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

from .pricing import BondContext, _uses_final_simple, yield_floor
from .termsheet import YieldConvention

FloatArray = NDArray[np.float64]

_PERIODIC, _ANNUAL, _CONTINUOUS, _SIMPLE = 0, 1, 2, 3
_PRICE_TOLERANCE = 1e-13
_MAX_ITERATIONS = 200


@dataclass(frozen=True)
class _Group:
    kind: int
    index: NDArray[np.intp]  # positions of these bonds in the book
    amounts: FloatArray  # (n, k), zero padded
    times: FloatArray  # (n, k)
    compounding: FloatArray  # (n, 1), only used by PERIODIC


@dataclass(frozen=True)
class BatchBook:
    ids: tuple[str, ...]
    accrued: FloatArray  # (n,)
    floor: FloatArray  # (n,)
    groups: tuple[_Group, ...]

    @property
    def size(self) -> int:
        return len(self.ids)


def _kind(ctx: BondContext) -> int:
    conv = ctx.termsheet.yield_convention
    if conv is YieldConvention.SIMPLE or _uses_final_simple(ctx):
        return _SIMPLE
    return {
        YieldConvention.PERIODIC: _PERIODIC,
        YieldConvention.ANNUAL_ACT365: _ANNUAL,
        YieldConvention.CONTINUOUS: _CONTINUOUS,
    }[conv]


def compile_book(contexts: Sequence[BondContext]) -> BatchBook:
    n = len(contexts)
    kinds = np.fromiter((_kind(c) for c in contexts), dtype=np.int8, count=n)
    flows = np.fromiter((c.n_flows for c in contexts), dtype=np.int64, count=n)
    # Bucket by convention and by flow count rounded up to a power of two, so padding
    # wastes at most half of any row (a 30y monthly bond must not pad a 2y annual one).
    buckets = np.ceil(np.log2(np.maximum(flows, 1))).astype(np.int64)
    groups: list[_Group] = []
    keys = sorted({(int(k), int(b)) for k, b in zip(kinds, buckets, strict=True)})
    for kind, bucket in keys:
        idx = np.flatnonzero((kinds == kind) & (buckets == bucket))
        width = int(flows[idx].max())
        amounts = np.zeros((idx.size, width))
        times = np.zeros((idx.size, width))
        comp = np.ones((idx.size, 1))
        for row, i in enumerate(idx):
            ctx = contexts[int(i)]
            amounts[row, : ctx.n_flows] = ctx.amounts
            times[row, : ctx.n_flows] = ctx.times()
            comp[row, 0] = ctx.termsheet.compounding
        groups.append(_Group(kind, idx, amounts, times, comp))
    return BatchBook(
        ids=tuple(c.termsheet.id for c in contexts),
        accrued=np.array([c.accrued.per_100 for c in contexts], dtype=np.float64),
        floor=np.array([yield_floor(c) for c in contexts], dtype=np.float64),
        groups=tuple(groups),
    )


def dirty_and_slope(book: BatchBook, y: FloatArray) -> tuple[FloatArray, FloatArray]:
    """Dirty prices per 100 and dP/dy for every bond at yields ``y`` (shape (n,))."""
    price = np.empty(book.size)
    slope = np.empty(book.size)
    with np.errstate(over="ignore", invalid="ignore", divide="ignore"):
        for g in book.groups:
            yy = y[g.index][:, None]
            a, t = g.amounts, g.times
            if g.kind == _PERIODIC:
                m = g.compounding
                base = 1.0 + yy / m
                df = np.exp(-(t * m) * np.log(base))
                p = (a * df).sum(axis=1)
                dp = (-a * t * df / base).sum(axis=1)
            elif g.kind == _ANNUAL:
                base = 1.0 + yy
                df = np.exp(-t * np.log(base))
                p = (a * df).sum(axis=1)
                dp = (-a * t * df / base).sum(axis=1)
            elif g.kind == _CONTINUOUS:
                df = np.exp(-yy * t)
                p = (a * df).sum(axis=1)
                dp = (-a * t * df).sum(axis=1)
            else:
                base = 1.0 + yy * t
                p = (a / base).sum(axis=1)
                dp = (-a * t / (base * base)).sum(axis=1)
            bad = ~np.isfinite(p) | (yy[:, 0] <= book.floor[g.index])
            p[bad] = np.inf
            dp[bad] = -np.inf
            price[g.index] = p
            slope[g.index] = dp
    return price, slope


def price_batch(book: BatchBook, yields: FloatArray) -> FloatArray:
    """Clean prices per 100 at the given yields."""
    y = np.asarray(yields, dtype=np.float64)
    if y.shape != (book.size,):
        raise ValueError(f"expected {book.size} yields, got shape {y.shape}")
    dirty, _ = dirty_and_slope(book, y)
    return dirty - book.accrued


@dataclass(frozen=True)
class BatchYields:
    yields: FloatArray  # NaN where no yield reproduces the price
    iterations: int
    solved: NDArray[np.bool_]


def yield_batch(book: BatchBook, clean_prices: FloatArray) -> BatchYields:
    clean = np.asarray(clean_prices, dtype=np.float64)
    if clean.shape != (book.size,):
        raise ValueError(f"expected {book.size} prices, got shape {clean.shape}")
    target = clean + book.accrued
    feasible = np.isfinite(target) & (target > 0)
    n = book.size

    hi = np.full(n, 0.1)
    for _ in range(64):
        p, _ = dirty_and_slope(book, hi)
        grow = feasible & (p > target)
        if not grow.any():
            break
        hi = np.where(grow, hi * 2.0 + 1.0, hi)
    feasible &= hi <= 1e6

    # Step down from 0 in doubling steps without crossing the floor (see pricing.solve_yield).
    lo = np.zeros(n)
    step = np.full(n, 0.01)
    for _ in range(1100):
        p, _ = dirty_and_slope(book, lo)
        need = feasible & (p < target)
        if not need.any():
            break
        nxt = lo - step
        nxt = np.where(nxt <= book.floor, book.floor + (lo - book.floor) / 2.0, nxt)
        moved = need & (nxt < lo) & (nxt > book.floor)
        if not moved.any():
            break
        lo = np.where(moved, nxt, lo)
        step = np.where(moved, step * 2.0, step)
    p_lo, _ = dirty_and_slope(book, lo)
    feasible &= p_lo >= target

    x = lo.copy()  # left start: monotone Newton convergence for convex decreasing price
    tol = _PRICE_TOLERANCE * np.maximum(1.0, np.where(feasible, target, 1.0))
    prev = np.full(n, np.inf)
    done = ~feasible
    iterations = 0
    for iterations in range(1, _MAX_ITERATIONS + 1):  # noqa: B007 - reported to the caller
        p, dp = dirty_and_slope(book, x)
        err = p - target
        done |= np.abs(err) <= tol
        active = ~done
        if not active.any():
            break
        lo = np.where(active & (err > 0), x, lo)
        hi = np.where(active & (err <= 0), x, hi)
        with np.errstate(invalid="ignore", divide="ignore"):
            newton = x - err / dp
        ok = active & np.isfinite(err) & (newton > lo) & (newton < hi) & (np.abs(err) < 0.5 * prev)
        x_next = np.where(ok, newton, 0.5 * (lo + hi))
        width_done = active & (hi - lo <= 4 * np.spacing(np.maximum(1.0, np.abs(x))))
        prev = np.where(active, np.abs(err), prev)
        x = np.where(active, x_next, x)
        done |= width_done
    return BatchYields(yields=np.where(feasible, x, np.nan), iterations=iterations,
                       solved=feasible)
