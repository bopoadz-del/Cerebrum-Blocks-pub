"""Primavera Parser Block - Parse Oracle Primavera P6 XER schedule files

The file is read and the critical path worked out by the primavera block's code
(``block_registry/primavera/kprimavera``); this block keeps its own actions, fields and refusals.
"""

import os
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.primavera.kprimavera.models import Refused, exact, plain
from block_registry.primavera.kprimavera.network import (
    compute_cpm,
    parse_near_critical_band,
)
from block_registry.primavera.kprimavera.programme import (
    Programme,
    decode,
    network_input,
    open_schedule,
)


class PrimaveraParserBlock(UniversalBlock):
    auto_validate = False
    name = "primavera_parser"
    version = "1.0.0"
    description = "Parse Primavera P6 .xer schedule files: critical path, low-float activities, milestones, resource definitions"
    layer = 3
    tags: ClassVar[list[str]] = ["domain", "construction", "schedule", "primavera", "xer", "cpm"]
    requires: ClassVar[list[str]] = []

    default_config: ClassVar[dict[str, Any]] = {
        "include_resources": True,
        "critical_float_days": 0,
    }

    ui_schema: ClassVar[dict[str, Any]] = {
        "input": {
            "type": "file",
            "accept": [".xer"],
            "placeholder": "Upload Primavera P6 .xer schedule file...",
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "activity_count", "type": "number", "label": "Activities"},
                {"name": "critical_path", "type": "list", "label": "Critical Path"},
                {"name": "low_float_activities", "type": "list", "label": "Low-Float Activities"},
                {"name": "milestones", "type": "list", "label": "Milestones"},
                {"name": "schedule_data", "type": "json", "label": "Schedule Summary"},
            ],
        },
        "quick_actions": [
            {"icon": "️", "label": "Low-Float Activities", "prompt": "Show activities with total float at or below the threshold"},
            {"icon": "", "label": "Milestones", "prompt": "List all project milestones"},
            {"icon": "", "label": "Resource Definitions", "prompt": "Show resource definitions from the RSRC table"},
        ],
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}

        file_path = data.get("file_path") or params.get("file_path") or data.get("text") or data.get("input") or (input_data if isinstance(input_data, str) else "")
        if not file_path:
            return {"status": "error", "error": "No file_path provided — requires a Primavera P6 .xer file"}
        if not isinstance(file_path, str):
            return {"status": "error", "error": f"file_path is {file_path!r}; give the path of a .xer file"}
        if not os.path.isfile(file_path):
            return {"status": "error", "error": f"File not found: {file_path}"}
        if not file_path.lower().endswith(".xer"):
            return {"status": "error", "error": "File must be a .xer Primavera export"}

        def given(name: str, default: Any = None) -> Any:
            value = data.get(name)
            return value if value is not None else params.get(name, default)

        try:
            text = _text(file_path)
            if not text.strip():
                return {"status": "error", "error": f"the file is empty: {file_path}"}
            schedule = open_schedule(text, given("project"), given("hours_per_day"))
            band = parse_near_critical_band(given("near_critical_band_days"))
        except Refused as exc:
            return {"status": "error", "error": str(exc)}
        except Exception as e:  # noqa: BLE001 - a file that cannot be opened or decrypted is an answer, not a crash
            return {"status": "error", "error": f"XER parse error: {e}"}
        if schedule.source != "xer":
            return {"status": "error", "error": "the file is XML, not a .xer export; the primavera block reads P6 XML"}

        threshold = given("critical_float_days", self.config.get("critical_float_days", 0))
        try:
            threshold = exact(threshold)
        except ValueError:
            return {"status": "error", "error": f"critical_float_days is {threshold!r}; give a number of days"}
        include_resources = given("include_resources", self.config.get("include_resources", True))

        activities = _activities(schedule)
        parents = {w["id"]: w["parent"] for w in schedule.wbs}
        wbs = [{"id": w["id"], "code": w["code"], "name": w["name"], "parent_id": w["parent"], "level": _depth(w, parents)}
               for w in schedule.wbs]
        resources = [{"id": r["id"], "name": r["name"], "short_name": r["code"], "type": r["type"], "unit_type": r["unit"]}
                     for r in schedule.resources.values()] if include_resources else []
        # The low-float filter is over the floats the file states; the critical path is worked out below.
        low_float = [a for a in activities if a["total_float_days"] is not None and a["total_float_days"] <= threshold]
        milestones = [a for a in activities if a["type"] in ("TT_Mile", "TT_FinMile", "TT_StartMile")]
        starts = [a["start"] for a in activities if a["start"]]
        finishes = [a["finish"] for a in activities if a["finish"]]
        project = schedule.project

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
                    # P6's data date; the planned start stands in for it as an as-of date when the file has none
                    "data_date": _iso(project["data_date"] or project["planned_start"]),
                    "must_finish": _iso(project["must_finish"]), "scheduled_finish": _iso(project["scheduled_finish"]),
                },
                "projects_in_file": schedule.projects,
                "activity_count": len(activities),
                "wbs_count": len(wbs),
                "resource_definition_count": len(resources),
                "project_start": min(starts, default=None),
                "project_finish": max(finishes, default=None),
                "low_float_activity_count": len(low_float),
                "milestone_count": len(milestones),
            },
            "critical_path": [],
            "low_float_activities": low_float[:cap("max_low_float_activities", 500)],
            "_note": "computed via real CPM forward+backward pass",
            "milestones": milestones[:cap("max_milestones", 500)],
            "activities": activities[:cap("max_activities", 5000)],
            "wbs": wbs[:cap("max_wbs", 2000)],
            "resource_definitions": resources[:cap("max_resources", 200)],
            "activity_count": len(activities),
            "notes": list(schedule.notes),
        }
        # Say a cut list out loud: a cap that has to be inferred reads as completeness.
        response["activities_returned"] = len(response["activities"])
        response["activities_truncated"] = len(response["activities"]) < len(activities)
        if response["activities_truncated"]:
            response["truncation_note"] = (
                f"activities list capped at {len(response['activities'])} of "
                f"{len(activities)} (raise params.max_activities or pass 0 for "
                "all); CPM below is computed on the FULL network regardless."
            )

        # The critical path names activities by code: join on activities[].code.
        try:
            rows, said = schedule.network()
            out = compute_cpm(network_input(rows, None, None, band))
            response["notes"] += said
            response["critical_path"] = list(out.critical_path)
            response["cpm"] = {
                "total_duration_days": plain(out.project_duration),
                "critical_path_activity_ids": list(out.critical_path),
                "near_critical_activity_ids": out.near_critical,
                "near_critical_band_days": band,
                "per_activity_float": {r.id: plain(r.total_float) for r in out.results},
                "id_space": "task_code (matches activities[].code)",
            }
            if band is None:
                response["notes"].append("near-critical activities were not picked out: the band is the caller's to "
                                         "choose, as near_critical_band_days")
        except Refused as exc:
            response["cpm_error"] = str(exc)
            response["_note"] = (
                "low_float_activities is a total_float filter, "
                "not a CPM driving-path analysis (CPM failed; see cpm_error)"
            )
        response["calendars_parsed"] = {
            c["id"]: {"name": c["name"], "hours_per_day": None if c["hours_per_day"] is None else float(c["hours_per_day"]),
                      "work_weekdays": c["data"]["week"] if c["data"] else None,
                      "holidays": [d.isoformat() for d in c["data"]["holidays"]] if c["data"] else None}
            for c in schedule.calendars.values()}
        response["task_resources_count"] = len(schedule.assignments)
        return response


def _text(path: str) -> str:
    """The export's text; decrypted when DATA_ENCRYPTION_KEY is set, as it is otherwise."""
    from app.core.file_crypto import open_plaintext

    with open_plaintext(path) as plain_path, open(plain_path, "rb") as f:
        return decode(f.read())


def _activities(schedule: Programme) -> list[dict]:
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
    return day.isoformat() if day is not None else None


def _depth(wbs: dict[str, Any], parents: dict[str, str]) -> int:
    """How far down the breakdown a node stands: 0 at the top."""
    seen, node = set(), wbs["id"]
    while parents.get(node) in parents and node not in seen:
        seen.add(node)
        node = parents[node]
    return len(seen)
