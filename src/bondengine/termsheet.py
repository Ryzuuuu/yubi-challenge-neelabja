"""Term sheet: the immutable, validated description of a bond.

A term sheet holds rules, not cash flows. Cash flows are always derived from it by
:mod:`bondengine.schedule`, so there is no way to price a bond whose flows disagree with
its stated conventions.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, fields, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from enum import Enum, StrEnum
from typing import Any

from .calendars import BusinessDayConvention, get_calendar
from .daycount import DayCount
from .errors import ValidationError

VALID_FREQUENCIES = (0, 1, 2, 4, 12)  # 0 = zero coupon


class CouponBasis(StrEnum):
    """How a period's coupon amount is computed.

    PERIODIC: rate / frequency for every regular period (ICMA, 30/360 bonds); irregular
    stubs use the day count. ACCRUAL: rate x year fraction of the period, so amounts vary
    with the number of days (SEBI Actual/Actual, ACT/365F money-market style bonds).
    """

    PERIODIC = "PERIODIC"
    ACCRUAL = "ACCRUAL"


class YieldConvention(StrEnum):
    PERIODIC = "PERIODIC"  # street / ICMA: (1 + y/m)^-(periods), time in coupon periods
    ANNUAL_ACT365 = "ANNUAL_ACT365"  # XIRR: (1 + y)^-(days/365) to each actual payment date
    CONTINUOUS = "CONTINUOUS"  # exp(-y t), t = days/365
    SIMPLE = "SIMPLE"  # 1 / (1 + y t), t by the bond's day count (money market)


class Stub(StrEnum):
    SHORT_FIRST = "SHORT_FIRST"
    LONG_FIRST = "LONG_FIRST"


@dataclass(frozen=True)
class Amortization:
    """A scheduled partial redemption: ``fraction`` of the original face, paid on ``on``."""

    on: date
    fraction: Decimal


@dataclass(frozen=True)
class CouponStep:
    """From periods starting on or after ``effective``, the coupon rate becomes ``rate``."""

    effective: date
    rate: Decimal


@dataclass(frozen=True)
class TermSheet:
    id: str
    issue_date: date
    maturity_date: date
    coupon_rate: Decimal
    frequency: int
    day_count: DayCount
    face_value: Decimal = Decimal(100)
    coupon_basis: CouponBasis = CouponBasis.PERIODIC
    calendar: str = "NONE"
    payment_convention: BusinessDayConvention = BusinessDayConvention.UNADJUSTED
    maturity_convention: BusinessDayConvention = BusinessDayConvention.UNADJUSTED
    eom: bool = True
    first_coupon_date: date | None = None
    stub: Stub = Stub.SHORT_FIRST
    coupon_steps: tuple[CouponStep, ...] = ()
    amortization: tuple[Amortization, ...] = ()
    redemption_premium: Decimal = Decimal(0)
    record_date_days: int = 0
    settlement_days: int = 0
    yield_convention: YieldConvention = YieldConvention.PERIODIC
    yield_frequency: int | None = None
    final_period_simple: bool = False
    currency: str = "INR"
    market: str = "CUSTOM"
    rating: str = "NR"  # credit bucket for peer comparisons (SOV, AAA, AA+, ...), not pricing

    def __post_init__(self) -> None:
        problems = _validate(self)
        if problems:
            raise ValidationError([f"{self.id or '<no id>'}: {p}" for p in problems])

    @property
    def is_zero_coupon(self) -> bool:
        return self.frequency == 0

    @property
    def months_per_period(self) -> int:
        return 12 // self.frequency if self.frequency else 0

    @property
    def compounding(self) -> int:
        """Compounding frequency for PERIODIC yields (defaults to the coupon frequency)."""
        if self.yield_frequency is not None:
            return self.yield_frequency
        return self.frequency or 1

    def rate_for_period(self, accrual_start: date) -> Decimal:
        rate = self.coupon_rate
        for step in self.coupon_steps:  # sorted by validation
            if accrual_start >= step.effective:
                rate = step.rate
        return rate

    def with_changes(self, **changes: Any) -> TermSheet:
        return replace(self, **changes)


def _finite_decimal(value: Decimal) -> bool:
    try:
        return value.is_finite()
    except (AttributeError, InvalidOperation):
        return False


def _validate(ts: TermSheet) -> list[str]:  # noqa: PLR0912 - one flat list of independent checks
    p: list[str] = []
    if not ts.id or not ts.id.strip():
        p.append("id must be a non-empty string")
    if not ts.rating:
        p.append("rating must be a non-empty label (use NR when unrated)")
    if ts.issue_date >= ts.maturity_date:
        p.append(f"issue_date {ts.issue_date} must be before maturity_date {ts.maturity_date}")
    if ts.frequency not in VALID_FREQUENCIES:
        p.append(f"frequency must be one of {VALID_FREQUENCIES}, got {ts.frequency}")
    if not _finite_decimal(ts.face_value) or ts.face_value <= 0:
        p.append("face_value must be a positive finite number")
    if not _finite_decimal(ts.coupon_rate) or not (Decimal(0) <= ts.coupon_rate < 1):
        p.append("coupon_rate must be in [0, 1) (0.0895 means 8.95%)")
    if ts.frequency == 0 and ts.coupon_rate != 0:
        p.append("a zero-coupon bond (frequency 0) must have coupon_rate 0")
    if ts.frequency == 0 and (ts.coupon_steps or ts.amortization or ts.first_coupon_date):
        p.append("zero-coupon bonds cannot have coupon steps, amortization or a first coupon")
    if not _finite_decimal(ts.redemption_premium) or not (
        Decimal(0) <= ts.redemption_premium <= 1
    ):
        p.append("redemption_premium must be in [0, 1]")
    if not 0 <= ts.record_date_days <= 60:
        p.append("record_date_days must be in [0, 60]")
    if not 0 <= ts.settlement_days <= 10:
        p.append("settlement_days must be in [0, 10]")
    if ts.yield_frequency is not None and ts.yield_frequency not in (1, 2, 4, 12):
        p.append("yield_frequency must be 1, 2, 4 or 12")
    if ts.first_coupon_date is not None and not (
        ts.issue_date < ts.first_coupon_date <= ts.maturity_date
    ):
        p.append("first_coupon_date must fall after issue_date and on or before maturity_date")
    try:
        get_calendar(ts.calendar)
    except ValidationError as exc:
        p.append(str(exc))

    previous: date | None = None
    for step in ts.coupon_steps:
        if not _finite_decimal(step.rate) or not (Decimal(0) <= step.rate < 1):
            p.append(f"coupon step {step.effective}: rate must be in [0, 1)")
        if not ts.issue_date <= step.effective < ts.maturity_date:
            p.append(f"coupon step {step.effective}: must fall in [issue_date, maturity_date)")
        if previous is not None and step.effective <= previous:
            p.append("coupon_steps must be in strictly increasing date order")
        previous = step.effective

    total = Decimal(0)
    previous = None
    for am in ts.amortization:
        if not _finite_decimal(am.fraction) or not (Decimal(0) < am.fraction < 1):
            p.append(f"amortization {am.on}: fraction must be in (0, 1)")
        else:
            total += am.fraction
        if not ts.issue_date < am.on < ts.maturity_date:
            p.append(f"amortization {am.on}: must fall strictly between issue and maturity")
        if previous is not None and am.on <= previous:
            p.append("amortization must be in strictly increasing date order")
        previous = am.on
    if total >= 1:
        p.append("amortization fractions must sum to less than 1 (the rest is paid at maturity)")

    if ts.yield_convention is YieldConvention.SIMPLE and ts.final_period_simple:
        p.append("final_period_simple only applies to PERIODIC yields")
    return p


# --------------------------------------------------------------------------------------
# Market presets: the conventions a desk would assume for each market unless the term
# sheet says otherwise. Any field can still be overridden explicitly.
# --------------------------------------------------------------------------------------
BDC = BusinessDayConvention

PRESETS: dict[str, dict[str, Any]] = {
    # SEBI-listed non-convertible debentures / corporate bonds
    "INR_CORPORATE": {
        "day_count": DayCount.ACT_ACT_SEBI,
        "coupon_basis": CouponBasis.ACCRUAL,
        "calendar": "IN",
        "payment_convention": BDC.FOLLOWING,
        "maturity_convention": BDC.PRECEDING,
        "eom": False,
        "record_date_days": 15,
        "settlement_days": 1,
        "yield_convention": YieldConvention.ANNUAL_ACT365,
        "currency": "INR",
    },
    # Government of India dated securities
    "INR_GSEC": {
        "day_count": DayCount.THIRTY_E_360,
        "coupon_basis": CouponBasis.PERIODIC,
        "frequency": 2,
        "calendar": "IN",
        "payment_convention": BDC.FOLLOWING,
        "maturity_convention": BDC.PRECEDING,
        "eom": False,
        "record_date_days": 0,
        "settlement_days": 1,
        "yield_convention": YieldConvention.PERIODIC,
        "currency": "INR",
    },
    # Government of India treasury bills (discount instruments)
    "INR_TBILL": {
        "day_count": DayCount.ACT_365F,
        "coupon_basis": CouponBasis.PERIODIC,
        "frequency": 0,
        "coupon_rate": Decimal(0),
        "calendar": "IN",
        "payment_convention": BDC.FOLLOWING,
        "maturity_convention": BDC.FOLLOWING,
        "settlement_days": 1,
        "yield_convention": YieldConvention.SIMPLE,
        "currency": "INR",
    },
    "US_TREASURY": {
        "day_count": DayCount.ACT_ACT_ICMA,
        "coupon_basis": CouponBasis.PERIODIC,
        "frequency": 2,
        "calendar": "WEEKENDS",
        "payment_convention": BDC.FOLLOWING,
        "maturity_convention": BDC.FOLLOWING,
        "settlement_days": 1,
        "yield_convention": YieldConvention.PERIODIC,
        "final_period_simple": True,
        "currency": "USD",
    },
    # Reproduces Microsoft Excel's PRICE/YIELD/ACCRINT semantics (basis 0 by default)
    "EXCEL": {
        "day_count": DayCount.THIRTY_360_US,
        "coupon_basis": CouponBasis.PERIODIC,
        "calendar": "NONE",
        "payment_convention": BDC.UNADJUSTED,
        "maturity_convention": BDC.UNADJUSTED,
        "eom": True,
        "settlement_days": 0,
        "yield_convention": YieldConvention.PERIODIC,
        "final_period_simple": True,
        "currency": "USD",
    },
}

_FIELD_NAMES = {f.name for f in fields(TermSheet)}
_REQUIRED = {"id", "issue_date", "maturity_date"}


def _to_decimal(name: str, value: Any) -> Decimal:
    if isinstance(value, bool):
        raise ValidationError(f"{name}: expected a number, got a boolean")
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValidationError(f"{name}: must be finite")
        value = repr(value)  # shortest round-trip text, avoids binary artefacts
    try:
        out = Decimal(str(value))
    except (InvalidOperation, ValueError) as exc:
        raise ValidationError(f"{name}: not a number: {value!r}") from exc
    if not out.is_finite():
        raise ValidationError(f"{name}: must be finite")
    return out


def _to_date(name: str, value: Any) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise ValidationError(f"{name}: expected an ISO date (YYYY-MM-DD), got {value!r}") from exc


def _to_int(name: str, value: Any) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, Decimal, str)):
        raise ValidationError(f"{name}: expected an integer, got {value!r}")
    try:
        dec = Decimal(str(value))
    except InvalidOperation as exc:
        raise ValidationError(f"{name}: expected an integer, got {value!r}") from exc
    if dec != dec.to_integral_value():
        raise ValidationError(f"{name}: expected an integer, got {value!r}")
    return int(dec)


def _to_bool(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ValidationError(f"{name}: expected true or false, got {value!r}")
    return value


def _to_enum(enum_cls: type[Enum], name: str, value: Any) -> Any:
    try:
        return enum_cls(value)
    except ValueError:
        allowed = [e.value for e in enum_cls]
        raise ValidationError(f"{name}: {value!r} is not one of {allowed}") from None


def termsheet_from_dict(raw: dict[str, Any]) -> TermSheet:
    """Build a term sheet from parsed JSON, applying the market preset first.

    Unknown keys are rejected rather than ignored, so a typo such as ``"coupon"`` for
    ``"coupon_rate"`` fails loudly instead of silently pricing a zero-coupon bond.
    """
    if not isinstance(raw, dict):
        raise ValidationError("term sheet must be a JSON object")
    unknown = set(raw) - _FIELD_NAMES
    if unknown:
        raise ValidationError(f"{raw.get('id', '<no id>')}: unknown fields {sorted(unknown)}")
    missing = _REQUIRED - set(raw)
    if missing:
        raise ValidationError(f"{raw.get('id', '<no id>')}: missing fields {sorted(missing)}")

    market = str(raw.get("market", "CUSTOM"))
    if market != "CUSTOM" and market not in PRESETS:
        raise ValidationError(f"unknown market preset {market!r}; known: {sorted(PRESETS)}")
    merged: dict[str, Any] = dict(PRESETS.get(market, {}))
    merged.update(raw)

    problems: list[str] = []
    kwargs: dict[str, Any] = {}

    def convert(name: str, fn: Any, *args: Any) -> None:
        if name in merged:
            try:
                kwargs[name] = fn(*args, name, merged[name]) if args else fn(name, merged[name])
            except ValidationError as exc:
                problems.extend(exc.problems)

    kwargs["id"] = str(merged["id"])
    kwargs["market"] = market
    for name in ("issue_date", "maturity_date", "first_coupon_date"):
        if merged.get(name) is not None:
            convert(name, _to_date)
    for name in ("coupon_rate", "face_value", "redemption_premium"):
        convert(name, _to_decimal)
    for name in ("frequency", "record_date_days", "settlement_days"):
        convert(name, _to_int)
    if merged.get("yield_frequency") is not None:
        convert("yield_frequency", _to_int)
    for name in ("eom", "final_period_simple"):
        convert(name, _to_bool)
    convert("day_count", _to_enum, DayCount)
    convert("coupon_basis", _to_enum, CouponBasis)
    convert("payment_convention", _to_enum, BusinessDayConvention)
    convert("maturity_convention", _to_enum, BusinessDayConvention)
    convert("yield_convention", _to_enum, YieldConvention)
    convert("stub", _to_enum, Stub)
    if "calendar" in merged:
        kwargs["calendar"] = str(merged["calendar"])
    if "currency" in merged:
        kwargs["currency"] = str(merged["currency"])
    if "rating" in merged:
        kwargs["rating"] = str(merged["rating"]).strip().upper()

    try:
        kwargs["coupon_steps"] = tuple(
            CouponStep(_to_date("coupon_steps.effective", s["effective"]),
                       _to_decimal("coupon_steps.rate", s["rate"]))
            for s in merged.get("coupon_steps", [])
        )
        kwargs["amortization"] = tuple(
            Amortization(_to_date("amortization.on", a["on"]),
                         _to_decimal("amortization.fraction", a["fraction"]))
            for a in merged.get("amortization", [])
        )
    except (KeyError, TypeError) as exc:
        problems.append(f"malformed coupon_steps/amortization entry: {exc}")
    except ValidationError as exc:
        problems.extend(exc.problems)

    for name in ("coupon_rate", "frequency", "day_count"):
        if name not in kwargs and not any(name in q for q in problems):
            problems.append(f"missing field {name!r} (and the market preset does not set it)")
    if problems:
        raise ValidationError([f"{kwargs['id']}: {q}" for q in problems])
    return TermSheet(**kwargs)
