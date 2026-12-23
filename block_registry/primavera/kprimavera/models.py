"""What a schedule network is made of, and the exact number of working days every part of it counts in."""

from __future__ import annotations

import math
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from enum import Enum
from fractions import Fraction
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    PlainSerializer,
    field_validator,
)


class Refused(ValueError):
    """What was given cannot be answered. The message is the reason, in words for the person who asked."""


class WorkingWeekError(Refused):
    """A declared working week that cannot be read as one."""


#: Longer than any calendar can date; a figure beyond it is a mistake in the input, not a programme.
MOST_DAYS = 1_000_000


def exact(value: Any) -> int | Fraction:
    """A number exactly as it was written: whole when it is whole, a fraction when it is not (1.5 is three halves)."""
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal, Fraction)):
        raise ValueError(f"{value!r} is not a number")  # noqa: TRY004 - pydantic reports a ValueError in its own words
    if isinstance(value, Fraction):
        found = value
    else:
        try:
            written = Decimal(str(value).strip())
        except InvalidOperation:
            raise ValueError(f"{value!r} is not a number") from None
        if not written.is_finite() or (written and not -12 <= written.adjusted() <= 15):
            raise ValueError(f"{value!r} is not a number a schedule can hold")
        found = Fraction(written)
    return int(found) if found.denominator == 1 else found


def hours_of_a_day(value: Any) -> int | Fraction | None:
    """The hours of a working day a caller gives: more than 0 and at most 24; None when none are given."""
    if value is None:
        return None
    try:
        hours = exact(value)
    except ValueError:
        hours = 0
    if not 0 < hours <= 24:
        raise Refused(f"hours_per_day is {value!r}; give a number above 0 and at most 24")
    return hours


def plain(value: Any) -> Any:
    """An exact number as it is shown and stored: whole numbers stay whole, others to four decimals."""
    return round(float(value), 4) if isinstance(value, Fraction) else value


def _days(value: Any) -> int | Fraction:
    found = exact(value)
    if abs(found) > MOST_DAYS:
        raise ValueError(f"{value!r} working days is more than any calendar holds")
    return found


#: Working days, exact. Printed and written to JSON as a plain number.
Days = Annotated[Any, BeforeValidator(_days), PlainSerializer(plain)]


class DependencyType(str, Enum):
    FS = "FS"  # finish to start
    SS = "SS"  # start to start
    FF = "FF"  # finish to finish
    SF = "SF"  # start to finish


class _Given(BaseModel):
    """What a caller writes. A field that is not known is refused: a misspelt one would vanish, and its link with it."""

    model_config = ConfigDict(extra="forbid")


class Dependency(_Given):
    predecessor_id: str
    type: DependencyType = DependencyType.FS
    lag: Days = 0  # working days; may be negative


class WorkCalendar(BaseModel):
    """A project's working days. Monday=0 .. Sunday=6. It has no default: a week is declared, never assumed."""

    work_weekdays: list[int] = Field(min_length=1)
    holidays: list[date] = Field(default_factory=list)
    #: Days worked although their weekday is not (a Friday worked to recover a delay).
    worked_dates: list[date] = Field(default_factory=list)

    @field_validator("work_weekdays")
    @classmethod
    def _weekdays_in_a_week(cls, days: list[int]) -> list[int]:
        out_of_week = [d for d in days if not 0 <= d <= 6]
        if out_of_week:
            raise ValueError(f"work_weekdays {out_of_week} are not weekdays: Monday=0 .. Sunday=6")
        if len(set(days)) != len(days):
            raise ValueError(f"work_weekdays {days} name a weekday twice")
        return days

    @property
    def days_per_week(self) -> int:
        """Working days in one of this project's weeks."""
        return len(self.work_weekdays)

    def _worked(self):
        week, off, on = set(self.work_weekdays), set(self.holidays), set(self.worked_dates)
        return lambda d: d in on or (d.weekday() in week and d not in off)

    def is_working(self, d: date) -> bool:
        return self._worked()(d)

    def working_dates(self, start: date, count: int) -> list[date]:
        """The first ``count`` working dates on or after ``start``, in order."""
        worked, dates, d = self._worked(), [], start
        try:
            while len(dates) < count:
                if worked(d):
                    dates.append(d)
                d += timedelta(days=1)
        except OverflowError:
            raise Refused("the schedule runs past the last date a calendar holds") from None
        return dates

    def nth_working_day(self, start: date, n: int) -> date:
        """The date of working day ``n``; 0 is the first working day on or after ``start``."""
        if n < 0:
            raise ValueError("nth_working_day: n must be >= 0")
        return self.working_dates(start, n + 1)[-1]

    def working_day_before(self, d: date) -> date:
        """The last working day strictly before ``d``."""
        worked = self._worked()
        d -= timedelta(days=1)
        while not worked(d):
            d -= timedelta(days=1)
        return d


class ResourceAssignment(_Given):
    trade: str
    count: float = Field(ge=0, allow_inf_nan=False)  # people on the activity; given, never assumed


class Activity(_Given):
    id: str = Field(min_length=1)
    name: str = ""
    #: start_milestone: a zero-day activity shown on the day what follows it starts. Any other stands on the day the
    #: work before it ends.
    type: str = ""
    duration: Days  # working days
    predecessors: list[Dependency] = Field(default_factory=list)
    wbs_code: str = ""
    resources: list[ResourceAssignment] = Field(default_factory=list)

    @field_validator("duration")
    @classmethod
    def _not_negative(cls, days: Any) -> Any:
        if days < 0:
            raise ValueError("a duration is not less than zero")
        return days


class CPMResult(BaseModel):
    id: str
    name: str
    duration: Days
    early_start_day: Days
    early_finish_day: Days
    #: None for finished work, which has no late dates and no float.
    late_start_day: Days | None
    late_finish_day: Days | None
    total_float: Days | None
    free_float: Days | None
    is_critical: bool
    #: Dates are days that are worked: a finish is the last of them. (The ``_day`` figures count from 0, so an early
    #: finish on day 5 is five days worked.)
    early_start: date | None = None
    early_finish: date | None = None
    late_start: date | None = None
    late_finish: date | None = None
    #: The same day as the early finish.
    last_worked_day: date | None = None


class CPMInput(BaseModel):
    activities: list[Activity]
    project_start: date | None = None
    #: Needed only to turn working days into dates. With a start and no calendar the pass refuses.
    calendar: WorkCalendar | None = None
    #: The total float (working days) within which an activity is called near-critical. The caller's choice.
    near_critical_band_days: float | None = Field(default=None, gt=0, allow_inf_nan=False)


class CPMOutput(BaseModel):
    results: list[CPMResult]
    project_duration: Days
    #: The last day worked, as everywhere in this package.
    project_finish: date | None = None
    critical_path: list[str]
    critical_percentage: float
    #: None when no band was given (not worked out); a list, maybe empty, when one was.
    near_critical: list[str] | None = None
    near_critical_band_days: float | None = None


class HistogramPeriod(BaseModel):
    index: int
    label: str
    #: Man-hours for hours assigned in a file; for crews, the people of every crew that works in the period.
    total: float
    by_trade: dict[str, float]
    #: The most people on site on any one day of the period.
    peak_persons: float
    man_days: float


class ResourceHistogram(BaseModel):
    period_unit: Literal["week", "month"]
    periods: list[HistogramPeriod]
    #: The most people on site on any one day of the whole schedule.
    peak_total: float
    peak_period: str
    peak_day: int | None = None  # working day of the peak, counted from 0
    peak_date: date | None = None
    by_trade_totals: dict[str, float]
    #: None when the hours of a working day were not declared.
    total_manhours: float | None = None
    total_man_days: float | None = None


class GanttBar(BaseModel):
    id: str
    name: str
    start_day: Days
    end_day: Days
    is_critical: bool


def first_day(offset: Any) -> int:
    """The whole working day an offset falls in."""
    return math.floor(offset)


def days_through(offset: Any) -> int:
    """How many whole working days are touched up to an offset (1.5 days touch two)."""
    return math.ceil(offset)
