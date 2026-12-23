"""Working time. A moment is a number of minutes; a clock says how much work lies before it and when work goes on.

Two clocks share one shape: ``Shifts`` is a real calendar with its shifts, days off and days worked otherwise; ``Even``
counts working days that all weigh the same, for a network that has no calendar.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Mapping, Sequence
from datetime import date, datetime, timedelta
from math import ceil, floor
from typing import Any

from .models import Refused

DAY = 24 * 60
#: The dates a calendar is ever laid out over; beyond them a figure is a mistake in the input.
_FIRST, _LAST = date(1900, 1, 1).toordinal(), date(2400, 1, 1).toordinal()


def minute(moment: datetime | date) -> int:
    """A date and time as minutes."""
    at = moment if isinstance(moment, datetime) else datetime(moment.year, moment.month, moment.day)
    return at.toordinal() * DAY + at.hour * 60 + at.minute


def moment(at: Any) -> datetime:
    """Minutes as a date and time, to the minute."""
    whole = int(at)
    return datetime.fromordinal(whole // DAY) + timedelta(minutes=whole % DAY)


def day_of(at: Any, ending: bool = False) -> date:
    """The day a moment belongs to; work that ends at midnight belongs to the day before."""
    whole = int(at)
    return date.fromordinal(whole // DAY - (1 if ending and at == whole and whole % DAY == 0 else 0))


class Even:
    """Working days counted from 0, each like the other."""

    def work(self, at: Any) -> Any:
        return at

    begin = end = whole = up = work


class Shifts:
    """A calendar: the shifts of each weekday (Monday=0) and of the dates that differ, in minutes of the day.

    ``work`` is measured from one fixed day, so amounts from different calls can be subtracted.
    """

    def __init__(self, name: str, week: Mapping[int, Sequence[tuple[int, int]]],
                 exceptions: Mapping[date, Sequence[tuple[int, int]]], around: date) -> None:
        self.name, self._week = name, {d: _tidy(s) for d, s in week.items()}
        self._other = {d.toordinal(): _tidy(s) for d, s in exceptions.items()}
        if not any(self._week.values()):
            raise Refused(f"calendar {name!r} has no working time in a week: nothing on it can be dated")
        self._zero = min(max(around.toordinal(), _FIRST), _LAST - 1)
        self._reach = 512
        self._lay()

    def _lay(self) -> None:
        low, high = max(self._zero - self._reach, _FIRST), min(self._zero + self._reach, _LAST)
        starts, ends, before, done, zero = [], [], [], 0, 0
        for day in range(low, high):
            if day == self._zero:
                zero = done
            for start, end in self._other.get(day, self._week.get((day - 1) % 7, ())):
                first, last = day * DAY + start, day * DAY + end
                if ends and first < ends[-1]:  # a night shift of the day before still runs
                    first = ends[-1]
                if first < last:
                    starts.append(first)
                    ends.append(last)
                    before.append(done)
                    done += last - first
        self._starts, self._ends, self._before = starts, ends, [b - zero for b in before]
        self._low, self._high, self._all = low * DAY, high * DAY, done - zero

    def _wider(self) -> None:
        if self._reach > _LAST - _FIRST:
            raise Refused("the schedule runs past the dates a calendar holds")
        self._reach *= 4
        self._lay()

    def work(self, at: Any) -> Any:
        """The working minutes before a moment."""
        while not (self._starts and self._starts[0] <= at < self._high):
            self._wider()
        i = bisect_right(self._starts, at) - 1
        return self._before[i] + min(at, self._ends[i]) - self._starts[i]

    def begin(self, amount: Any) -> Any:
        """The moment at which the work after ``amount`` starts: never in a break."""
        while not (self._before and self._before[0] <= amount < self._all):
            self._wider()
        i = bisect_right(self._before, amount) - 1
        return self._starts[i] + amount - self._before[i]

    def end(self, amount: Any) -> Any:
        """The moment at which ``amount`` of work is done: the end of a shift, not the start of the next."""
        while not (self._before and self._before[0] < amount <= self._all):
            self._wider()
        i = bisect_left(self._before, amount) - 1
        return self._starts[i] + amount - self._before[i]

    def whole(self, amount: Any) -> Any:
        """The whole minutes in an amount."""
        return floor(amount)

    def up(self, amount: Any) -> Any:
        """The whole minutes an amount comes up to."""
        return ceil(amount)

    def on(self, day: int, after: Any = None, until: Any = None) -> Any:
        """The minutes worked on a date (its ordinal), between two moments when they are given."""
        low, high = day * DAY, (day + 1) * DAY
        low, high = low if after is None else max(low, after), high if until is None else min(high, until)
        return self.work(high) - self.work(low) if high > low else 0


def _tidy(shifts: Sequence[tuple[int, int]]) -> tuple[tuple[int, int], ...]:
    """A day's shifts in order; what two of them share is worked once. One may run past midnight."""
    out: list[tuple[int, int]] = []
    for start, end in sorted(shifts):
        if out and start < out[-1][1]:
            out[-1] = (out[-1][0], max(out[-1][1], end))
        elif end > start:
            out.append((start, end))
    return tuple(out)
