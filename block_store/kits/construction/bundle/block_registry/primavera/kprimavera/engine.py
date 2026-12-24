"""What the cpm_engine block does: the critical path of a list of activities and what follows from it, and a .xer turned
into such a list. The passes, the reader and the sheets are this package's own; the actions, fields and refusals are that
block's.

A list counts plain working days of one week. Work under way, date constraints and several calendars need the file: give
``compute`` its ``text`` in place of ``activities``.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from . import excel
from .actions import critical_path
from .critical import needs_a_calendar
from .models import CPMInput, Refused, exact, plain
from .network import (
    CircularDependencyError,
    UnknownActivityError,
    compress_schedule,
    compute_cpm,
    gantt_data,
    parse_near_critical_band,
    resource_histogram,
)
from .onecall import NotOneCall, one_call
from .programme import given_activities, network_input, open_schedule, plain_network
from .reports import select_look_ahead
from .week import a_date, declared_week, needs_working_week

#: The days ``lookahead`` looks ahead when no ``window_days`` is given; the answer names them.
WINDOW = 21


def _envelope(status: str, result: Any = None, error: str | None = None, detail: Any = None) -> dict[str, Any]:
    return {"block_id": "cpm_engine", "status": status, "success": status == "ok", "result": result, "error": error, "detail": detail}


def answer(inside: Any, beside: Any = None) -> dict[str, Any]:
    """Do one ``action`` (compute when none is named). Always a mapping with ``status``: ok with a ``result``; refused,
    failed (a loop, an activity that is not there) or error (no such action) with an ``error``.

    ``inside`` is the input, which may be what a request sent; ``beside`` is what the product says. Where they differ the
    call is refused, and so is a field that its action does not take."""
    try:
        given = one_call(inside, beside, ("action", *dict.fromkeys(name for names in TAKES.values() for name in names)), places=PLACES)
    except NotOneCall as exc:
        return _envelope("refused", error=str(exc))
    action = str(given.get("action") or "compute").lower()
    if action not in ACTIONS:
        return _envelope("error", error=f"unknown action: {action}", detail={"known": list(ACTIONS)})
    strange = sorted(str(k)[:60] for k in given if k != "action" and k not in TAKES[action])
    if strange:
        return _envelope("refused", error=f"{action} does not take {', '.join(strange)}; it takes {', '.join(TAKES[action])}")
    try:
        return _envelope("ok", ACTIONS[action](given))
    except (CircularDependencyError, UnknownActivityError) as exc:
        return _envelope("failed", error=str(exc))
    except Refused as exc:
        return _envelope("refused", error=str(exc))


def _network(given: Mapping[str, Any]) -> tuple[CPMInput, list[str]]:
    """The network with the week, start and band the caller declared, and what was left out of it."""
    activities = given.get("activities")
    if not activities:
        raise Refused("No activities provided")
    if not isinstance(activities, list):
        raise Refused(f"activities is {type(activities).__name__}; give a list of activities")
    rows, said = plain_network(given_activities(activities))
    start = given.get("project_start")
    return network_input(rows, a_date(start, "project_start") if start else None, declared_week(given),
                         parse_near_critical_band(given.get("near_critical_band_days"))), said


def _figures(output: Any, notes: list[str]) -> dict[str, Any]:
    not_given = {} if output.near_critical_band_days is not None else {
        "near_critical_band_days": "near-critical activities were not picked out: the band is yours to choose"}
    if output.results and output.results[0].early_start is None:
        not_given["project_start"] = "no dates: they need project_start, and " + needs_working_week("dates").split(" need ", 1)[1]
    return {
        "project_duration": plain(output.project_duration),
        "project_finish": output.project_finish.isoformat() if output.project_finish else None,
        "critical_path": output.critical_path, "critical_percentage": output.critical_percentage,
        "near_critical": output.near_critical, "near_critical_band_days": output.near_critical_band_days,
        "not_given": not_given, "notes": notes, "results": [r.model_dump(mode="json") for r in output.results],
    }


# ---------- the actions ----------
def _compute(given: Mapping[str, Any]) -> dict[str, Any]:
    text = given.get("text")
    if text is not None and str(text).strip():
        if given.get("activities"):
            raise Refused("give activities, or the text of a .xer, not both")
        names = ("project", "hours_per_day", "work_weekdays", "holidays", "project_start", "data_date", "near_critical_band_days")
        found = critical_path({"content": str(text), **{k: given[k] for k in names if given.get(k) is not None}})
        rows = found.pop("activities")
        return {**found, "results": [{**{k: v for k, v in a.items() if k != "critical"}, "is_critical": a["critical"]} for a in rows]}
    idle = [k for k in _FILE if k != "text" and given.get(k) is not None]
    if idle:
        raise Refused(f"{', '.join(idle)} is for the text of a .xer; the activities given are one schedule in plain working days")
    network, said = _network(given)
    return _figures(compute_cpm(network), said)


def _histogram(given: Mapping[str, Any]) -> dict[str, Any]:
    network, said = _network(given)
    rows = given.get("task_resources")
    if rows is not None and not (isinstance(rows, list) and all(isinstance(r, dict) for r in rows)):
        raise Refused("task_resources must be a list of rows, each with task_code, target_qty and hours_per_day")
    found = resource_histogram(
        compute_cpm(network).results, network.activities, period_unit=str(given.get("period_unit") or "week"),
        task_resources=rows, calendar=network.calendar, project_start=network.project_start, hours_per_day=given.get("hours_per_day"))
    return {**found.model_dump(mode="json"), "notes": said}


def _gantt(given: Mapping[str, Any]) -> dict[str, Any]:
    network, said = _network(given)
    return {"bars": [b.model_dump(mode="json") for b in gantt_data(compute_cpm(network).results)], "notes": said}


def _compress(given: Mapping[str, Any]) -> dict[str, Any]:
    (network, said), reductions = _network(given), given.get("reductions")
    if not isinstance(reductions, dict) or not reductions:
        raise Refused("reductions must be {activity_id: days}")
    revised, saved = compress_schedule(network, {str(k): v for k, v in reductions.items()})
    return {"days_saved": plain(saved), **_figures(revised, said)}


def _parse_xer(given: Mapping[str, Any], full: bool = False) -> dict[str, Any]:
    text = given.get("text") or ""
    if not str(text).strip():
        raise Refused("parse_xer needs the .xer text blob")
    schedule = open_schedule(str(text), given.get("project"), given.get("hours_per_day"))
    if schedule.source != "xer":
        raise Refused("not a Primavera .xer export: it is XML, which the primavera block reads")
    # Durations are None, never a guess, where no calendar gives the hours of a working day.
    kept = ("id", "name", "type", "status", "calendar", "duration", "duration_hours", "remaining_duration", "started", "finished",
            "actual_start", "actual_finish", "constraints", "start", "finish")
    activities = []
    for t in schedule.tasks:
        entry = schedule.activity(t)
        activities.append({**{k: entry[k] for k in kept}, "wbs_code": t["wbs_code"], "resources": [], "predecessors": [
            {"predecessor_id": x["id"], **{k: v for k, v in x.items() if k in ("type", "lag", "lag_calendar")}} for x in entry["predecessors"]]})
    notes = list(schedule.notes)
    why = needs_a_calendar(schedule)
    if why:
        notes.append(f"this list alone has no right critical path, as {why}: compute refuses it; give compute the text of the .xer "
                     "in place of activities")
    if not full:
        return {"activities": activities, "notes": notes}
    view, hours_of = schedule.view(), {t["id"]: plain(t["hours_per_day"]) for t in schedule.tasks}
    return {
        "activities": activities,
        "calendars_parsed": {c["id"]: {k: v for k, v in c.items() if k != "id"} for c in view["calendars"]},
        "task_resources": [{
            "task_id": a["task"], "task_code": a["code"], "rsrc_id": a["resource"],
            "target_qty": _number(a["planned"], notes), "remain_qty": _number(a["remaining"], notes),
            "start_date": a["start"].date().isoformat() if a["start"] else None,
            "end_date": a["finish"].date().isoformat() if a["finish"] else None, "hours_per_day": hours_of[a["task"]],
        } for a in schedule.assignments],
        "resources": {i: {"type": r["type"], "short_name": r["code"] or r["name"] or i, "name": r["name"], "unit_id": r["unit"]}
                      for i, r in schedule.resources.items()},
        "project": view["project"], "projects_in_file": view["projects_in_file"], "notes": notes,
    }


def _parse_xer_full(given: Mapping[str, Any]) -> dict[str, Any]:
    return _parse_xer(given, full=True)


def _lookahead(given: Mapping[str, Any]) -> dict[str, Any]:
    activities, as_of = given.get("activities"), given.get("as_of")
    window = given.get("window_days") if given.get("window_days") is not None else WINDOW
    if isinstance(window, (int, float)) and window < 1:
        raise Refused("window_days must be >= 1")
    if not isinstance(activities, list) or not activities:
        raise Refused("No activities provided")
    return select_look_ahead(activities, as_of=a_date(as_of, "as_of") if as_of else None, window_days=window)


def _write_excel(given: Mapping[str, Any]) -> dict[str, Any]:
    if not given.get("path"):
        raise Refused("write_excel needs an output path")
    network, said = _network(given)
    return {"path": excel.write_schedule_excel(compute_cpm(network), str(given["path"]), calendar=network.calendar, overwrite=given.get("overwrite")), "notes": said}


def _number(text: Any, notes: list[str]) -> Any:
    """A quantity of the file as a number; None for an empty cell, and for one that holds none, which is named."""
    if text is None or not str(text).strip():
        return None
    try:
        return plain(exact(text))
    except ValueError:
        notes.append(f"not a quantity, and left empty: {text!r}")
        return None


ACTIONS = {
    "compute": _compute, "histogram": _histogram, "gantt": _gantt, "compress": _compress, "parse_xer": _parse_xer,
    "parse_xer_full": _parse_xer_full, "lookahead": _lookahead, "write_excel": _write_excel,
}
_NETWORK = ("activities", "project_start", "work_weekdays", "holidays", "near_critical_band_days")
_FILE = ("text", "project", "hours_per_day", "data_date")
#: What each action takes. Anything else is refused by its name.
TAKES = {
    "compute": (*_NETWORK, *_FILE), "histogram": (*_NETWORK, "period_unit", "task_resources", "hours_per_day"), "gantt": _NETWORK,
    "compress": (*_NETWORK, "reductions"), "parse_xer": _FILE[:3], "parse_xer_full": _FILE[:3],
    "lookahead": ("activities", "as_of", "window_days"), "write_excel": (*_NETWORK, "path", "overwrite"),
}
#: What only the program can say: where a file is written, and that one which stands there may go.
PLACES = {"path": "", "overwrite": ""}
