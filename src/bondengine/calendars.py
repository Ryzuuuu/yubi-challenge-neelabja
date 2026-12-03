"""Holiday calendars and business-day adjustment.

A calendar is a rule (weekend days, which Saturdays are bank holidays) plus a set of
listed holidays loaded as data. The Indian banking rule that the 2nd and 4th Saturday of
each month are holidays is computed, not listed.
"""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import date, timedelta
from enum import StrEnum
from pathlib import Path

from .errors import ValidationError

MONDAY, TUESDAY, WEDNESDAY, THURSDAY, FRIDAY, SATURDAY, SUNDAY = range(7)
_MAX_ROLL_DAYS = 31  # a month with no business day means the calendar data is broken


class BusinessDayConvention(StrEnum):
    UNADJUSTED = "UNADJUSTED"
    FOLLOWING = "FOLLOWING"
    MODIFIED_FOLLOWING = "MODIFIED_FOLLOWING"
    PRECEDING = "PRECEDING"
    MODIFIED_PRECEDING = "MODIFIED_PRECEDING"


@dataclass(frozen=True)
class HolidayCalendar:
    """Business-day calendar.

    ``weekend`` holds weekday numbers (Monday=0) that are never business days.
    ``holiday_saturdays`` holds which Saturdays of a month (1st..5th) are holidays even
    when Saturday is not in ``weekend``; India uses {2, 4}.
    """

    name: str
    weekend: frozenset[int] = frozenset({SATURDAY, SUNDAY})
    holiday_saturdays: frozenset[int] = frozenset()
    holidays: frozenset[date] = field(default_factory=frozenset)

    def __post_init__(self) -> None:
        if not self.weekend.issubset(range(7)):
            raise ValidationError(f"calendar {self.name}: weekend days must be 0..6")
        if not self.holiday_saturdays.issubset(range(1, 6)):
            raise ValidationError(f"calendar {self.name}: holiday_saturdays must be 1..5")
        if len(self.weekend) == 7:
            raise ValidationError(f"calendar {self.name}: every weekday is a weekend")

    def is_business_day(self, d: date) -> bool:
        wd = d.weekday()
        if wd in self.weekend:
            return False
        if wd == SATURDAY and ((d.day - 1) // 7 + 1) in self.holiday_saturdays:
            return False
        return d not in self.holidays

    def _roll(self, d: date, step: int) -> date:
        out = d
        for _ in range(_MAX_ROLL_DAYS):
            if self.is_business_day(out):
                return out
            out += timedelta(days=step)
        raise ValidationError(f"calendar {self.name}: no business day within a month of {d}")

    def adjust(self, d: date, convention: BusinessDayConvention) -> date:
        if convention is BusinessDayConvention.UNADJUSTED:
            return d
        if convention is BusinessDayConvention.FOLLOWING:
            return self._roll(d, 1)
        if convention is BusinessDayConvention.PRECEDING:
            return self._roll(d, -1)
        if convention is BusinessDayConvention.MODIFIED_FOLLOWING:
            out = self._roll(d, 1)
            return out if out.month == d.month else self._roll(d, -1)
        if convention is BusinessDayConvention.MODIFIED_PRECEDING:
            out = self._roll(d, -1)
            return out if out.month == d.month else self._roll(d, 1)
        raise ValidationError(f"unknown business day convention {convention!r}")

    def add_business_days(self, d: date, n: int) -> date:
        """Move ``n`` business days from ``d`` (n=0 rolls forward to a business day)."""
        if n == 0:
            return self._roll(d, 1)
        step = 1 if n > 0 else -1
        out, left = d, abs(n)
        while left:
            out += timedelta(days=step)
            if self.is_business_day(out):
                left -= 1
        return out

    def with_holidays(self, extra: Iterable[date]) -> HolidayCalendar:
        return HolidayCalendar(
            name=self.name,
            weekend=self.weekend,
            holiday_saturdays=self.holiday_saturdays,
            holidays=self.holidays | frozenset(extra),
        )

    @classmethod
    def from_json(cls, path: str | Path) -> HolidayCalendar:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
        allowed = {"name", "weekend", "holiday_saturdays", "holidays", "source", "note"}
        unknown = set(raw) - allowed
        if unknown:
            raise ValidationError(f"calendar file {path}: unknown keys {sorted(unknown)}")
        try:
            return cls(
                name=str(raw["name"]),
                weekend=frozenset(int(x) for x in raw.get("weekend", [SATURDAY, SUNDAY])),
                holiday_saturdays=frozenset(int(x) for x in raw.get("holiday_saturdays", [])),
                holidays=frozenset(date.fromisoformat(x) for x in raw.get("holidays", [])),
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise ValidationError(f"calendar file {path}: {exc}") from exc


WEEKENDS_ONLY = HolidayCalendar(name="WEEKENDS")
"""Saturday and Sunday off, no listed holidays."""

NO_HOLIDAYS = HolidayCalendar(name="NONE", weekend=frozenset())
"""Every day is a business day. Useful for checking conventions in isolation."""

INDIA_BANKING = HolidayCalendar(
    name="IN",
    weekend=frozenset({SUNDAY}),
    holiday_saturdays=frozenset({2, 4}),
)
"""Indian banking rule without listed holidays: Sundays and 2nd/4th Saturdays."""

_BUILTIN: dict[str, HolidayCalendar] = {
    c.name: c for c in (WEEKENDS_ONLY, NO_HOLIDAYS, INDIA_BANKING)
}


def get_calendar(name: str) -> HolidayCalendar:
    try:
        return _BUILTIN[name]
    except KeyError:
        raise ValidationError(
            f"unknown calendar {name!r}; known: {sorted(_BUILTIN)}"
        ) from None


def register_calendar(cal: HolidayCalendar) -> None:
    """Make a loaded calendar available by name (e.g. IN with listed holidays)."""
    _BUILTIN[cal.name] = cal
