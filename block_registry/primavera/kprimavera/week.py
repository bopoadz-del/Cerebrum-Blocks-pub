"""The working week a caller declares: which weekdays are worked, and the holidays. None is ever assumed."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any

from pydantic import ValidationError

from .models import Refused, WorkCalendar, WorkingWeekError

MISSING_WORKING_WEEK = (
    "the project's working week: which weekdays are worked, as work_weekdays (Monday=0, so a Sunday to Thursday week "
    "is 6, 0, 1, 2, 3), and its holidays as YYYY-MM-DD; no working week is assumed"
)


def needs_working_week(what: str) -> str:
    """The refusal for ``what`` ("calendar dates") without a declared week."""
    return f"{what} need {MISSING_WORKING_WEEK}."


def a_date(value: Any, what: str) -> date:
    """A date given as YYYY-MM-DD (a time after it is dropped), or a refusal that names it."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = value.strip() if isinstance(value, str) else ""
    try:
        if len(text) > 10 and text[10] not in " T":
            raise ValueError
        return date.fromisoformat(text[:10])
    except ValueError:
        raise Refused(f"{what} is {value!r}; give a date as YYYY-MM-DD") from None


def _parts(value: Any) -> Any:
    return [part for part in value.replace(",", " ").split() if part] if isinstance(value, str) else value


def declared_week(given: Mapping[str, Any]) -> WorkCalendar | None:
    """The week in ``work_weekdays`` and ``holidays``; None when none is declared."""
    days, holidays = given.get("work_weekdays"), given.get("holidays")
    if days is None:
        if holidays not in (None, "", []):
            raise WorkingWeekError("holidays need the worked weekdays as well: give work_weekdays (Monday=0 .. Sunday=6)")
        return None
    days, holidays = _parts(days), _parts(holidays) or []
    if not isinstance(days, (list, tuple)) or not days:
        raise WorkingWeekError(f"work_weekdays is {days!r}; give the worked weekdays as a list of numbers "
                               "(Monday=0 .. Sunday=6)")
    if not isinstance(holidays, (list, tuple)):
        raise WorkingWeekError(f"holidays is {holidays!r}; give a list of dates, each YYYY-MM-DD")
    try:
        weekdays = [int(str(d).strip()) for d in days]
    except ValueError:
        raise WorkingWeekError(f"work_weekdays {days!r} are not weekday numbers (Monday=0 .. Sunday=6)") from None
    off = [a_date(h, "a holiday") for h in holidays]
    try:
        return WorkCalendar(work_weekdays=weekdays, holidays=off)
    except ValidationError as exc:
        reasons = "; ".join(str(e.get("msg", "")).removeprefix("Value error, ") for e in exc.errors())
        raise WorkingWeekError(f"the working week cannot be read: {reasons}") from exc
