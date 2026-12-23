"""The critical path of a programme that was read: its own calendars, constraints, progress and options, and how the
answer stands against the dates Primavera left in the file.

Days off, short days and every activity's own calendar are counted by ``clock``; the passes are those of ``passes``.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from fractions import Fraction
from typing import Any

from . import passes
from .clock import DAY, Shifts, day_of, minute, moment
from .models import (
    Activity,
    CPMOutput,
    CPMResult,
    Refused,
    ResourceHistogram,
    WorkCalendar,
    exact,
    plain,
)
from .network import histogram_of
from .programme import SUMMARIES, Programme, hours, network_input, shown


class Days:
    """The working days of one calendar, numbered from the first day of a project."""

    def __init__(self, clock: Shifts, origin: date) -> None:
        self._clock, self._first = clock, origin.toordinal()
        self._worked: list[int] = []
        self._next = self._first

    def _reach(self, day: int) -> None:
        while self._next <= day:
            if self._clock.on(self._next):
                self._worked.append(self._next)
            self._next += 1

    def number(self, day: int) -> int:
        """The number of the working day a date (its ordinal) is, or of the last one before it."""
        self._reach(day)
        return max(bisect_right(self._worked, day) - 1, 0)

    def before(self, at: Any) -> Any:
        """How many working days, and what part of one, lie before a moment; less than none before the first day."""
        day = int(at) // DAY
        whole = self._clock.on(day)
        part = Fraction(self._clock.on(day, None, at), whole) if whole else 0
        if day < self._first:
            return exact(Fraction(part - sum(1 for d in range(day, self._first) if self._clock.on(d))))
        self._reach(day)
        return exact(Fraction(bisect_left(self._worked, day) + part))


@dataclass
class Worked:
    """A programme with its critical path worked out."""

    programme: Programme
    done: passes.Passed
    items: dict[str, passes.Work]
    rows: list[dict[str, Any]]
    now: Any
    calendar: WorkCalendar
    days: Days
    origin: date
    duration: Any
    critical: list[str]
    longest: list[str]
    near: list[str] | None
    band: float | None
    head: dict[str, Any] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    @property
    def tasks(self) -> list[dict[str, Any]]:
        return [t for t in self.programme.tasks if t["code"] in self.items]

    @property
    def begun(self) -> bool:
        return any(w.started is not None or w.finished is not None for w in self.items.values())

    def summary(self) -> dict[str, Any]:
        """The answer's first lines. When it does not agree with Primavera's own dates, that comes before any figure."""
        finish = self.done.finish
        return {**self.head, "project_duration": plain(self.duration), "unit": "working days",
                "project_finish": day_of(finish, True).isoformat(), "project_finish_at": moment(finish).isoformat(timespec="minutes"),
                "critical_path": self.critical, "longest_path": self.longest,
                "critical_percentage": round(len(self.critical) / len(self.items) * 100, 1)}

    def stands(self, i: str) -> tuple[Any, Any]:
        """Where an activity stands: its actual start and finish as far as it has them, its early dates for the rest."""
        w, p = self.items[i], self.done.placed[i]
        begun = w.started if w.started is not None else w.finished
        return p.early_start if begun is None else begun, p.early_finish if w.finished is None else w.finished

    def shown_days(self, i: str) -> tuple[date, date]:
        """The first and the last day of an activity. A milestone has one day: it never ends before it starts."""
        w = self.items[i]
        start, finish = self.stands(i)
        if start == finish:
            one = day_of(start) if w.kind == "start_milestone" else day_of(finish, True)
            return one, one
        first = day_of(start)
        return first, max(first, day_of(finish, True))

    def activities(self) -> list[dict[str, Any]]:
        """Each activity as it is answered; days are those of its own calendar, from the first day of the project."""
        out, begin, critical, longest = [], minute(self.origin), set(self.critical), set(self.longest)
        for t in self.tasks:
            i, w, p = t["code"], self.items[t["code"]], self.done.placed[t["code"]]
            day, live = _minutes_a_day(t), w.finished is None
            zero = w.clock.work(begin)
            amount = lambda minutes, unit=day: None if minutes is None else plain(exact(Fraction(minutes) / unit))
            count = lambda at: amount(w.clock.work(at) - zero)
            start, finish = self.stands(i)
            first, last = self.shown_days(i)
            out.append({
                "id": i, "name": t["name"], "type": t["kind"], "calendar": t["calendar"], "duration": plain(t["days"]),
                "status": "complete" if not live else "in progress" if w.started is not None else "not started",
                "remaining_duration": amount(w.left), "early_start_day": count(start), "early_finish_day": count(finish),
                "late_start_day": count(p.late_start) if live else None, "late_finish_day": count(p.late_finish) if live else None,
                "total_float": amount(p.total_float), "free_float": amount(p.free_float), "total_float_hours": amount(p.total_float, 60),
                "critical": i in critical, "on_longest_path": i in longest, "start": first.isoformat(), "finish": last.isoformat(),
                "remaining_start": day_of(p.early_start).isoformat() if live and w.started is not None else None,
                "late_start": day_of(p.late_start).isoformat() if live else None,
                "late_finish": day_of(p.late_finish, True).isoformat() if live else None, "float_in_file": plain(t["float_days"]),
            })
        return out

    def output(self) -> CPMOutput:
        """The same on one line of days, the working days of the reference calendar, for sheets that need one."""
        results, critical = [], set(self.critical)
        for t in self.tasks:
            i, w, p = t["code"], self.items[t["code"]], self.done.placed[t["code"]]
            day, live = _minutes_a_day(t), w.finished is None
            start, finish = (self.days.before(at) for at in self.stands(i))
            if finish <= start and self.stands(i)[0] != self.stands(i)[1]:  # worked while the reference calendar is off
                start = int(start)
                finish = start + 1
            first, last = self.shown_days(i)
            results.append(CPMResult(
                id=i, name=t["name"], duration=t["days"], early_start_day=start, early_finish_day=finish,
                late_start_day=self.days.before(p.late_start) if live else None,
                late_finish_day=self.days.before(p.late_finish) if live else None,
                total_float=exact(Fraction(p.total_float) / day) if live else None,
                free_float=exact(Fraction(p.free_float) / day) if live else None,
                is_critical=i in critical, early_start=first, last_worked_day=last))
        return CPMOutput(results=results, project_duration=self.duration, critical_path=self.critical,
                         critical_percentage=round(len(self.critical) / len(self.items) * 100, 1),
                         near_critical=self.near, near_critical_band_days=self.band)

    def network(self) -> list[Activity]:
        return network_input(self.rows, None, None, None).activities

    def people(self, assigned: list[dict[str, Any]], period_unit: str = "week") -> ResourceHistogram:
        """People on site from the hours the file assigns, by week or month."""
        return histogram_of(self._loads(assigned), period_unit, self.calendar, self.days.number)

    def people_by_day(self, assigned: list[dict[str, Any]]) -> tuple[dict[int, Any], dict[int, Any]]:
        """The most people on site, and the man-days worked, on each working day of the reference calendar. A date it has
        off belongs to the working day before it."""
        on_date: dict[int, Any] = {}
        man_days: dict[int, Any] = {}
        for day, _trade, heads, _hours, days in self._loads(assigned):
            on_date[day] = on_date.get(day, 0) + heads
            man_days[self.days.number(day)] = man_days.get(self.days.number(day), 0) + days
        most: dict[int, Any] = {}
        for day, heads in on_date.items():
            most[self.days.number(day)] = max(most.get(self.days.number(day), 0), heads)
        return most, man_days

    def _loads(self, assigned: list[dict[str, Any]]) -> list[tuple[int, str, Any, Any, Any]]:
        """(date, trade, people, man-hours, man-days), on the dates each activity is worked by its own calendar: hours
        worked so far up to the data date, and what is left after it."""
        spread: dict[tuple[str, Any, Any], tuple[dict[int, Any], bool]] = {}
        loads: list[tuple[int, str, Any, Any, Any]] = []
        for row in assigned:
            i, w = row["task_code"], self.items[row["task_code"]]
            start, finish = self.stands(i)
            parts = [(start, finish, row["target_qty"])]
            if row["done"] is not None and w.finished is None:
                parts = [(start, max(self.now, start), row["done"]),
                         (self.done.placed[i].early_start, finish, row["target_qty"] - row["done"])]
            if not row["hours_per_day"]:
                raise Refused(f"people on site need the hours of a working day for {i!r}: give hours_per_day")
            for a, b, qty in parts:
                if not qty:
                    continue
                if (i, a, b) not in spread:
                    spread[i, a, b] = _over_dates(w.clock, a, b)
                dates, in_minutes = spread[i, a, b]
                whole = sum(dates.values())
                for day, share in dates.items():
                    worked = Fraction(qty) * share / whole
                    man_days = worked / row["hours_per_day"]
                    loads.append((day, row["trade"], Fraction(qty) * 60 / whole if in_minutes else man_days, worked, man_days))
        return loads


def _over_dates(clock: Shifts, start: Any, finish: Any) -> tuple[dict[int, Any], bool]:
    """The minutes worked on each date between two moments. Where the calendar has none, each date counts once."""
    first = int(start) // DAY
    last = max(first, day_of(finish, True).toordinal())
    minutes = {d: m for d in range(first, last + 1) if (m := clock.on(d, start, finish))}
    return (minutes, True) if minutes else (dict.fromkeys(range(first, last + 1), 1), False)


def _minutes_a_day(t: Mapping[str, Any]) -> Any:
    """The minutes of a day of an activity's own calendar. Only an activity of no duration has none."""
    return Fraction(t["hours_per_day"] or 24) * 60


# ---------- before the passes ----------
def needs_a_calendar(p: Programme) -> str:
    """Why a programme cannot be counted in plain days of one week; empty when it can."""
    tasks = [t for t in p.tasks if t["kind"] not in SUMMARIES]
    begun = [t["code"] for t in tasks if t["started"] or t["finished"] or t["progress"] in ("in progress", "complete")]
    held = [t["code"] for t in tasks if t["constraints"] or t["external_start"] or t["external_finish"]]
    if begun:
        return f"work has started on {shown(begun)}, and what remains of it is counted from a date"
    if held:
        return f"date constraints stand on {shown(held)}"
    if len({t["calendar"] for t in tasks if t["days"]}) > 1:
        return "its activities are on several calendars, whose days are not the same days"
    if any(x["lag_hours"] and x["calendar"] != t["calendar"] for t in tasks for x in t["links"]):
        return "its lags are counted on another calendar than its activities"
    return ""


def _clocks(p: Programme, week: WorkCalendar | None, around: date) -> Callable[[str, Any], Shifts]:
    """What gives the clock of a calendar: the caller's week when one is given, else the file's own calendars. One whose
    hours the file does not hold is refused by its name."""
    made: dict[Any, Shifts] = {}

    def of(calendar: str, per_day: Any) -> Shifts:
        entry = p.calendars.get(calendar)
        key = calendar if week is None or calendar == "24 hours" else ("given", per_day)
        if key not in made and calendar == "24 hours":
            made[key] = Shifts(calendar, {d: [(0, DAY)] for d in range(7)}, {}, around)
        elif key not in made and week is not None:
            length = int(Fraction(per_day or 24) * 60)
            day = [(8 * 60, 8 * 60 + length)] if length <= 16 * 60 else [(0, length)]
            made[key] = Shifts("the working week you gave", {d: day for d in week.work_weekdays},
                               {**{d: [] for d in week.holidays}, **{d: day for d in week.worked_dates}}, around)
        elif key not in made:
            if entry is None or not entry["data"]:
                raise Refused(f"the working times of calendar {(entry or {}).get('name') or calendar!r} are not in the file: give the "
                              "week that is worked, as work_weekdays (Monday=0 .. Sunday=6) and holidays")
            made[key] = Shifts(entry["name"] or calendar, entry["data"]["shifts"], entry["data"]["exceptions"], around)
        return made[key]

    return of


def _minutes(count: Any) -> int:
    """Hours as whole minutes, which is as fine as Primavera counts."""
    return round(Fraction(count) * 60)


def _item(t: dict[str, Any], codes: set[str], clock_of: Callable[[str, Any], Shifts], p: Programme, own: set[str],
          not_done: list[str]) -> passes.Work:
    """An activity of the file as the passes take it. ``own``: the calendars of the resources on it."""
    code, options = t["code"], p.project["options"]
    started, finished = t["started"], t["finished"]
    if t["progress"] == "complete" and finished is None:
        raise Refused(f"{code} is complete in the file and has no actual finish date")
    if t["progress"] == "in progress" and started is None:
        raise Refused(f"{code} is in progress in the file and has no actual start date")
    planned = _minutes(t["hours"] or 0)
    if finished is not None:
        left = 0
    elif t["remaining_hours"] is not None:
        left = _minutes(t["remaining_hours"])
    elif started is not None and planned:
        raise Refused(f"{code} has started and the file does not say how much of it remains")
    else:
        left = planned
    if left < 0:
        raise Refused(f"the remaining duration of {code} is less than zero in the file")
    holds: list[tuple[str, Any]] = []
    for name, given, at in t["constraints"]:
        if name == passes.LATE:
            holds.append((name, None))
        elif name is None or at is None:
            not_done.append(f"the constraint {given!r} on {code}" + (", which has no date" if name else ""))
        else:
            holds.append((name, minute(at)))
    if finished is None:
        if t["suspended"] and not t["resumed"]:
            not_done.append(f"{code} is suspended with no resume date")
        if t["expected"] and options.get("expected_finish"):
            not_done.append(f"the expected finish date on {code}")
        if t["type"].lower() in ("tt_rsrc", "resource dependent") and own - {t["calendar"]}:
            not_done.append(f"{code} is scheduled on the calendars of its resources in Primavera; its own calendar was used")
    outside = not options.get("other_projects_ignored")
    if t["linked_outside"] and outside and not (t["external_start"] or t["external_finish"]):
        not_done.append(f"the links of {code} to another project")
    not_before = [minute(at) for at in (t["external_start"] if outside else None, t["resumed"]) if at]
    lag_hours_of = lambda calendar: p.calendars.get(calendar, {}).get("hours_per_day") or t["hours_per_day"]
    return passes.Work(
        id=code, clock=clock_of(t["calendar"], t["hours_per_day"]), planned=planned, left=left, kind=t["kind"],
        ties=[passes.Tie(x["id"], x["type"], _minutes(x["lag_hours"]),
                         clock_of(x["calendar"], lag_hours_of(x["calendar"])) if x["lag_hours"] else None)
              for x in t["links"] if x["id"] in codes],
        started=None if started is None else minute(started), finished=None if finished is None else minute(finished), holds=holds,
        not_before=max(not_before, default=None),
        not_after=minute(t["external_finish"]) if outside and t["external_finish"] else None)


def _critical_rule(options: Mapping[str, Any], not_done: list[str]) -> tuple[Any, bool, str]:
    """The most float a critical activity has, in minutes; if the longest path decides instead; and what is said of it."""
    by, text = options.get("critical_by", ""), str(options.get("critical_float_hours") or "").strip()
    if by == "longest path":
        return 0, True, "critical is the longest path, as the file sets"
    if by not in ("", "total float"):
        not_done.append(f"the file defines critical by {by!r}, which is not known here; total float was used")
    limit = hours(text, "the float up to which an activity is critical") or 0
    return _minutes(limit), False, f"critical is a total float of {plain(limit)} hours or less" + (", as the file sets" if text else "")


# ---------- the critical path ----------
def work_out(p: Programme, start: date, week: WorkCalendar | None, calendar: WorkCalendar, band: float | None = None,
             as_the_file: bool = True) -> Worked:
    """The critical path of a programme. ``start`` is the data date: nothing that is left starts before it. ``week``
    replaces the file's calendars. ``as_the_file``: the start and the calendars are the file's own, so the answer can be
    set against Primavera's."""
    rows, said = p.network()
    options, now, not_done = p.project["options"], minute(start), []
    tasks = [t for t in p.tasks if t["kind"] not in SUMMARIES]
    codes = {t["code"] for t in tasks}
    clock_of = _clocks(p, week, day_of(now))
    on_it: dict[str, set[str]] = {}
    for a in p.assignments:
        on_it.setdefault(a["code"], set()).update(filter(None, [p.resources.get(a["resource"], {}).get("calendar")]))
    items = [_item(t, codes, clock_of, p, on_it.get(t["code"], set()), not_done) for t in tasks]

    begun = [w for w in items if w.started is not None or w.finished is not None]
    progress = options.get("progress", "")
    if begun:
        ahead = [w.id for w in begun if max(w.started or 0, w.finished or 0) > now]
        if ahead:
            said.append(f"actual dates after the data date, used as they stand: {shown(ahead)}")
        if progress == "actual dates":
            not_done.append("the file asks for started work to be scheduled by actual dates; retained logic was used")
        elif progress not in ("retained logic", "progress override"):
            said.append("the file does not say how work done out of order is scheduled: what remains of it waits for the work "
                        "before it (retained logic)")
    float_kind = options.get("float", "") or passes.FINISH
    if float_kind not in (passes.FINISH, passes.START, "smallest"):
        not_done.append(f"the file asks for total float by {float_kind!r}, which is not known here; finish float was used")
        float_kind = passes.FINISH
    must = p.project["must_finish"]
    done = passes.run(items, now, must_finish=None if must is None else minute(must), override=progress == "progress override",
                      lag_from_actual_start=options.get("lag_from") == "actual start", float_kind=float_kind,
                      open_ends_critical=bool(options.get("open_ends_critical")))
    if done.out_of_order:
        said.append(f"finished before the work it follows: {shown(done.out_of_order)}; what comes after still waits for that work "
                    "(retained logic)")

    limit, by_path, how = _critical_rule(options, not_done)
    placed, live = done.placed, {i for i, x in done.placed.items() if x.total_float is not None}
    longest = passes.longest_path(done)
    critical = longest & live if by_path else {i for i in live if placed[i].total_float <= limit}
    by_start = lambda ids: sorted(ids, key=lambda i: (placed[i].early_start, placed[i].early_finish, i))
    said.append(how)
    if must is not None and live:
        said.append(f"the project must finish by {_text(must)}, and total float counts to that date" + (
            "" if critical else ": no activity is short of it, so none is critical by float; longest_path names what sets the finish"))
    if begun:
        said.append(f"{len(begun)} of {len(items)} activities have started or finished: finished work stands on its actual dates, and "
                    f"the critical path runs over what remains of {len(live)} activities from the data date, {day_of(now).isoformat()}")
    first = min([now, *(at for w in begun for at in (w.started, w.finished) if at is not None)])
    stated = p.calendars.get(p.reference(), {}).get("hours_per_day") or next((t["hours_per_day"] for t in tasks if t["hours_per_day"]), None)
    reference = clock_of(p.reference(), stated)
    of_a_day = {t["code"]: _minutes_a_day(t) for t in tasks}
    out = Worked(
        programme=p, done=done, items={w.id: w for w in items}, rows=rows, now=now, calendar=calendar,
        days=Days(reference, day_of(first)), origin=day_of(first),
        duration=exact(Fraction(reference.work(done.finish) - reference.work(first)) / (Fraction(stated or 24) * 60)),
        critical=by_start(critical), longest=by_start(longest), band=band,
        near=None if band is None else [i for i in done.order if i in live - critical
                                        and 0 < Fraction(placed[i].total_float) <= exact(band) * of_a_day[i]])
    out.head = _against_the_file(out, not_done, by_path, limit) if as_the_file else {
        "agrees_with_primavera": None, "primavera": {"checked": "no: the week or the start you gave is not the file's"}}
    out.notes = [*p.notes, *said, *(f"not worked out: {n}" for n in dict.fromkeys(not_done))]
    return out


def _text(at: date) -> str:
    return at.isoformat(sep=" ", timespec="minutes") if isinstance(at, datetime) else at.isoformat()


# ---------- against the file ----------
def _against_the_file(out: Worked, not_done: list[str], by_path: bool, limit: Any) -> dict[str, Any]:
    """How the answer stands against the finish, dates and float Primavera wrote in the file: both are given, and where
    they do not agree that is said first."""
    placed, live = out.done.placed, [t for t in out.tasks if out.items[t["code"]].finished is None]
    dated = [t for t in live if t["early_start"] and t["early_finish"]]
    floated = [t for t in live if t["float_hours"] is not None]
    finish = out.programme.project["scheduled_finish"] or max((t["early_finish"] for t in dated), default=None)
    if finish is None or not dated or not floated:
        return {"agrees_with_primavera": None,
                "primavera": {"checked": "no: the file holds no finish, early dates and float of Primavera's own"}}
    same = lambda ours, theirs: abs(ours - minute(theirs)) <= 1
    apart = [t["code"] for t in dated if not (same(placed[t["code"]].early_start, t["early_start"])
                                              and same(placed[t["code"]].early_finish, t["early_finish"]))]
    slack = [t["code"] for t in floated if abs(placed[t["code"]].total_float - Fraction(t["float_hours"]) * 60) > 1]
    if by_path:
        theirs = {t["code"] for t in live if t["longest"] == "Y"} if any(t["longest"] for t in live) else None
    else:
        theirs = {t["code"] for t in floated if Fraction(t["float_hours"]) * 60 <= limit + Fraction(1, 100)}
    unlike = [] if theirs is None else sorted(set(out.critical) ^ theirs)
    given, worked = minute(finish), out.done.finish
    # a finish written without its time is that day
    same_finish = same(worked, finish) or (given % DAY == 0 and day_of(given) in (day_of(worked), day_of(worked, True)))
    said = {
        "finish": _text(finish), "critical_path": None if theirs is None else [t["code"] for t in live if t["code"] in theirs],
        "activities_compared": len(dated), "same_early_dates": len(dated) - len(apart), "same_total_float": len(floated) - len(slack),
        "other_early_dates": apart[:20], "other_total_float": slack[:20], "critical_in_one_only": unlike[:20],
        "critical_in_one_only_count": len(unlike),
    }
    if same_finish and not unlike:
        return {"agrees_with_primavera": True, "primavera": said}
    missing = list(dict.fromkeys(not_done))
    why = f"Not worked out here: {'; '.join(missing[:10])}{f'; and {len(missing) - 10} more' if len(missing) > 10 else ''}." if missing else (
        "Nothing in the file says why: it may have been changed after Primavera last scheduled it, or its resources levelled.")
    if by_path and any(t["kind"] == "level_of_effort" for t in out.programme.tasks):
        why += " Primavera's longest path also names what leads only to a level of effort."
    text = (f"This does not agree with Primavera's own dates in the file. Primavera's finish is {_text(finish)}; worked out here it is "
            f"{_text(moment(worked))}. ")
    if unlike:
        text += f"{len(unlike)} activities are critical in one and not in the other. "
    text += (f"Early dates are the same on {len(dated) - len(apart)} of {len(dated)} activities, total float on "
             f"{len(floated) - len(slack)} of {len(floated)}. {why} Rely on neither until the reason is known: schedule the file "
             "again in Primavera and export it.")
    return {"disagreement": text, "agrees_with_primavera": False, "primavera": said}
