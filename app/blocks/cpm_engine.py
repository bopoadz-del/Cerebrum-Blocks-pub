"""CPM engine block: the critical path of a list of activities, and what follows from it.

The passes, float, people on site, bars and compression are the primavera block's
kernel (``block_registry/primavera/kprimavera``), which also reads the .xer. This
block keeps its own actions and refusals. The working week, its holidays and the
near-critical band are the caller's: none is assumed, and one that was needed and
not given is named under ``not_given``.
"""
from __future__ import annotations

from typing import Any, ClassVar

from pydantic import ValidationError

from app.core.universal_base import UniversalBlock
from block_registry.primavera.kprimavera import excel
from block_registry.primavera.kprimavera.models import CPMInput, Refused, exact, plain
from block_registry.primavera.kprimavera.network import (
    CircularDependencyError,
    UnknownActivityError,
    compress_schedule,
    compute_cpm,
    gantt_data,
    parse_near_critical_band,
    resource_histogram,
)
from block_registry.primavera.kprimavera.programme import open_schedule
from block_registry.primavera.kprimavera.reports import select_look_ahead
from block_registry.primavera.kprimavera.week import (
    a_date,
    declared_week,
    needs_working_week,
)


def _envelope(status, result=None, error=None, detail=None):
    return {
        "block_id": "cpm_engine",
        "status": status,
        "success": status == "ok",
        "result": result,
        "error": error,
        "detail": detail,
    }


class CpmEngineBlock(UniversalBlock):
    auto_validate = False
    name = "cpm_engine"
    version = "1.0.0"
    description = (
        "Critical Path Method engine - ES/EF/LS/LF, "
        "total/free float, critical path, near-critical band, people on site by the busiest day, schedule "
        "compression, Primavera P6 XER parsing, look-ahead windowing and "
        "schedule Excel export. Circular-dependency detection refuses a "
        "cycle instead of computing nonsense; an unknown activity id is "
        "refused. The working week and the band are declared by the caller, never assumed. "
        "Pure computation, no AI, no network."
    )
    layer = 3
    tags: ClassVar[list[str]] = ["construction", "schedule", "cpm", "critical-path", "primavera"]
    requires: ClassVar[list[str]] = []

    default_config: ClassVar[dict[str, Any]] = {}

    ui_schema: ClassVar[dict[str, Any]] = {
        "input": {
            "type": "json",
            "placeholder": '{"action": "compute", "activities": [{"id": "A", "duration": 5, "predecessors": []}]}',
            "multiline": True,
        },
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        # what the call says itself wins over the parameters beside it
        given = {**params, **{k: v for k, v in data.items() if v is not None}}
        action = str(given.get("action") or "compute").lower()
        actions = {
            "compute": self._compute, "histogram": self._histogram, "gantt": self._gantt, "compress": self._compress,
            "parse_xer": self._parse_xer, "parse_xer_full": self._parse_xer_full, "lookahead": self._lookahead,
            "write_excel": self._write_excel,
        }
        if action not in actions:
            return _envelope("error", error=f"unknown action: {action}", detail={"known": list(actions)})
        try:
            return actions[action](given)
        except ValidationError as exc:
            return _envelope("refused", error=_in_words(exc))
        except (CircularDependencyError, UnknownActivityError) as exc:
            return _envelope("failed", error=str(exc))
        except Refused as exc:
            return _envelope("refused", error=str(exc))
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("failed", error=f"{type(exc).__name__}: {exc}")

    # -- helpers ----------------------------------------------------------
    @staticmethod
    def _input(given: dict) -> CPMInput:
        """The network with the week, start and band the caller declared."""
        activities = given.get("activities")
        if not activities:
            raise Refused("No activities provided")
        if not isinstance(activities, list):
            raise Refused(f"activities is {type(activities).__name__}; give a list of activities")
        start = given.get("project_start")
        return CPMInput(
            activities=activities, project_start=a_date(start, "project_start") if start else None,
            calendar=declared_week(given), near_critical_band_days=parse_near_critical_band(given.get("near_critical_band_days")),
        )

    @staticmethod
    def _output_dict(output) -> dict[str, Any]:
        not_given = {} if output.near_critical_band_days is not None else {
            "near_critical_band_days": "near-critical activities were not picked out: the band is yours to choose"}
        if output.results and output.results[0].early_start is None:
            not_given["project_start"] = "no dates: they need project_start, and " + needs_working_week("dates").split(" need ", 1)[1]
        return {
            "project_duration": plain(output.project_duration),
            "project_finish": output.project_finish.isoformat() if output.project_finish else None,
            "critical_path": output.critical_path,
            "critical_percentage": output.critical_percentage,
            "near_critical": output.near_critical,
            "near_critical_band_days": output.near_critical_band_days,
            "not_given": not_given,
            "results": [r.model_dump(mode="json") for r in output.results],
        }

    # -- actions ----------------------------------------------------------
    def _compute(self, given: dict) -> dict:
        return _envelope("ok", self._output_dict(compute_cpm(self._input(given))))

    def _histogram(self, given: dict) -> dict:
        network = self._input(given)
        rows = given.get("task_resources")
        if rows is not None and not (isinstance(rows, list) and all(isinstance(r, dict) for r in rows)):
            raise Refused("task_resources must be a list of rows, each with task_code, target_qty and hours_per_day")
        histogram = resource_histogram(
            compute_cpm(network).results, network.activities, period_unit=str(given.get("period_unit") or "week"),
            task_resources=rows, calendar=network.calendar, project_start=network.project_start,
            hours_per_day=given.get("hours_per_day"),
        )
        return _envelope("ok", histogram.model_dump(mode="json"))

    def _gantt(self, given: dict) -> dict:
        bars = gantt_data(compute_cpm(self._input(given)).results)
        return _envelope("ok", {"bars": [b.model_dump(mode="json") for b in bars]})

    def _compress(self, given: dict) -> dict:
        network, reductions = self._input(given), given.get("reductions")
        if not isinstance(reductions, dict) or not reductions:
            raise Refused("reductions must be {activity_id: days}")
        revised, saved = compress_schedule(network, {str(k): v for k, v in reductions.items()})
        return _envelope("ok", {"days_saved": plain(saved), **self._output_dict(revised)})

    def _parse_xer(self, given: dict, full: bool = False) -> dict:
        text = given.get("text") or ""
        if not str(text).strip():
            raise Refused("parse_xer needs the .xer text blob")
        schedule = open_schedule(str(text), given.get("project"), given.get("hours_per_day"))
        if schedule.source != "xer":
            raise Refused("not a Primavera .xer export: it is XML, which the primavera block reads")
        # Durations are None, never a guess, where no calendar gives the hours of a working day.
        activities = [{
            "id": t["code"], "name": t["name"], "type": t["kind"], "duration": plain(t["days"]),
            "duration_hours": plain(t["hours"]), "wbs_code": t["wbs_code"], "resources": [],
            "predecessors": [{"predecessor_id": x["id"], "type": x["type"], "lag": plain(x["lag"])} for x in t["links"]],
        } for t in schedule.tasks]
        if not full:
            return _envelope("ok", {"activities": activities, "notes": schedule.notes})
        view = schedule.view()
        return _envelope("ok", {
            "activities": activities,
            "calendars_parsed": {c["id"]: {k: v for k, v in c.items() if k != "id"} for c in view["calendars"]},
            "task_resources": [{
                "task_id": a["task"], "task_code": a["code"], "rsrc_id": a["resource"],
                "target_qty": _number(a["planned"], schedule.notes), "remain_qty": _number(a["remaining"], schedule.notes),
                "start_date": a["start"].isoformat() if a["start"] else None,
                "end_date": a["finish"].isoformat() if a["finish"] else None,
                "hours_per_day": next(plain(t["hours_per_day"]) for t in schedule.tasks if t["id"] == a["task"]),
            } for a in schedule.assignments],
            "resources": {i: {"type": r["type"], "short_name": r["code"] or r["name"] or i, "name": r["name"], "unit_id": r["unit"]}
                          for i, r in schedule.resources.items()},
            "project": view["project"], "projects_in_file": view["projects_in_file"], "notes": schedule.notes,
        })

    def _parse_xer_full(self, given: dict) -> dict:
        return self._parse_xer(given, full=True)

    def _lookahead(self, given: dict) -> dict:
        activities, as_of = given.get("activities"), given.get("as_of")
        window = given.get("window_days") if given.get("window_days") is not None else 21
        if isinstance(window, (int, float)) and window < 1:
            raise Refused("window_days must be >= 1")
        if not isinstance(activities, list) or not activities:
            raise Refused("No activities provided")
        return _envelope("ok", select_look_ahead(activities, as_of=a_date(as_of, "as_of") if as_of else None, window_days=window))

    def _write_excel(self, given: dict) -> dict:
        if not given.get("path"):
            raise Refused("write_excel needs an output path")
        network = self._input(given)
        path = excel.write_schedule_excel(compute_cpm(network), str(given["path"]), calendar=network.calendar)
        return _envelope("ok", {"path": path})


def _number(text: Any, notes: list[str]) -> Any:
    """A quantity of the file as a number; None for an empty cell, and for one that holds none, which is named."""
    if text is None or not str(text).strip():
        return None
    try:
        return plain(exact(text))
    except ValueError:
        notes.append(f"not a quantity, and left empty: {text!r}")
        return None


def _in_words(exc: ValidationError) -> str:
    """What is wrong with the activities, each fault in a line a person can read."""
    said = []
    for fault in exc.errors()[:5]:
        where = [str(part) for part in fault["loc"]]
        place = f"activity {int(where[1]) + 1}" if where[:1] == ["activities"] and len(where) > 1 else ".".join(where[:1])
        said.append(f"{place}{' ' + ' '.join(where[2:]) if len(where) > 2 else ''}: {fault['msg'].removeprefix('Value error, ')}")
    return "the network cannot be read: " + "; ".join(said)
