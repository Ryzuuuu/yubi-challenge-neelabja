"""Term-sheet parsing and validation: bad input must fail loudly and completely."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from bondengine.daycount import DayCount
from bondengine.errors import ValidationError
from bondengine.termsheet import (
    PRESETS,
    CouponBasis,
    TermSheet,
    YieldConvention,
    termsheet_from_dict,
)


def base(**over: Any) -> dict[str, Any]:
    raw: dict[str, Any] = {
        "id": "B1",
        "market": "INR_CORPORATE",
        "issue_date": "2024-01-15",
        "maturity_date": "2029-01-15",
        "coupon_rate": "0.0850",
        "frequency": 1,
        "face_value": 1000000,
    }
    raw.update(over)
    return raw


def test_preset_supplies_conventions() -> None:
    ts = termsheet_from_dict(base())
    assert ts.day_count is DayCount.ACT_ACT_SEBI
    assert ts.coupon_basis is CouponBasis.ACCRUAL
    assert ts.yield_convention is YieldConvention.ANNUAL_ACT365
    assert ts.record_date_days == 15
    assert ts.coupon_rate == Decimal("0.0850")


def test_explicit_fields_override_preset() -> None:
    ts = termsheet_from_dict(base(record_date_days=7, yield_convention="PERIODIC"))
    assert ts.record_date_days == 7
    assert ts.yield_convention is YieldConvention.PERIODIC


def test_float_input_is_read_without_binary_artefacts() -> None:
    ts = termsheet_from_dict(base(coupon_rate=0.1))
    assert ts.coupon_rate == Decimal("0.1")


def test_unknown_field_is_rejected() -> None:
    with pytest.raises(ValidationError, match="unknown fields"):
        termsheet_from_dict(base(coupon=0.08))


def test_missing_required_field() -> None:
    raw = base()
    del raw["maturity_date"]
    with pytest.raises(ValidationError, match="missing fields"):
        termsheet_from_dict(raw)


def test_custom_market_needs_core_fields() -> None:
    with pytest.raises(ValidationError, match="day_count"):
        termsheet_from_dict({"id": "C", "issue_date": "2024-01-01",
                             "maturity_date": "2025-01-01", "coupon_rate": 0.05,
                             "frequency": 1})


def test_unknown_preset() -> None:
    with pytest.raises(ValidationError, match="preset"):
        termsheet_from_dict(base(market="MARS"))


def test_all_problems_are_reported_together() -> None:
    with pytest.raises(ValidationError) as info:
        termsheet_from_dict(base(maturity_date="2020-01-01", coupon_rate=-0.01, frequency=3))
    text = str(info.value)
    assert "maturity_date" in text
    assert "coupon_rate" in text
    assert "frequency" in text
    assert len(info.value.problems) >= 3


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("issue_date", "15/01/2024"),
        ("coupon_rate", "abc"),
        ("coupon_rate", float("nan")),
        ("coupon_rate", float("inf")),
        ("coupon_rate", True),
        ("frequency", 1.5),
        ("frequency", True),
        ("eom", "yes"),
        ("day_count", "ACT/999"),
        ("face_value", 0),
        ("face_value", -100),
        ("record_date_days", 90),
        ("settlement_days", -1),
        ("yield_frequency", 3),
        ("redemption_premium", 2),
        ("calendar", "XX"),
    ],
)
def test_bad_values_are_rejected(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        termsheet_from_dict(base(**{field: value}))


def test_zero_coupon_rules() -> None:
    with pytest.raises(ValidationError, match="zero-coupon"):
        termsheet_from_dict(base(frequency=0))
    ts = termsheet_from_dict(base(frequency=0, coupon_rate=0))
    assert ts.is_zero_coupon


def test_amortization_validation() -> None:
    with pytest.raises(ValidationError, match="sum to less than 1"):
        termsheet_from_dict(base(amortization=[{"on": "2026-01-15", "fraction": 0.6},
                                               {"on": "2027-01-15", "fraction": 0.4}]))
    with pytest.raises(ValidationError, match="increasing"):
        termsheet_from_dict(base(amortization=[{"on": "2027-01-15", "fraction": 0.2},
                                               {"on": "2026-01-15", "fraction": 0.2}]))
    with pytest.raises(ValidationError, match="malformed"):
        termsheet_from_dict(base(amortization=[{"date": "2027-01-15", "fraction": 0.2}]))


def test_coupon_steps_validation_and_lookup() -> None:
    ts = termsheet_from_dict(base(coupon_steps=[{"effective": "2026-01-15", "rate": 0.09}]))
    assert ts.rate_for_period(date(2025, 1, 15)) == Decimal("0.0850")
    assert ts.rate_for_period(date(2026, 1, 15)) == Decimal("0.09")
    with pytest.raises(ValidationError):
        termsheet_from_dict(base(coupon_steps=[{"effective": "2030-01-15", "rate": 0.09}]))


def test_first_coupon_date_bounds() -> None:
    with pytest.raises(ValidationError, match="first_coupon_date"):
        termsheet_from_dict(base(first_coupon_date="2023-12-01"))


def test_non_object_input() -> None:
    with pytest.raises(ValidationError):
        termsheet_from_dict([])  # type: ignore[arg-type]


def test_termsheet_is_immutable() -> None:
    ts = termsheet_from_dict(base())
    with pytest.raises(AttributeError):
        ts.coupon_rate = Decimal("0.5")  # type: ignore[misc]
    assert ts.with_changes(coupon_rate=Decimal("0.09")).coupon_rate == Decimal("0.09")


def test_direct_construction_validates() -> None:
    with pytest.raises(ValidationError):
        TermSheet(id="", issue_date=date(2024, 1, 1), maturity_date=date(2025, 1, 1),
                  coupon_rate=Decimal("0.05"), frequency=1, day_count=DayCount.ACT_365F)


def test_every_preset_builds_a_valid_bond() -> None:
    for market in PRESETS:
        raw = {"id": market, "market": market, "issue_date": "2024-01-15",
               "maturity_date": "2027-01-15"}
        if "coupon_rate" not in PRESETS[market]:
            raw["coupon_rate"] = 0.07
        if "frequency" not in PRESETS[market]:
            raw["frequency"] = 2
        termsheet_from_dict(raw)
