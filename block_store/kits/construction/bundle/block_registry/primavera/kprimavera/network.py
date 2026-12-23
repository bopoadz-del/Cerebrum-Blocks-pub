"""The critical path method: forward and backward pass, float, near-critical band, people on site, compression.

The one kernel. Working days are counted from 0 and are exact, so half-day activities neither vanish nor grow.
"""

from __future__ import annotations

import heapq
from bisect import bisect_right
from datetime import date
from fractions import Fraction
from typing import Any

from .models import (
    Activity,
    CPMInput,
    CPMOutput,
    CPMResult,
    DependencyType,
    GanttBar,
    HistogramPeriod,
    Refused,
    ResourceHistogram,
    WorkCalendar,
    days_through,
    exact,
    first_day,
    hours_of_a_day,
)
from .week import needs_working_week

FS, SS, FF, SF = DependencyType.FS, DependencyType.SS, DependencyType.FF, DependencyType.SF


class CircularDependencyError(Refused):
    """The activities wait for each other in a loop."""


class UnknownActivityError(Refused):
    """A link or a change names an activity the network does not hold."""


def _successors(activities: list[Activity]) -> dict[str, list[tuple[str, DependencyType, Any]]]:
    found: dict[str, list[tuple[str, DependencyType, Any]]] = {a.id: [] for a in activities}
    for a in activities:
        for link in a.predecessors:
            if link.predecessor_id not in found:
                raise UnknownActivityError(f"Activity '{a.id}' references unknown predecessor '{link.predecessor_id}'")
            found[link.predecessor_id].append((a.id, link.type, link.lag))
    return found


def topological_order(activities: list[Activity]) -> list[str]:
    """Activity ids with every predecessor before its successor; ties by id, so the order is always the same."""
    after = _successors(activities)
    waiting = {a.id: len(a.predecessors) for a in activities}
    ready = [i for i, n in waiting.items() if n == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        done = heapq.heappop(ready)
        order.append(done)
        for successor, _type, _lag in after[done]:
            waiting[successor] -= 1
            if waiting[successor] == 0:
                heapq.heappush(ready, successor)
    if len(order) != len(activities):
        loop = sorted(set(waiting) - set(order))
        shown = ", ".join(loop[:20]) + (f" and {len(loop) - 20} more" if len(loop) > 20 else "")
        raise CircularDependencyError(f"Circular dependency among: {shown}")
    return order


def _forward(acts: dict[str, Activity], order: list[str]) -> dict[str, tuple[Any, Any]]:
    out: dict[str, tuple[Any, Any]] = {}
    for i in order:
        a, start = acts[i], 0
        for link in a.predecessors:
            es, ef = out[link.predecessor_id]
            anchor = ef if link.type in (FS, FF) else es
            start = max(start, anchor + link.lag - (a.duration if link.type in (FF, SF) else 0))
        out[i] = (start, start + a.duration)
    return out


def _backward(acts: dict[str, Activity], order: list[str], after: dict[str, list], end: Any) -> dict[str, tuple[Any, Any]]:
    out: dict[str, tuple[Any, Any]] = {}
    for i in reversed(order):
        a, finish = acts[i], end
        for successor, kind, lag in after[i]:
            ls, lf = out[successor]
            anchor = ls if kind in (FS, SS) else lf
            finish = min(finish, anchor - lag + (a.duration if kind in (SS, SF) else 0))
        out[i] = (finish - a.duration, finish)
    return out


def _free_float(i: str, early: dict[str, tuple[Any, Any]], after: dict[str, list], total: Any) -> Any:
    """How far an activity slips before any successor's early dates move; its total float when it has none."""
    slack = []
    for successor, kind, lag in after[i]:
        mine = early[i][1] if kind in (FS, FF) else early[i][0]
        theirs = early[successor][0] if kind in (FS, SS) else early[successor][1]
        slack.append(theirs - mine - lag)
    return max(0, min(slack)) if slack else total


def parse_near_critical_band(value: Any) -> float | None:
    """The near-critical band a caller chose, in working days; None when none was given."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    try:
        band = exact(value)
    except ValueError:
        band = 0
    if band <= 0:
        raise Refused(f"near_critical_band_days must be a positive number of days, got {value!r}")
    return float(band)


def compute_cpm(data: CPMInput) -> CPMOutput:
    """The whole critical path method over one network."""
    activities, band = data.activities, data.near_critical_band_days
    if not activities:
        return CPMOutput(results=[], project_duration=0, critical_path=[], critical_percentage=0.0,
                         near_critical=None if band is None else [], near_critical_band_days=band)
    acts = {a.id: a for a in activities}
    if len(acts) != len(activities):
        seen: set = set()
        twice = sorted({a.id for a in activities if a.id in seen or seen.add(a.id)})
        raise Refused(f"Duplicate activity ids in input: {', '.join(twice[:20])}")
    if data.project_start is not None and data.calendar is None:
        raise Refused(needs_working_week("calendar dates from the project start"))
    order, after = topological_order(activities), _successors(activities)
    early = _forward(acts, order)
    duration = max(ef for _es, ef in early.values())
    late = _backward(acts, order, after, duration)

    dates: list[date] = []
    if data.project_start is not None:
        furthest = max(max(ef for _es, ef in early.values()), max(lf for _ls, lf in late.values()))
        dates = data.calendar.working_dates(data.project_start, days_through(furthest) + 1)

    def on(day: int) -> date | None:
        return dates[day] if dates and day >= 0 else None

    results = []
    for i in order:
        (es, ef), (ls, lf), a = early[i], late[i], acts[i]
        total = ls - es
        results.append(CPMResult(
            id=a.id, name=a.name, duration=a.duration, early_start_day=es, early_finish_day=ef,
            late_start_day=ls, late_finish_day=lf, total_float=total, free_float=_free_float(i, early, after, total),
            is_critical=total <= 0,
            early_start=on(first_day(es)), early_finish=on(days_through(ef)),
            late_start=on(first_day(ls)), late_finish=on(days_through(lf)),
            last_worked_day=on(max(days_through(ef) - 1, 0)),
        ))
    critical = sorted((r for r in results if r.is_critical), key=lambda r: (r.early_start_day, r.early_finish_day))
    return CPMOutput(
        results=results, project_duration=duration, project_finish=on(days_through(duration)),
        critical_path=[r.id for r in critical],
        critical_percentage=round(len(critical) / len(results) * 100, 1),
        near_critical=None if band is None else [r.id for r in results if 0 < r.total_float <= exact(band)],
        near_critical_band_days=band,
    )


# ---------- people on site ----------
def period_bounds(period_unit: str, last_day: int, calendar: WorkCalendar | None,
                  project_start: date | None = None) -> list[tuple[int, int]]:
    """The working days ``[start, end)`` of each period. A week is as many working days as the project's own week
    has; a month is the working days of one calendar month, which needs the project start."""
    if period_unit not in ("week", "month"):
        raise Refused(f"period_unit must be 'week' or 'month', got {period_unit!r}")
    if last_day <= 0:
        return []
    if calendar is None:
        raise Refused(needs_working_week(f"{period_unit}ly periods"))
    if period_unit == "week":
        length = calendar.days_per_week
        return [(k, min(k + length, last_day)) for k in range(0, last_day, length)]
    if project_start is None:
        raise Refused("monthly periods need the project start date, as project_start (YYYY-MM-DD), to place the "
                      "working days in calendar months.")
    dates, bounds, first = calendar.working_dates(project_start, last_day), [], 0
    for day in range(1, last_day):
        if (dates[day].year, dates[day].month) != (dates[day - 1].year, dates[day - 1].month):
            bounds.append((first, day))
            first = day
    return [*bounds, (first, last_day)]


def _histogram(loads: list[tuple[Any, Any, str, Any, Any]], bounds: list[tuple[int, int]], period_unit: str,
               calendar: WorkCalendar | None, project_start: date | None) -> dict[str, Any]:
    """``loads``: (start, end, trade, people, what it adds to a period's total for each day; None: the people once)."""
    ends = [end for _start, end in bounds]
    people: dict[int, Fraction] = {}
    totals: list[dict[str, Any]] = [{} for _ in bounds]
    man_days = [Fraction(0) for _ in bounds]
    for start, end, trade, heads, per_day in loads:
        for day in range(first_day(start), days_through(end)):
            people[day] = people.get(day, Fraction(0)) + heads
        for p in range(bisect_right(ends, first_day(start)), len(bounds)):
            overlap = min(end, bounds[p][1]) - max(start, bounds[p][0])
            if overlap <= 0:
                break
            totals[p][trade] = totals[p].get(trade, 0) + (heads if per_day is None else per_day * overlap)
            man_days[p] += heads * overlap
    peaks = [Fraction(0) for _ in bounds]
    for day, heads in people.items():
        p = min(bisect_right(ends, day), len(bounds) - 1)
        peaks[p] = max(peaks[p], heads)
    top = min(people, key=lambda d: (-people[d], d)) if people else None
    periods = [HistogramPeriod(
        index=p, label=f"{period_unit[0].upper()}{p + 1}", total=round(float(sum(totals[p].values())), 2),
        by_trade={k: round(float(v), 2) for k, v in totals[p].items()},
        peak_persons=round(float(peaks[p]), 2), man_days=round(float(man_days[p]), 2),
    ) for p in range(len(bounds))]
    dated = top is not None and calendar is not None and project_start is not None
    return {
        "period_unit": period_unit, "periods": periods,
        "peak_total": round(float(people[top]), 2) if top is not None else 0.0,
        "peak_period": periods[min(bisect_right(ends, top), len(bounds) - 1)].label if top is not None else "",
        "peak_day": top, "peak_date": calendar.nth_working_day(project_start, top) if dated else None,
        "total_man_days": round(float(sum(man_days)), 2),
    }


def resource_histogram(
    results: list[CPMResult],
    activities: list[Activity],
    period_unit: str = "week",
    task_resources: list[dict[str, Any]] | None = None,
    calendar: WorkCalendar | None = None,
    project_start: date | None = None,
    hours_per_day: Any = None,
) -> ResourceHistogram:
    """People on site over time, from each activity's early dates.

    The peak is the busiest DAY: two crews that never work on the same day are never added together. Crews come from
    ``Activity.resources``; ``task_resources`` (the hours a file assigns, each with its ``hours_per_day``) replace them.
    Man-hours of crews are given only when ``hours_per_day`` is.
    """
    hours = hours_of_a_day(hours_per_day)
    span = {r.id: (r.early_start_day, r.early_finish_day) for r in results}
    last_day = days_through(max((ef for _es, ef in span.values()), default=0))
    bounds = period_bounds(period_unit, last_day, calendar, project_start)
    by_trade: dict[str, Any] = {}
    loads: list[tuple[Any, Any, str, Any, Any]] = []
    if task_resources:
        for row in task_resources:
            code = row.get("task_code")
            try:
                qty = exact(row.get("target_qty") or 0)
            except ValueError:
                qty = -1
            if qty < 0:
                raise Refused(f"the hours assigned to {code!r} are {row.get('target_qty')!r}; give zero or more")
            if qty == 0:
                continue
            if code not in span or not bounds:
                raise Refused(f"the hours assigned to {code!r} cannot be placed: it has no dates in this network")
            day = hours_of_a_day(row.get("hours_per_day")) or hours
            if not day:
                raise Refused(f"people on site need the hours of a working day for {code!r}: give hours_per_day")
            es, ef = span[code]
            if ef == es:  # hours on a milestone are worked on the day it falls
                es = min(first_day(es), last_day - 1)
                ef = es + 1
            trade = str(row.get("trade") or row.get("rsrc_id") or "unassigned")
            per_day = Fraction(qty) / (ef - es)
            loads.append((es, ef, trade, per_day / day, per_day))
            by_trade[trade] = by_trade.get(trade, 0) + qty
    else:
        for a in activities:
            if a.id not in span:
                raise Refused(f"Activity '{a.id}' has no CPM result: pass the results of the same network")
            for res in a.resources:
                heads = exact(res.count)
                by_trade[res.trade] = by_trade.get(res.trade, 0) + heads
                if heads > 0 and span[a.id][1] > span[a.id][0]:
                    loads.append((*span[a.id], res.trade, heads, None))
    out = _histogram(loads, bounds, period_unit, calendar, project_start)
    if task_resources:
        out["total_manhours"] = round(float(sum(by_trade.values())), 2)
    elif hours is not None:
        out["total_manhours"] = round(float(sum((ef - es) * n for es, ef, _t, n, _d in loads) * hours), 2)
    return ResourceHistogram(by_trade_totals={k: round(float(v), 2) for k, v in by_trade.items()}, **out)


# ---------- bars and compression ----------
def gantt_data(results: list[CPMResult]) -> list[GanttBar]:
    """One bar for each activity, by early start and then early finish."""
    bars = [GanttBar(id=r.id, name=r.name, start_day=r.early_start_day, end_day=r.early_finish_day,
                     is_critical=r.is_critical) for r in results]
    return sorted(bars, key=lambda b: (b.start_day, b.end_day))


def compress_schedule(data: CPMInput, reductions: dict[str, Any]) -> tuple[CPMOutput, Any]:
    """The network with working days taken from named activities, and the days the project gains by it."""
    acts = {a.id: a for a in data.activities}
    unknown = set(reductions) - set(acts)
    if unknown:
        raise UnknownActivityError(f"Unknown activity ids: {', '.join(sorted(unknown))}")
    cuts = {}
    for i, days in reductions.items():
        try:
            cuts[i] = exact(days)
        except ValueError:
            raise Refused(f"the days to take from {i} are {days!r}, not a number") from None
        if not 0 <= cuts[i] <= acts[i].duration:
            raise Refused(f"cannot take {days} days from {i}: it lasts {float(acts[i].duration):g}")
    shorter = [a.model_copy(update={"duration": a.duration - cuts[a.id]}) if a.id in cuts else a for a in data.activities]
    before, after = compute_cpm(data), compute_cpm(data.model_copy(update={"activities": shorter}))
    return after, before.project_duration - after.project_duration
