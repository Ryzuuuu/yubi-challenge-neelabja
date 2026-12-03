"""Shared fixtures and Hypothesis strategies.

The random term-sheet strategy is the out-of-sample generator: invariant tests run on
bonds nobody chose by hand, across every day count, frequency, yield convention and
calendar the engine supports.
"""

from __future__ import annotations

import os
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from hypothesis import HealthCheck, settings
from hypothesis import strategies as st

from bondengine.calendars import BusinessDayConvention
from bondengine.daycount import DayCount
from bondengine.termsheet import CouponBasis, Stub, TermSheet, YieldConvention

settings.register_profile(
    "ci", max_examples=300, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.register_profile(
    "dev", max_examples=60, deadline=None, suppress_health_check=[HealthCheck.too_slow]
)
settings.register_profile(
    "stress", max_examples=5000, deadline=None, suppress_health_check=list(HealthCheck)
)
settings.load_profile(os.environ.get("HYPOTHESIS_PROFILE", "dev"))


@st.composite
def term_sheets(draw: Any, *, allow_zero: bool = True) -> TermSheet:
    issue = draw(st.dates(min_value=date(2000, 1, 1), max_value=date(2035, 12, 31)))
    frequency = draw(st.sampled_from([0, 1, 2, 4, 12] if allow_zero else [1, 2, 4, 12]))
    years = draw(st.integers(min_value=1, max_value=30))
    extra_days = draw(st.integers(min_value=0, max_value=360))
    maturity = issue + timedelta(days=365 * years + extra_days)
    rate = Decimal(0) if frequency == 0 else Decimal(draw(st.integers(0, 2000))) / 10000
    day_count = draw(st.sampled_from(list(DayCount)))
    basis = draw(st.sampled_from(list(CouponBasis)))
    conv = draw(st.sampled_from(
        [YieldConvention.PERIODIC, YieldConvention.ANNUAL_ACT365, YieldConvention.CONTINUOUS]
    ))
    calendar = draw(st.sampled_from(["NONE", "WEEKENDS", "IN"]))
    bdc = draw(st.sampled_from(list(BusinessDayConvention)))
    return TermSheet(
        id="RAND",
        issue_date=issue,
        maturity_date=maturity,
        coupon_rate=rate,
        frequency=frequency,
        day_count=day_count,
        face_value=Decimal(draw(st.sampled_from([100, 1000, 100000, 1000000]))),
        coupon_basis=basis,
        calendar=calendar,
        payment_convention=bdc,
        maturity_convention=bdc,
        eom=draw(st.booleans()),
        stub=draw(st.sampled_from(list(Stub))),
        record_date_days=draw(st.sampled_from([0, 0, 15])),
        yield_convention=conv,
        final_period_simple=conv is YieldConvention.PERIODIC and draw(st.booleans()),
        redemption_premium=Decimal(draw(st.sampled_from([0, 0, 1, 5]))) / 100,
    )


def settle_inside(ts: TermSheet, fraction: float) -> date:
    """A settlement date ``fraction`` of the way from issue to maturity (never on maturity)."""
    span = (ts.maturity_date - ts.issue_date).days
    offset = min(int(span * fraction), span - 1)
    return ts.issue_date + timedelta(days=offset)
