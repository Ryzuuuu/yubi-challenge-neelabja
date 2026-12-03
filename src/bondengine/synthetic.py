"""Seeded generator of random, valid bonds for stress tests and benchmarks.

Uses NumPy's PCG64 so a seed reproduces the same universe on every machine. Bonds span
every day count, coupon basis, frequency, yield convention, calendar and stub type, plus
step-ups, amortisation, premiums and record dates, so stress runs exercise far more than
the hand-written samples.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import date, timedelta
from decimal import Decimal

import numpy as np

from .calendars import BusinessDayConvention
from .daycount import DayCount
from .errors import ValidationError
from .pricing import BondContext, build_context
from .schedule import build_schedule
from .termsheet import (
    Amortization,
    CouponBasis,
    CouponStep,
    Stub,
    TermSheet,
    YieldConvention,
)

_DAY_COUNTS = list(DayCount)
_BDCS = list(BusinessDayConvention)
_CONVENTIONS = [YieldConvention.PERIODIC, YieldConvention.ANNUAL_ACT365,
                YieldConvention.CONTINUOUS]


def random_termsheet(rng: np.random.Generator, ident: str) -> TermSheet:
    issue = date(2000, 1, 1) + timedelta(days=int(rng.integers(0, 365 * 35)))
    frequency = int(rng.choice([0, 1, 2, 4, 12], p=[0.05, 0.3, 0.4, 0.15, 0.1]))
    years = int(rng.integers(1, 31))
    maturity = issue + timedelta(days=365 * years + int(rng.integers(0, 360)))
    rate = Decimal(0) if frequency == 0 else Decimal(int(rng.integers(0, 1600))) / 10000
    steps: tuple[CouponStep, ...] = ()
    amort: tuple[Amortization, ...] = ()
    if frequency and rng.random() < 0.15:
        mid = issue + (maturity - issue) / 2
        steps = (CouponStep(mid, rate + Decimal(50) / 10000),)
    ts = TermSheet(
        id=ident,
        issue_date=issue,
        maturity_date=maturity,
        coupon_rate=rate,
        frequency=frequency,
        day_count=_DAY_COUNTS[int(rng.integers(len(_DAY_COUNTS)))],
        face_value=Decimal(int(rng.choice([100, 1000, 100000, 1000000]))),
        coupon_basis=CouponBasis.ACCRUAL if rng.random() < 0.4 else CouponBasis.PERIODIC,
        calendar=str(rng.choice(["NONE", "WEEKENDS", "IN"])),
        payment_convention=_BDCS[int(rng.integers(len(_BDCS)))],
        maturity_convention=_BDCS[int(rng.integers(len(_BDCS)))],
        eom=bool(rng.random() < 0.5),
        stub=Stub.LONG_FIRST if rng.random() < 0.2 else Stub.SHORT_FIRST,
        coupon_steps=steps,
        record_date_days=int(rng.choice([0, 15])),
        yield_convention=_CONVENTIONS[int(rng.integers(len(_CONVENTIONS)))],
        redemption_premium=Decimal(int(rng.choice([0, 0, 0, 2]))) / 100,
    )
    if frequency and rng.random() < 0.1:
        sched = build_schedule(ts)
        if len(sched.flows) >= 4:
            on = sched.flows[len(sched.flows) // 2].accrual_end
            amort = (Amortization(on, Decimal("0.25")),)
            ts = ts.with_changes(amortization=amort)
    return ts


def random_contexts(seed: int, count: int) -> Iterator[tuple[BondContext, float]]:
    """Yield ``count`` (context, yield) pairs; bonds that cannot be priced are redrawn."""
    rng = np.random.default_rng(np.random.PCG64(seed))
    made = 0
    attempt = 0
    while made < count:
        attempt += 1
        try:
            ts = random_termsheet(rng, f"SYN{attempt:07d}")
            sched = build_schedule(ts)
        except ValidationError:
            continue
        span = (ts.maturity_date - ts.issue_date).days
        settle = ts.issue_date + timedelta(days=int(rng.integers(0, span)))
        try:
            ctx = build_context(sched, settle)
        except ValidationError:
            continue  # e.g. settles after the final record date
        y = float(rng.uniform(-0.01, 0.25))
        made += 1
        yield ctx, y
