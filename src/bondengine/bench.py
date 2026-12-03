"""Micro-benchmarks with the environment they ran in.

Timings use ``time.perf_counter_ns``. Latency is reported as percentiles over individual
calls (after a warm-up); throughput as the best of several runs, which filters out
scheduler noise rather than averaging it in.
"""

from __future__ import annotations

import os
import platform
import statistics
import sys
import time
from collections.abc import Callable, Sequence
from functools import partial
from typing import Any

import numpy as np

from .batch import compile_book, price_batch, yield_batch
from .pricing import BondContext, price_from_yield, yield_from_price


def environment() -> dict[str, Any]:
    return {
        "python": sys.version.split()[0],
        "numpy": np.__version__,
        "platform": platform.platform(),
        "machine": platform.machine(),
        "processor": platform.processor() or "unknown",
        "cpu_count": os.cpu_count(),
    }


def _percentiles(samples_ns: Sequence[int]) -> dict[str, float]:
    us = sorted(s / 1000 for s in samples_ns)
    q = statistics.quantiles(us, n=100, method="inclusive")
    return {"p50_us": q[49], "p95_us": q[94], "p99_us": q[98], "max_us": us[-1],
            "calls": len(us)}


def _time_calls(fn: Callable[[], Any], calls: int) -> list[int]:
    out = []
    for _ in range(calls):
        t0 = time.perf_counter_ns()
        fn()
        out.append(time.perf_counter_ns() - t0)
    return out


def scalar_latency(contexts: Sequence[BondContext], yields: Sequence[float],
                   calls: int) -> dict[str, Any]:
    n = len(contexts)
    prices = [price_from_yield(c, y).clean for c, y in zip(contexts, yields, strict=True)]
    for i in range(min(n, 200)):  # warm-up
        yield_from_price(contexts[i], prices[i])
    price_ns: list[int] = []
    yield_ns: list[int] = []
    for k in range(calls):
        i = k % n
        ctx, y, p = contexts[i], yields[i], prices[i]
        price_ns += _time_calls(partial(price_from_yield, ctx, y), 1)
        yield_ns += _time_calls(partial(yield_from_price, ctx, p), 1)
    return {"price_from_yield": _percentiles(price_ns),
            "yield_from_price": _percentiles(yield_ns)}


def batch_throughput(contexts: Sequence[BondContext], yields: np.ndarray,
                     repeats: int = 3) -> dict[str, Any]:
    t0 = time.perf_counter()
    book = compile_book(contexts)
    compile_s = time.perf_counter() - t0
    best_price, best_yield, iterations = float("inf"), float("inf"), 0
    clean = price_batch(book, yields)
    for _ in range(repeats):
        t0 = time.perf_counter()
        price_batch(book, yields)
        best_price = min(best_price, time.perf_counter() - t0)
        t0 = time.perf_counter()
        res = yield_batch(book, clean)
        best_yield = min(best_yield, time.perf_counter() - t0)
        iterations = res.iterations
    n = len(contexts)
    return {
        "bonds": n,
        "avg_cash_flows": float(np.mean([c.n_flows for c in contexts])),
        "compile_seconds": compile_s,
        "prices_per_second": n / best_price,
        "yields_per_second": n / best_yield,
        "solver_iterations": iterations,
    }
