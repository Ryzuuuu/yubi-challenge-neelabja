"""Cash-flow schedule generation.

Coupon dates are rolled backward from maturity on a fixed grid (``maturity - k periods``),
never by stepping from the previous date, so a 31st-of-month maturity does not drift to
the 28th after February. Accrual dates stay unadjusted; only payment dates move with the
holiday calendar. This matches SEBI's rule that a holiday shifts the payment, not the
interest calculation or later coupon dates.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import pairwise

from .calendars import get_calendar
from .dates import add_months, is_month_end
from .daycount import DayCount, year_fraction
from .errors import ValidationError
from .termsheet import CouponBasis, Stub, TermSheet

DECIMAL_PRECISION = 34  # IEEE 754 decimal128; fixed so results never depend on caller context
_MAX_PERIODS = 12 * 200


@dataclass(frozen=True)
class CashFlow:
    """One coupon period and what it pays, per unit of face value held."""

    accrual_start: date
    accrual_end: date  # scheduled (unadjusted) date; interest is computed to here
    payment_date: date  # business-day adjusted date the cash actually moves
    ref_start: date  # notional regular period containing this one (for stubs)
    ref_end: date
    notional: Decimal  # outstanding face during the period
    rate: Decimal
    coupon: Decimal
    principal: Decimal
    regular: bool
    length: Fraction  # period length measured in regular coupon periods

    @property
    def amount(self) -> Decimal:
        return self.coupon + self.principal


@dataclass(frozen=True)
class Schedule:
    termsheet: TermSheet
    flows: tuple[CashFlow, ...]

    def __len__(self) -> int:
        return len(self.flows)

    @property
    def total_principal(self) -> Decimal:
        return sum((f.principal for f in self.flows), Decimal(0))

    def period_index(self, settle: date) -> int:
        """Index of the period with accrual_start <= settle < accrual_end."""
        flows = self.flows
        if settle < flows[0].accrual_start:
            raise ValidationError(
                f"{self.termsheet.id}: settlement {settle} is before the first accrual date "
                f"{flows[0].accrual_start}"
            )
        lo, hi = 0, len(flows) - 1
        if settle >= flows[hi].accrual_end:
            raise ValidationError(
                f"{self.termsheet.id}: settlement {settle} is on or after maturity "
                f"{flows[hi].accrual_end}; no cash flows remain"
            )
        while lo < hi:  # binary search: O(log n) per lookup, schedules are sorted
            mid = (lo + hi) // 2
            if flows[mid].accrual_end <= settle:
                lo = mid + 1
            else:
                hi = mid
        return lo


def _grid(ts: TermSheet) -> list[date]:
    """Unadjusted coupon dates, ascending, ending at maturity."""
    maturity = ts.maturity_date
    if ts.is_zero_coupon:
        return [maturity]
    step = ts.months_per_period
    eom = ts.eom and is_month_end(maturity)
    out: list[date] = []
    for k in range(_MAX_PERIODS):
        d = add_months(maturity, -k * step, eom=eom)
        if ts.first_coupon_date is not None:
            if d < ts.first_coupon_date:
                raise ValidationError(
                    f"{ts.id}: first_coupon_date {ts.first_coupon_date} is not on the regular "
                    f"schedule rolled back from maturity {maturity}"
                )
            out.append(d)
            if d == ts.first_coupon_date:
                break
        else:
            if d <= ts.issue_date:
                break
            out.append(d)
    else:  # pragma: no cover - validation keeps tenors far below the cap
        raise ValidationError(f"{ts.id}: more than {_MAX_PERIODS} coupon periods")
    out.reverse()
    if ts.first_coupon_date is None and ts.stub is Stub.LONG_FIRST and len(out) >= 2:
        regular_first = add_months(maturity, -(len(out)) * step, eom=eom) == ts.issue_date
        if not regular_first:
            out.pop(0)  # merge the short front stub into the next period
    return out


def _notional_length(ts: TermSheet, start: date, end_index_from_maturity: int) -> Fraction:
    """Length of [start, grid end] in regular periods, by ICMA notional periods."""
    step = ts.months_per_period
    eom = ts.eom and is_month_end(ts.maturity_date)
    total = Fraction(0)
    j = end_index_from_maturity
    while True:
        n_end = add_months(ts.maturity_date, -j * step, eom=eom)
        n_start = add_months(ts.maturity_date, -(j + 1) * step, eom=eom)
        if n_end <= start:
            break
        covered_from = max(n_start, start)
        total += Fraction((n_end - covered_from).days, (n_end - n_start).days)
        if n_start <= start:
            break
        j += 1
    return total


def build_schedule(ts: TermSheet) -> Schedule:
    cal = get_calendar(ts.calendar)
    dates = _grid(ts)
    n = len(dates)
    step = ts.months_per_period
    eom = ts.eom and is_month_end(ts.maturity_date)
    coupon_dates = set(dates[:-1])
    amort = {a.on: a.fraction for a in ts.amortization}
    stray = sorted(d for d in amort if d not in coupon_dates)
    if stray:
        raise ValidationError(
            f"{ts.id}: amortization dates {[d.isoformat() for d in stray]} are not coupon dates"
        )

    flows: list[CashFlow] = []
    with localcontext() as ctx:
        ctx.prec = DECIMAL_PRECISION
        outstanding = ts.face_value
        start = ts.issue_date
        for i, end in enumerate(dates):
            from_maturity = n - 1 - i
            is_last = i == n - 1
            if ts.is_zero_coupon or i > 0:
                # Only the first period can be irregular: later ones run grid to grid.
                ref_start, regular, length = start, True, Fraction(1)
            else:
                ref_start = add_months(ts.maturity_date, -(from_maturity + 1) * step, eom=eom)
                regular = ref_start == start
                length = Fraction(1) if regular else _notional_length(ts, start, from_maturity)

            rate = ts.rate_for_period(start)
            if ts.is_zero_coupon or rate == 0:
                yf = Fraction(0)
            elif ts.day_count is DayCount.ACT_ACT_ICMA:
                yf = length / ts.frequency
            elif ts.coupon_basis is CouponBasis.PERIODIC and regular:
                yf = Fraction(1, ts.frequency)
            else:
                yf = year_fraction(
                    ts.day_count, start, end, ref_start=ref_start, ref_end=end,
                    frequency=ts.frequency, maturity=ts.maturity_date,
                )
            coupon = outstanding * rate * yf.numerator / yf.denominator

            if is_last:
                principal = outstanding * (1 + ts.redemption_premium)
                payment = cal.adjust(ts.maturity_date, ts.maturity_convention)
            else:
                principal = ts.face_value * amort.get(end, Decimal(0))
                payment = cal.adjust(end, ts.payment_convention)

            flows.append(CashFlow(
                accrual_start=start, accrual_end=end, payment_date=payment,
                ref_start=ref_start, ref_end=end, notional=outstanding, rate=rate,
                coupon=coupon, principal=principal, regular=regular, length=length,
            ))
            outstanding = Decimal(0) if is_last else outstanding - principal
            start = end

    for prev, cur in pairwise(flows):
        if cur.payment_date <= prev.payment_date:
            raise ValidationError(
                f"{ts.id}: payment dates {prev.payment_date} and {cur.payment_date} collide "
                "after holiday adjustment"
            )
    return Schedule(termsheet=ts, flows=tuple(flows))


def settlement_date(ts: TermSheet, trade_date: date) -> date:
    """Trade date plus the term sheet's settlement lag in business days (T+n)."""
    return get_calendar(ts.calendar).add_business_days(trade_date, ts.settlement_days)
