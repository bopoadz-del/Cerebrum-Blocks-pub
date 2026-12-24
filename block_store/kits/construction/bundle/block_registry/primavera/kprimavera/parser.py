"""What the primavera_parser block does: one .xer file as tables of activities, milestones, resources and WBS, with its
critical path. The reader and the passes are this package's own; the fields and refusals are that block's."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from typing import Any

from .actions import DATES, make_plan
from .models import Refused, exact, plain
from .network import parse_near_critical_band
from .onecall import NotOneCall, one_call
from .programme import Programme, decode, open_schedule

DEFAULTS = {"include_resources": True, "critical_float_days": 0}
#: The path goes by several names: a Store that is handed a bare text puts it under ``text``.
PATHS = ("file_path", "text", "input", "url")
#: What only the program can say, and what a request sends in its stead.
PLACES = {"file_path": "; send the file's own text as content instead"}
TAKES = ("file_path", "content", "project", "hours_per_day", "near_critical_band_days", *DEFAULTS, *DATES, "max_activities", "max_low_float_activities",
         "max_milestones", "max_wbs", "max_resources")


def _bytes(path: str) -> bytes:
    with open(path, "rb") as f:
        return f.read()


def _error(why: str) -> dict[str, Any]:
    return {"status": "error", "error": why}


def answer(input_data: Any, params: Mapping[str, Any] | None = None, config: Any = None,
           read: Callable[[str], bytes] = _bytes) -> dict[str, Any]:
    """The schedule in a .xer: ``status`` success with its tables, or error with the reason. ``read`` opens the file; a
    product that keeps its files encrypted gives its own. ``params`` is what the product says beside the input; where the two
    differ the call is refused."""
    config = config if config is not None else DEFAULTS
    try:
        call = one_call({"file_path": input_data} if isinstance(input_data, (str, os.PathLike)) else input_data, params, TAKES, (PATHS,), PLACES)
    except NotOneCall as exc:
        return _error(str(exc))
    file_path, content = call.get("file_path"), call.get("content")
    if content is not None:
        if file_path:
            return _error("give file_path or content, not both")
        if not isinstance(content, (str, bytes, bytearray)):
            return _error("content must be the text of a .xer file")
        file_path = "the content that was sent"
    elif not file_path:
        return _error("No file_path provided — requires a Primavera P6 .xer file")
    elif not isinstance(file_path, str):
        return _error(f"file_path is {file_path!r}; give the path of a .xer file")
    elif not os.path.isfile(file_path):
        return _error(f"File not found: {file_path}")
    elif not file_path.lower().endswith(".xer"):
        return _error("File must be a .xer Primavera export")

    given = call.get

    try:
        text = content if isinstance(content, str) else decode(bytes(content) if content is not None else read(file_path))
        if not text.strip():
            return _error(f"the file is empty: {file_path}")
        schedule = open_schedule(text, given("project"), given("hours_per_day"))
        band = parse_near_critical_band(given("near_critical_band_days"))
    except Refused as exc:
        return _error(str(exc))
    except Exception as exc:  # noqa: BLE001 - a file that cannot be opened or decrypted is an answer, not a crash
        return _error(f"XER parse error: {exc}")
    if schedule.source != "xer":
        return _error("the file is XML, not a .xer export; the primavera block reads P6 XML")

    threshold = given("critical_float_days", config.get("critical_float_days", 0))
    try:
        threshold = exact(threshold)
    except ValueError:
        return _error(f"critical_float_days is {threshold!r}; give a number of days")
    activities = _activities(schedule)
    parents = {w["id"]: w["parent"] for w in schedule.wbs}
    wbs = [{"id": w["id"], "code": w["code"], "name": w["name"], "parent_id": w["parent"], "level": _depth(w, parents)}
           for w in schedule.wbs]
    resources = [{"id": r["id"], "name": r["name"], "short_name": r["code"], "type": r["type"], "unit_type": r["unit"]}
                 for r in schedule.resources.values()] if given("include_resources", config.get("include_resources", True)) else []
    # The low-float filter is over the floats the file states; the critical path is worked out below.
    low_float = [a for a in activities if a["total_float_days"] is not None and a["total_float_days"] <= threshold]
    milestones = [a for a in activities if a["type"] in ("TT_Mile", "TT_FinMile", "TT_StartMile")]
    project, notes = schedule.project, list(schedule.notes)
    if project["data_date"] is None:
        notes.append("the file holds no data date")

    # The caps are the caller's (``max_*``, 0 for all of them). ``activity_count`` is always the true total.
    def cap(name: str, default: int) -> int | None:
        try:
            n = int(given(name, default))
        except (TypeError, ValueError):
            n = default
        return n if n > 0 else None

    response: dict[str, Any] = {
        "status": "success",
        "schedule_data": {
            "project": {
                "id": project["id"], "name": project["name"], "planned_start": _iso(project["planned_start"]),
                "data_date": _iso(project["data_date"]), "must_finish": _iso(project["must_finish"]),
                "scheduled_finish": _iso(project["scheduled_finish"]),
            },
            "projects_in_file": schedule.projects, "activity_count": len(activities), "wbs_count": len(wbs),
            "resource_definition_count": len(resources),
            "project_start": min((a["start"] for a in activities if a["start"]), default=None),
            "project_finish": max((a["finish"] for a in activities if a["finish"]), default=None),
            "low_float_activity_count": len(low_float), "milestone_count": len(milestones),
        },
        "critical_path": [],
        "low_float_activities": low_float[:cap("max_low_float_activities", 500)],
        "_note": "computed via real CPM forward+backward pass",
        "milestones": milestones[:cap("max_milestones", 500)],
        "activities": activities[:cap("max_activities", 5000)],
        "wbs": wbs[:cap("max_wbs", 2000)],
        "resource_definitions": resources[:cap("max_resources", 200)],
        "activity_count": len(activities),
        "notes": notes,
    }
    # Say a cut list out loud: a cap that has to be inferred reads as completeness.
    response["activities_returned"] = len(response["activities"])
    response["activities_truncated"] = len(response["activities"]) < len(activities)
    if response["activities_truncated"]:
        response["truncation_note"] = (
            f"activities list capped at {len(response['activities'])} of {len(activities)} (raise params.max_activities or pass 0 for "
            "all); CPM below is computed on the FULL network regardless.")
    for name, whole in (("low_float_activities", low_float), ("milestones", milestones), ("wbs", wbs), ("resource_definitions", resources)):
        if len(response[name]) < len(whole):
            notes.append(f"{name} holds the first {len(response[name])} of {len(whole)}: pass max_{_CAPS.get(name, name)} 0 for all")

    # The critical path names activities by code: join on activities[].code.
    try:
        plan = make_plan({k: v for k in DATES if (v := given(k)) is not None}, band, schedule)
        summary, placed = plan.summary(), plan.activities()
        notes += [n for n in summary["notes"] if n not in notes]
        response["critical_path"] = list(summary["critical_path"])
        response["cpm"] = {
            "total_duration_days": summary["project_duration"], "project_finish": summary["project_finish"],
            "critical_path_activity_ids": list(summary["critical_path"]), "longest_path_activity_ids": summary.get("longest_path"),
            "near_critical_activity_ids": plan.near, "near_critical_band_days": band,
            "per_activity_float": {a["id"]: a["total_float"] for a in placed},
            "agrees_with_primavera": summary["agrees_with_primavera"], "primavera": summary["primavera"],
            "id_space": "task_code (matches activities[].code)",
        }
        if summary.get("disagreement"):
            response = {"status": "success", "disagreement": summary["disagreement"], **response}
            response["_note"] = summary["disagreement"]
        if band is None:
            notes.append("near-critical activities were not picked out: the band is the caller's to choose, as near_critical_band_days")
    except Refused as exc:
        response["cpm_error"] = str(exc)
        response["_note"] = ("low_float_activities is a total_float filter, not a CPM driving-path analysis (CPM failed; see cpm_error)")
    response["calendars_parsed"] = {
        c["id"]: {"name": c["name"], "hours_per_day": None if c["hours_per_day"] is None else float(c["hours_per_day"]),
                  "work_weekdays": c["data"]["week"] if c["data"] else None,
                  "holidays": [d.isoformat() for d in c["data"]["holidays"]] if c["data"] else None}
        for c in schedule.calendars.values()}
    response["task_resources_count"] = len(schedule.assignments)
    return response


_CAPS = {"resource_definitions": "resources"}


def _activities(schedule: Programme) -> list[dict[str, Any]]:
    """Each activity in this block's own fields, by start. Days are of the activity's own calendar; what the file
    does not give is None."""
    rows = [{
        "id": t["id"], "code": t["code"], "name": t["name"], "type": t["type"], "status": t["status"],
        "start": _iso(t["start"]), "finish": _iso(t["finish"]),
        "original_duration_days": plain(t["days"]), "remaining_duration_days": plain(t["remaining_days"]),
        "total_float_days": plain(t["float_days"]), "percent_complete": plain(t["percent"]), "wbs_id": t["wbs"],
        "hours_per_day": plain(t["hours_per_day"]),
    } for t in schedule.tasks]
    return sorted(rows, key=lambda a: a["start"] or "9999")


def _iso(day: Any) -> str | None:
    return None if day is None else day.isoformat()[:10]


def _depth(wbs: dict[str, Any], parents: dict[str, str]) -> int:
    """How far down the breakdown a node stands: 0 at the top."""
    seen, node = set(), wbs["id"]
    while parents.get(node) in parents and node not in seen:
        seen.add(node)
        node = parents[node]
    return len(seen)
