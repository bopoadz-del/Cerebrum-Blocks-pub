"""The seven things the block does. Each takes one mapping of inputs and answers one mapping: ``status`` ok with the
figures, or ``status`` refused with the reason. What was needed and not given is named under ``not_given``."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import date
from fractions import Fraction
from functools import cached_property
from typing import Any

from . import excel
from .clock import day_of
from .critical import Worked, needs_a_calendar, work_out
from .models import (
    Activity,
    CPMInput,
    CPMOutput,
    Refused,
    WorkCalendar,
    exact,
    hours_of_a_day,
    plain,
)
from .network import compute_cpm, parse_near_critical_band, resource_histogram
from .onecall import NotOneCall, one_call
from .programme import (
    Programme,
    a_text,
    file_bytes,
    given_activities,
    money,
    network_input,
    open_schedule,
    plain_network,
    shown,
)
from .reports import compare_schedules, select_look_ahead
from .rows import build_from_rows
from .week import a_date, declared_week, needs_working_week

SOURCE = ("file_path", "content", "project", "hours_per_day")
#: What only the program can say, and what a request sends in its stead.
PLACES = {"file_path": "; send the file's own text as content instead", "output_path": "", "overwrite": "",
          "baseline": "; send an object with content or activities instead", "update": "; send an object with content or activities instead"}
WEEK = ("work_weekdays", "holidays")
DATES = (*WEEK, "project_start", "data_date")


def _given(value: Any) -> bool:
    return value is not None and not (isinstance(value, str) and not value.strip())


def _source(given: Mapping[str, Any], activities: bool = True) -> tuple[Programme | None, list[dict[str, Any]]]:
    """The one schedule in the inputs: a file by its path, a file by its content, or a list of activities."""
    names = ("file_path", "content", "activities") if activities else ("file_path", "content")
    present = [n for n in names if given.get(n) is not None]
    if len(present) != 1:
        raise Refused(f"give {'one' if not present else 'only one'} of {', '.join(names)}")
    hours_of_a_day(given.get("hours_per_day"))
    if present[0] == "activities":
        if _given(given.get("project")):
            raise Refused("project names one project of a file; the activities given are one schedule")
        return None, given_activities(given["activities"])
    content = file_bytes(given["file_path"]) if present[0] == "file_path" else given["content"]
    return open_schedule(content, given.get("project"), given.get("hours_per_day")), []


@dataclass
class Plan:
    """The schedule of the inputs, worked out. ``worked`` when it is a file whose calendars place it on dates; else the
    network counted in plain working days. ``said`` is what the answer tells of it: where its week and start come from,
    what was not given and what was left out."""

    programme: Programme | None
    worked: Worked | None
    rows: list[dict[str, Any]]
    said: dict[str, Any]
    given: CPMInput | None = None

    @cached_property
    def data(self) -> CPMInput:
        """The network with its week and its first day."""
        return self.given or CPMInput(activities=self.worked.network(), project_start=self.worked.origin, calendar=self.worked.calendar)

    @cached_property
    def out(self) -> CPMOutput:
        """The figures on one line of working days."""
        return self.worked.output() if self.worked else compute_cpm(self.data)

    @property
    def near(self) -> list[str] | None:
        """The activities within the band; None when none was given."""
        return self.worked.near if self.worked else self.out.near_critical

    def summary(self) -> dict[str, Any]:
        return {**(self.worked.summary() if self.worked else _summary(self.out)), **self.said}

    def activities(self) -> list[dict[str, Any]]:
        return self.worked.activities() if self.worked else _placed(self.out)


def make_plan(given: Mapping[str, Any], band: float | None = None, programme: Programme | None = None) -> Plan:
    """The schedule of the inputs, or of a programme that was opened already, worked out."""
    rows: list[dict[str, Any]] = []
    if programme is None:
        programme, rows = _source(given)
    said: dict[str, Any] = {"not_given": {}, "notes": []}
    start = a_date(given["project_start"], "project_start") if _given(given.get("project_start")) else None
    now = a_date(given["data_date"], "data_date") if _given(given.get("data_date")) else None
    declared = declared_week(given)
    if programme is None:
        if now is not None:
            raise Refused("data_date is for a file under way that holds none; a list of activities starts at project_start")
        rows, said["notes"] = plain_network(rows)
        week, whence, started = declared, "the working week you gave", "the project start you gave"
    else:
        held, begun = programme.project["data_date"], any(t["started"] or t["finished"] for t in programme.tasks)
        if now is not None and held is not None and now != held.date():
            raise Refused(f"the file holds its data date, {held.date().isoformat()}, and data_date is {now.isoformat()}: what remains of "
                          "each activity was counted at the file's own; leave data_date out")
        if begun and start is not None:
            raise Refused("work has started in this file: what remains is counted from its data date, not from a project_start")
        if begun and held is None and now is None:
            raise Refused("work has started in this file and it holds no data date: give data_date (YYYY-MM-DD), the day up to which "
                          "progress was entered")
        week, whence = programme.week(given)
        first, started = next(((at, text) for at, text in (
            (start, "the project start you gave"), (held, "the data date in the file"), (now, "the data date you gave"),
            (programme.project["planned_start"], "the planned start in the file")) if at is not None), (None, ""))
        if week is not None and first is not None:
            worked = work_out(programme, first, declared, week, band, declared is None and start is None)
            said["notes"] = worked.notes
            said["working_week"] = {**week.model_dump(mode="json"), "from": whence}
            said["project_start"] = {"date": worked.origin.isoformat(),
                                     "from": "the first actual start in the file" if worked.origin < day_of(worked.now) else started}
            said["data_date"] = day_of(worked.now).isoformat()
            return Plan(programme, worked, worked.rows, said)
        rows, notes = programme.network()
        why = needs_a_calendar(programme)
        if why:
            lacks = [needs_working_week("its working days")] if week is None else []
            lacks += ["it has no start: give project_start (YYYY-MM-DD)"] if first is None else []
            raise Refused(f"this programme cannot be counted in plain working days, as {why}; {' And '.join(lacks)}")
        said["notes"], start = [*programme.notes, *notes], first
    if week is None:
        said["not_given"]["work_weekdays"] = needs_working_week("calendar dates and weekly periods")
    if start is None:
        said["not_given"]["project_start"] = "calendar dates need the project start, as project_start (YYYY-MM-DD)"
    if week is None and _given(given.get("project_start")):
        raise Refused(needs_working_week("calendar dates from the project start"))
    dated = start if week is not None else None
    said["working_week"] = None if week is None else {**week.model_dump(mode="json"), "from": whence}
    said["project_start"] = None if dated is None else {"date": dated.isoformat(), "from": started}
    if programme is not None:
        said["agrees_with_primavera"], said["primavera"] = None, {"checked": "no: without its working days the programme has no dates"}
    return Plan(programme, None, rows, said, network_input(rows, dated, week, band))


def _placed(out: CPMOutput) -> list[dict[str, Any]]:
    return [{
        "id": r.id, "name": r.name, "duration": plain(r.duration),
        "early_start_day": plain(r.early_start_day), "early_finish_day": plain(r.early_finish_day),
        "late_start_day": plain(r.late_start_day), "late_finish_day": plain(r.late_finish_day),
        "total_float": plain(r.total_float), "free_float": plain(r.free_float), "critical": r.is_critical,
        "start": _iso(r.early_start), "finish": _iso(r.last_worked_day),
    } for r in out.results]


def _summary(out: CPMOutput) -> dict[str, Any]:
    ends = [r.last_worked_day for r in out.results if r.last_worked_day]
    return {"project_duration": plain(out.project_duration), "unit": "working days",
            "project_finish": _iso(max(ends, default=None)), "critical_path": out.critical_path,
            "critical_percentage": out.critical_percentage}


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None


# ---------- the actions ----------
def read(given: Mapping[str, Any]) -> dict[str, Any]:
    """What a .xer or P6 XML file holds: its projects, calendars, activities and links."""
    programme, _rows = _source(given, activities=False)
    return programme.view()


def critical_path(given: Mapping[str, Any]) -> dict[str, Any]:
    """The critical path, the float of each activity and, with a band, the near-critical ones."""
    band = parse_near_critical_band(given.get("near_critical_band_days"))
    plan = make_plan(given, band)
    if band is None:
        plan.said["not_given"]["near_critical_band_days"] = (
            "near-critical activities were not picked out: the band is yours to choose, as near_critical_band_days")
    activities = plan.activities()
    if plan.programme is not None and plan.worked is None:
        in_file = {t["code"]: t["float_days"] for t in plan.programme.tasks}
        activities = [{**a, "float_in_file": plain(in_file[a["id"]])} for a in activities]
    return {**plan.summary(), "near_critical": plan.near, "near_critical_band_days": band, "activities": activities}


def look_ahead(given: Mapping[str, Any]) -> dict[str, Any]:
    """The activities worked in the coming weeks, from the data date of the file or from ``as_of``."""
    weeks, days = given.get("weeks"), given.get("days")
    if (weeks is None) == (days is None):
        raise Refused("give how far to look: weeks, or days")
    length, name = (days, "days") if weeks is None else (weeks, "weeks")
    if isinstance(length, bool) or not isinstance(length, int) or not 1 <= length <= 100_000:
        raise Refused(f"{name} is {length!r}; give a whole number of {name}, one or more")
    programme, rows = _source(given)
    as_of, whence = None, "the date you gave"
    if _given(given.get("as_of")):
        as_of = a_date(given["as_of"], "as_of")
    elif programme is not None:
        held = programme.project["data_date"]
        as_of, whence = None if held is None else held.date(), "the data date in the file"
    if as_of is None:
        raise Refused("the look-ahead has no date to start from: " + (
            "the file holds no data date; " if programme is not None else "") + "give as_of (YYYY-MM-DD)")
    if programme is not None:
        entries = [programme.activity(t) for t in programme.tasks if t["finished"] is None]
        done = len(programme.tasks) - len(entries)
    else:
        entries = [{**r, "wbs": r["wbs_code"], "status": r["progress"]} for r in rows if r["progress"] != "complete"]
        done = len(rows) - len(entries)
    out = select_look_ahead(entries, as_of=as_of, window_days=length * (7 if name == "weeks" else 1))
    out.pop("as_of_is_today")
    return {**out, "as_of_from": whence, "finished_left_out": done, "notes": programme.notes if programme else []}


def manpower(given: Mapping[str, Any]) -> dict[str, Any]:
    """People on site by week or month. The peak is the busiest day; crews that never meet are not added together."""
    plan = make_plan(given)
    programme, said = plan.programme, plan.said
    period = given.get("period") if given.get("period") is not None else "week"
    hours = given.get("hours_per_day")
    assigned = None
    if programme is not None:
        assigned, notes = programme.labour()
        said["notes"] += notes
        if not assigned:
            raise Refused("the file assigns no labour hours to its activities" + (f": {'; '.join(notes)}" if notes else ""))
    elif not any(a.resources for a in plan.data.activities):
        raise Refused("no activity has people on it: give resources (trade and count) or manpower")
    elif hours is None:
        said["not_given"]["hours_per_day"] = "man-hours were not worked out: they need hours_per_day"
    result = plan.worked.people(assigned, period) if plan.worked else resource_histogram(
        plan.out.results, plan.data.activities, period_unit=period, task_resources=assigned, calendar=plan.data.calendar,
        project_start=plan.data.project_start, hours_per_day=hours)
    kind = "man_hours" if assigned else "people_of_all_crews"
    return {
        **(plan.worked.head if plan.worked else {}), **said, "period": period, "project_duration": plain(plan.worked.duration if plan.worked else plan.out.project_duration),
        "people_on_busiest_day": result.peak_total,
        "busiest_day": None if result.peak_day is None else result.peak_day + 1, "busiest_date": _iso(result.peak_date),
        "busiest_period": result.peak_period, "total_man_days": result.total_man_days, "total_man_hours": result.total_manhours,
        "by_trade": {"unit": "man-hours" if assigned else "people", "totals": result.by_trade_totals},
        "periods": [{"period": p.label, "people_on_busiest_day": p.peak_persons, "man_days": p.man_days, kind: p.total,
                     "by_trade": p.by_trade} for p in result.periods],
    }


def _side(given: Mapping[str, Any], name: str) -> tuple[list[dict[str, Any]], list[str]]:
    """One side of a comparison: a path, or a mapping with the inputs of a source."""
    value = given.get(name)
    if value is None:
        raise Refused(f"{name} is not given: give a file's path, or file_path, content or activities in a mapping")
    if not isinstance(value, Mapping):
        value = {"file_path": value}
    try:
        value = one_call(value, None, (*SOURCE, "activities"))
    except NotOneCall as exc:
        raise Refused(f"{name}: {exc}") from None
    try:
        programme, rows = _source(value)
    except Refused as exc:
        raise Refused(f"{name}: {exc}") from None
    if programme is None:
        return [{**r, "links": {_link(x["predecessor_id"], x) for x in r["predecessors"]}} for r in rows], []
    return [{"id": t["code"], "name": t["name"], "start": t["start"], "finish": t["finish"], "duration": t["days"],
             "links": {_link(x["id"], x) for x in t["links"]}} for t in programme.tasks], [f"{name}: {n}" for n in programme.notes]


def _link(before: str, link: Mapping[str, Any]) -> str:
    lag = link["lag"]
    return f"{before} {link['type']}" + (f"{'+' if lag > 0 else ''}{plain(lag)}" if lag else "")


def compare(given: Mapping[str, Any]) -> dict[str, Any]:
    """What moved between a baseline and an update of the same schedule, in calendar days."""
    (old, before), (new, after) = _side(given, "baseline"), _side(given, "update")
    out = compare_schedules(old, new)
    for m in out["changed"]:
        m["duration_changed_days"] = plain(m["duration_changed_days"])
    return {**out, "unit": "calendar days (durations: working days)", "notes": [*before, *after]}


def build(given: Mapping[str, Any]) -> dict[str, Any]:
    """A schedule from rows whose every figure says where it comes from. Rows that cannot be built come back by id."""
    built = build_from_rows(given.get("rows"))
    if not built["activities"]:
        raise Refused("no row could be built: " + "; ".join(f"{i}: {', '.join(why)}" for i, why in built["refused"].items()))
    inputs = {**{k: given[k] for k in (*WEEK, "project_start") if k in given}, "activities": built["activities"]}
    plan = make_plan(inputs)
    said, placed = plan.said, {a["id"]: a for a in plan.activities()}
    activities = [{**a, **placed[a["id"]]} for a in built["activities"]]
    if built["refused"]:
        said["notes"].append(f"{len(built['refused'])} rows were not built and are not in this schedule: "
                             f"{shown(list(built['refused']))}")
    return {**plan.summary(), "complete": not built["refused"], "refused": built["refused"],
            "figures_by_basis": built["figures_by_basis"], "assumed_figures": built["assumed_figures"],
            "total_man_hours": plain(sum((exact(a["man_hours"]) for a in activities if a["man_hours"] is not None), Fraction(0)) + 0),
            "activities": activities}


def write_excel(given: Mapping[str, Any]) -> dict[str, Any]:
    """The schedule as an Excel file: ``kind`` simple, or cost_loaded with the S-curve."""
    kind = given.get("kind") if given.get("kind") is not None else "simple"
    if kind not in ("simple", "cost_loaded"):
        raise Refused(f"kind is {kind!r}; it is simple or cost_loaded")
    if not _given(given.get("output_path")):
        raise Refused("give output_path, the path of the .xlsx file to write")
    plan = make_plan(given)
    programme, rows, data, out, said = plan.programme, plan.rows, plan.data, plan.out, plan.said
    assigned, notes = programme.labour() if programme is not None else ([], [])
    if plan.worked is not None and len({t["calendar"] for t in plan.worked.tasks}) > 1:
        said["notes"].append("bars, periods and ES to LF count the working days of one calendar, the one in working_week; durations and "
                             "floats are in days of each activity's own")
    if kind == "simple":
        histogram = None
        if data.calendar is not None and (assigned or any(a.resources for a in data.activities)):
            histogram = plan.worked.people(assigned) if plan.worked and assigned else resource_histogram(
                out.results, data.activities, task_resources=assigned or None, calendar=data.calendar,
                project_start=data.project_start, hours_per_day=given.get("hours_per_day"))
        path = excel.write_schedule_excel(out, given["output_path"], histogram, data.calendar, _warning(plan), given.get("overwrite"))
        return {**plan.summary(), "file": path, "kind": kind, "activity_count": len(rows)}

    said["notes"] += notes
    currency = given.get("currency") if _given(given.get("currency")) else ""
    if not isinstance(currency, str) or (currency and not (currency.strip().isalpha() and len(currency.strip()) == 3)):
        raise Refused(f"currency is {currency!r}; give the three letters of its code")
    if programme is None:
        costs = {r["id"]: r["cost"] for r in rows}
        people = {a.id: sum((exact(x.count) for x in a.resources), Fraction(0)) if a.resources else None for a in data.activities}
    else:
        in_network = {r["id"] for r in rows}
        costs = {t["code"]: sum((money(c, t["code"]) for c in t["costs"]), money(0, "")) if t["costs"] else None
                 for t in programme.tasks if t["code"] in in_network}
        elsewhere = [t["code"] for t in programme.tasks if t["costs"] and t["code"] not in in_network]
        if elsewhere:
            said["notes"].append(f"costs on activities outside the network are not in this workbook: {shown(elsewhere)}")
        people = _heads(assigned, {a.id: a for a in data.activities}, said["notes"])
        if not currency and programme.currency and any(c is not None for c in costs.values()):
            currency = programme.currency
            said["notes"].append(f"the costs are in {currency}, the currency in the file's first line")
    site = None
    if plan.worked is not None:
        lasting = {a.id for a in data.activities if a.duration}
        site = plan.worked.people_by_day([row for row in assigned if row["task_code"] in lasting])
    book, totals = excel.cost_loaded(data.activities, out, costs, people, currency.strip().upper(), data.calendar, data.project_start,
                                     a_text(given.get("title"), "title"), given.get("hours_per_day"), _warning(plan), site)
    return {**totals, **plan.summary(), "file": excel.save(book, given["output_path"], given.get("overwrite")), "kind": kind,
            "activity_count": len(rows)}


def _warning(plan: Plan) -> str:
    """What the first lines of a workbook say when its dates are not Primavera's."""
    return plan.worked.head.get("disagreement", "") if plan.worked else ""


def _heads(assigned: list[dict[str, Any]], activities: dict[str, Activity], notes: list[str]) -> dict[str, Any]:
    """Each activity's people from the hours the file assigns: hours over its days and the hours of a day."""
    people: dict[str, Any] = {}
    stones = []
    for row in assigned:
        days = activities[row["task_code"]].duration
        if not days:
            stones.append(row["task_code"])
            continue
        if not row["hours_per_day"]:
            raise Refused(f"people on {row['task_code']} need the hours of its working day; give hours_per_day")
        people[row["task_code"]] = people.get(row["task_code"], Fraction(0)) + Fraction(row["target_qty"]) / (
            Fraction(days) * Fraction(row["hours_per_day"]))
    if stones:
        notes.append(f"labour on activities of zero days is not in the man-days: {shown(stones)}")
    return people


ACTIONS: dict[str, tuple[Callable[[Mapping[str, Any]], dict[str, Any]], tuple[str, ...]]] = {
    "read": (read, SOURCE),
    "critical_path": (critical_path, (*SOURCE, "activities", *DATES, "near_critical_band_days")),
    "look_ahead": (look_ahead, (*SOURCE, "activities", "weeks", "days", "as_of")),
    "manpower": (manpower, (*SOURCE, "activities", *DATES, "period")),
    "compare": (compare, ("baseline", "update")),
    "build": (build, ("rows", *WEEK, "project_start")),
    "write_excel": (write_excel, (*SOURCE, "activities", *DATES, "output_path", "overwrite", "kind", "currency", "title")),
}


def answer(action: Any, given: Any) -> dict[str, Any]:
    """Do one action. Always a mapping with ``status``: ok, or refused with a ``reason``."""
    try:
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"the action is {action!r}; it is one of {', '.join(ACTIONS)}")
        if not isinstance(given, Mapping):
            raise Refused(f"the input is {given!r}; give a mapping of inputs")
        work, known = ACTIONS[action]
        strange = sorted(str(k) for k in given if k not in known)
        if strange:
            raise Refused(f"{action} does not take {', '.join(strange)}; it takes {', '.join(known)}")
        return {"status": "ok", "action": action, **work(given)}
    except Refused as exc:
        return {"status": "refused", "action": action if isinstance(action, str) else None, "reason": str(exc)}


def ask(inside: Any, beside: Any = None) -> dict[str, Any]:
    """``answer`` for a call of two places: the input, which may be what a request sent, and what the product says beside it."""
    try:
        given = one_call(inside, beside, ("action", *dict.fromkeys(name for _, names in ACTIONS.values() for name in names)), places=PLACES)
    except NotOneCall as exc:
        return {"status": "refused", "action": None, "reason": str(exc)}
    return answer(given.pop("action", None), given)


__all__ = ["ACTIONS", "PLACES", "WorkCalendar", "answer", "ask"]
