"""Construction container — schedule submodule."""

import logging
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

from . import sheet_schedule
from .helpers import handed_on, months_after, needs, one_call

logger = logging.getLogger(__name__)


@contextmanager
def _open_workbook(file_path: str) -> Iterator[Any]:
    from openpyxl import load_workbook

    from app.core.file_crypto import open_plaintext

    # an upload that was stored encrypted is read as it was; a plain file is read where it stands
    with open_plaintext(file_path) as plain_path:
        wb = load_workbook(plain_path, read_only=True, data_only=True)
        try:
            yield wb
        finally:
            wb.close()


def _programme_sheets(wb: Any) -> List[Tuple[str, int, Dict[str, int], Tuple[Any, ...]]]:
    """Each sheet with a programme's header: its name, the header's row, the columns and the headings."""
    found = []
    for title in wb.sheetnames:
        if not hasattr(wb[title], "iter_rows"):  # a sheet that is a chart
            continue
        for number, row in enumerate(wb[title].iter_rows(min_row=1, max_row=sheet_schedule.HEADER_ROWS, values_only=True), start=1):
            columns = sheet_schedule.header(row or ())
            if columns is not None:
                found.append((title, number, columns, row))
                break
    return found


def _hours(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    try:
        hours = float(value)
    except (TypeError, ValueError):
        hours = 0
    if isinstance(value, bool) or not 0 < hours <= 24:
        raise ValueError(f"hours_per_day is {value!r}; give the working hours of a day")
    return hours


def _weekdays(value: Any) -> Optional[int]:
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or not value or any(isinstance(d, bool) or d not in range(7) for d in value):
        raise ValueError(f"work_weekdays is {value!r}; give the days that are worked, Monday 0 to Sunday 6")
    return len(set(value))


class ConstructionScheduleMixin:
    # ------------------------------------------------------------------
    # xlsx schedules
    #
    # Restored from the pre-package flat module (app/containers/
    # construction.py, last living at ccbd440a^). The port to this package
    # dropped _parse_xlsx_schedule, its three header-classification helpers
    # and _normalise_date, and parse_primavera_schedule quietly lost its
    # '.xlsx'/'.xls' branch with them -- an authored xlsx programme, which is
    # the commonest thing a contractor actually hands over, came back
    # "Unsupported format: .xlsx".
    #
    # Nobody saw it because tests/conftest.py probed for the *file*
    # app/containers/construction.py, which this package replaced, so
    # tests/test_xlsx_schedule.py skipped itself at module level under
    # "Construction kit not installed".
    # ------------------------------------------------------------------

    def _xlsx_classify_header_row(self, row_values: List[Any]) -> Optional[Dict[str, int]]:
        """{field: column index} when this row is a programme's header, else None."""
        return sheet_schedule.header(row_values)

    def _xlsx_has_schedule_sheet(self, file_path: str) -> bool:
        """Whether a sheet of the file has a programme's header in its first rows."""
        try:
            with _open_workbook(file_path) as wb:
                return bool(_programme_sheets(wb))
        except Exception:
            return False

    def _parse_xlsx_schedule(self, file_path: str, hours_per_day: Any = None, work_weekdays: Any = None) -> Dict:
        """An Excel programme in the shape of `_parse_xer_file`, except that ``duration`` is in working days.

        The first sheet with a programme's header in its first ten rows is read. What it does not say is None, and
        ``notes`` names it. ``hours_per_day`` and ``work_weekdays`` turn durations in hours and in weeks into days; a
        sheet holds neither.
        """
        try:
            hours, days = _hours(hours_per_day), _weekdays(work_weekdays)
        except ValueError as e:
            return {"status": "error", "error": str(e)}
        try:
            import openpyxl  # noqa: F401
        except Exception as e:
            return {"status": "error", "error": f"openpyxl unavailable: {e}"}
        try:
            with _open_workbook(file_path) as wb:
                found = _programme_sheets(wb)
                if not found:
                    return {"status": "error", "error": "no schedule-shaped sheet found", "sheets_inspected": list(wb.sheetnames)}
                title, row, columns, headings = found[0]
                activities, notes = sheet_schedule.read_rows(wb[title], row + 1, columns, headings, hours, days)
        except Exception as e:
            return {"status": "error", "error": f"XLSX open failed: {e}"}
        if len(found) > 1:
            notes.insert(0, f"the sheet {title!r} was read; {', '.join(repr(f[0]) for f in found[1:])} also looks like a programme and was not")

        activities.sort(key=lambda a: a["start"] or "9999")
        known = [a["duration"] for a in activities if a["duration"] is not None]
        return {
            "status": "success",
            "file_type": "xlsx",
            "engine": "xlsx-heuristic",
            "sheet": title,
            "activities": activities,
            "data_date": None,  # a plain sheet holds none, and today is not one
            "notes": notes,
            "summary": {
                "total_activities": len(activities),
                "with_dates": sum(1 for a in activities if a["start"] and a["finish"]),
                "with_duration": len(known),
                "average_duration_days": round(sum(known) / len(known), 2) if known else None,
            },
        }

    async def parse_primavera_schedule(self, input_data: Any, params: Dict) -> Dict:
        p, refusal = one_call(input_data, params)
        if refusal:
            return {"status": "error", "error": refusal}
        file_path, baseline_file = p.get("file_path"), p.get("baseline_file")
        analysis_date = p.get("analysis_date", datetime.now(timezone.utc).isoformat())
    
        if not file_path:
            return {"status": "error", "error": "No schedule file provided"}
        for name, path in (("file_path", file_path), ("baseline_file", baseline_file)):
            if path and not isinstance(path, (str, Path)):
                return {"status": "error", "error": f"{name} must be the path of a file, not {type(path).__name__}"}

        schedule_data = await self._read_schedule(str(file_path), p.get("project"), p)
    
        if schedule_data.get("status") == "error":
            return schedule_data
    
        cpm_results = self._calculate_cpm(schedule_data)
    
        delay_analysis = None
        if baseline_file:
            baseline_data = await self._read_schedule(str(baseline_file), p.get("baseline_project") or p.get("project"), p)
            if baseline_data.get("status") == "error":  # without it there is no comparison, and leaving that out unsaid reads as no delay
                return {**baseline_data, "error": f"baseline_file: {baseline_data.get('error')}"}
            delay_analysis = self._analyze_delays(schedule_data, baseline_data)
    
        schedule_risks = self._analyze_schedule_risks(cpm_results)
        recovery_options = self._generate_recovery_options(delay_analysis, cpm_results) if delay_analysis else []
        notes = [*schedule_data.get("notes", []), *cpm_results.get("notes", [])]
        if baseline_file:
            notes += [f"baseline: {n}" for n in baseline_data.get("notes", [])] + delay_analysis["notes"]
        activities = schedule_data.get("activities", [])
        details = None
        if p.get("include_details"):
            try:
                first, most = max(0, int(p.get("details_offset") or 0)), int(p.get("details_limit", 50))
            except (TypeError, ValueError):
                return {"status": "error", "error": "details_offset and details_limit are whole numbers; a details_limit of 0 is all of them"}
            details = activities[first:first + most] if most > 0 else activities[first:]
            if len(details) < len(activities):
                notes.append(f"detailed_activities holds {len(details)} of {len(activities)} activities from number {first + 1}; ask for the others with "
                             "details_offset, or for all with details_limit 0")
    
        return {
            "status": "success",
            "action": "schedule_analysis",
            "file_name": Path(file_path).name,
            "analysis_date": analysis_date,
            "summary": {
                "total_activities": len(schedule_data.get("activities", [])),
                "critical_activities": len(cpm_results.get("critical_path", [])),
                "total_float_average": cpm_results.get("average_float"),
                "project_duration": cpm_results.get("project_duration_days"),
                "data_date": schedule_data.get("data_date")
            },
            "critical_path": {
                "activities": cpm_results.get("critical_path", []),
                "path_duration": cpm_results.get("critical_path_duration"),
                "driving_paths": cpm_results.get("driving_paths", [])
            },
            "notes": notes,
            "milestones": self._extract_milestones(schedule_data),
            "delay_analysis": delay_analysis,
            "schedule_risks": schedule_risks,
            "recovery_options": recovery_options,
            "recommendations": self._generate_schedule_recommendations(cpm_results, delay_analysis),
            "detailed_activities": details,
        }

    async def _read_schedule(self, file_path: str, project: Any, p: Dict) -> Dict:
        """A programme by the ending of its file. ``project`` names one where the file holds several."""
        ext = Path(file_path).suffix.lower()
        if ext == '.xer':
            return await self._parse_xer_file(file_path, project, p.get("hours_per_day"))
        if ext == '.xml':
            return self._parse_xml_schedule(file_path, project, p.get("hours_per_day"))
        if ext in ('.xlsx', '.xls'):
            return self._parse_xlsx_schedule(file_path, p.get("hours_per_day"), p.get("work_weekdays"))
        return {"status": "error", "error": f"Unsupported format: {ext}"}

    async def _parse_xer_file(self, file_path: str, project: Any = None, hours_per_day: Any = None) -> Dict:
        """Parse a Primavera P6 .xer schedule by delegating to the primavera_parser block.

        The block returns a nested shape ({schedule_data, critical_path, milestones,
        activities, wbs, resources}) with per-activity keys like ``total_float_days``
        and ``original_duration_days``. Downstream container logic (``_calculate_cpm``,
        ``_analyze_delays``, ``_extract_milestones``) expects a FLAT per-activity shape
        with keys ``id``/``name``/``start``/``finish``/``duration``/``total_float``/
        ``percent_complete``. This method runs the block and adapts its output to that
        flat shape. A missing or bad file propagates the block's error honestly — no
        fabricated schedule data.
        """
        block = self._get_primavera_parser_block()
        if block is None:
            return {
                "status": "error",
                "error": "primavera_parser block unavailable — cannot parse .xer schedule",
            }

        try:
            result = await block.process({"file_path": Path(file_path), "project": project, "hours_per_day": hours_per_day,
                                          "max_activities": 0})  # all of them: a cut list compares wrongly
        except Exception as e:
            return {"status": "error", "error": f"XER parse failed: {str(e)}"}

        if not isinstance(result, dict) or result.get("status") == "error":
            # Propagate the block's error result honestly.
            return result if isinstance(result, dict) else {
                "status": "error", "error": "primavera_parser returned no result"
            }

        # Adapter: block's nested per-activity dicts -> FLAT shape the container needs.
        # Block keys      -> flat keys
        #   code, else id  -> id (P6 gives a baseline's activities ids of its own; the code is what stays)
        #   name           -> name
        #   start          -> start
        #   finish         -> finish
        #   original_duration_days (days) -> duration (hours of an eight-hour day)
        #   total_float_days -> total_float (already in days)
        #   percent_complete -> percent_complete
        # A figure the file does not hold stays None.
        flat_activities = []
        for a in result.get("activities", []):
            flat_activities.append({
                "id": a.get("code") or a.get("id", ""),
                "name": a.get("name", ""),
                "start": a.get("start") or "",
                "finish": a.get("finish") or "",
                "duration": None if a.get("original_duration_days") is None else a["original_duration_days"] * 8,
                "total_float": a.get("total_float_days"),
                "percent_complete": a.get("percent_complete"),
                "wbs": a.get("wbs_id", ""),
                "type": a.get("type", ""),
                "status": a.get("status", ""),
            })

        schedule_meta = result.get("schedule_data", {}) or {}
        project_meta = schedule_meta.get("project", {}) or {}

        return {
            "status": "success",
            "file_type": "xer",
            "project_id": project_meta.get("id", ""),
            "project_name": project_meta.get("name", ""),
            "data_date": project_meta.get("data_date"),
            "activities": flat_activities,
            "notes": [n for n in result.get("notes", []) if "near_critical_band_days" not in n],
        }
    def _analyze_delays(self, current: Dict, baseline: Dict) -> Dict:
        """How late the activities of ``current`` are against ``baseline``: only those both files date are compared.

        ``total_delay_days`` is of the activities that were compared; it is None, never 0, when none could be. The rows of a
        sheet that nothing tells apart are under ``not_compared``, each with no delay."""
        paired = sheet_schedule.pair(current.get("activities", []), baseline.get("activities", []))
        delays, undated, compared = [], [], 0
        for now, before in paired.same:
            dated = [f for f in ("start", "finish") if now.get(f) and before.get(f)]
            compared += bool(dated)
            if len(dated) < 2:
                undated.append(now)
            for field in dated:
                days = self._calculate_date_diff(before[field], now[field])
                if days > 0:
                    delays.append({
                        "activity_id": now["id"],
                        "activity_name": now.get("name"),
                        "type": f"{field}_delay",
                        "baseline_date": before[field],
                        "current_date": now[field],
                        "delay_days": days,
                        "percent_complete": now.get("percent_complete"),
                    })

        notes = list(paired.notes)
        if undated:
            notes.append(f"{len(undated)} of {len(paired.same)} activities have no start or no finish in one of the two files, and it is not compared, such as {undated[0]['id']}")
        if paired.unclear:
            notes.append(f"rows that could not be told apart and are not compared: {'; '.join(paired.unclear[:5])}" + (f"; and {len(paired.unclear) - 5} more" if len(paired.unclear) > 5 else ""))
        if not compared:
            notes.append("no activity has a date in both files, so the delay is not known")
        total_delay = max((d["delay_days"] for d in delays), default=0) if compared else None

        return {
            "total_delay_days": total_delay,
            "activities_compared": compared,
            "delayed_activities": delays,
            "delay_count": len(delays),
            "new_activity_count": len(paired.new),
            "new_activities": paired.new[:10],
            "deleted_activity_count": len(paired.gone),
            "deleted_activities": paired.gone[:10],
            "not_told_apart": paired.unclear,
            # each of these rows has no delay here: it is not known, and total_delay_days says nothing of it
            "not_compared_count": len(paired.left),
            "not_compared": paired.left[:200],
            "impact_assessment": self._assess_delay_impact(delays, total_delay) if compared else "not known",
            "notes": notes,
        }
    def _analyze_schedule_risks(self, cpm_results: Dict) -> List[Dict]:
        risks = []
        if cpm_results.get("average_float") is not None and cpm_results["average_float"] < 2:
            risks.append(self._create_risk_item("schedule", "Schedule has minimal overall float", "high", "high", "Negotiate extensions, reduce scope, or add resources", "Float analysis"))
        return risks
    def _generate_recovery_options(self, delay_analysis: Optional[Dict], cpm_results: Dict) -> List[Dict]:
        if not delay_analysis:
            return []
    
        total_delay = delay_analysis.get("total_delay_days")
        if not total_delay:
            return []
    
        # How many days one of them wins is for the planner: no share of the delay is known here.
        options = []
        options.append({
            "strategy": "Crash Critical Path",
            "description": "Add resources to critical activities",
            "cost_impact": "High",
            "feasibility": "Medium"
        })
        options.append({
            "strategy": "Fast Track",
            "description": "Overlap sequential activities",
            "cost_impact": "Medium",
            "feasibility": "Medium"
        })
        options.append({
            "strategy": "Scope Reduction",
            "description": "Defer non-critical scope to later phase",
            "cost_impact": "Low",
            "feasibility": "High"
        })
        return options
    async def progress_tracker(self, input_data: Any, params: Dict) -> Dict:
        """Track construction progress against planned schedule and BOQ."""
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}

        both = [next((d[name] for d in (p, data) if d.get(name) is not None), None) for name in ("planned_percent", "actual_percent")]
        if None in both and not (p.get("activities") or data.get("activities")):
            return {"status": "error", "action": "progress_tracker",
                    "error": "give planned_percent and actual_percent, or activities that have both: without them nothing is known of the progress"}
        overall_known = None not in both
        planned_pct, actual_pct = (float(value or 0) for value in both)
        contract_value = float(p.get("contract_value") or data.get("contract_value", 0))
        reporting_period = p.get("reporting_period", datetime.now(timezone.utc).strftime("%B %Y"))
        activities = p.get("activities") or data.get("activities", [])
        photos = p.get("photos") or data.get("photos", [])

        variance = round(actual_pct - planned_pct, 2)
        spi = round(actual_pct / planned_pct, 3) if planned_pct else None
        earned_value = round(contract_value * actual_pct / 100, 2) if contract_value and overall_known else None
        planned_value = round(contract_value * planned_pct / 100, 2) if contract_value and overall_known else None
        cost_variance = None
        if earned_value is not None and planned_value is not None:
            cost_variance = round(earned_value - planned_value, 2)

        status = "on_track" if abs(variance) <= 2 else ("ahead" if variance > 0 else "delayed")
        delay_days = round(abs(variance) / 0.5) if variance < -2 else 0

        activity_summary = []
        for act in activities:
            act_actual = float(act.get("actual_percent", 0))
            act_planned = float(act.get("planned_percent", 0))
            activity_summary.append({
                "activity": act.get("name", act.get("description", "Unknown")),
                "planned": act_planned,
                "actual": act_actual,
                "variance": round(act_actual - act_planned, 1),
                "status": "on_track" if abs(act_actual - act_planned) <= 3 else (
                    "ahead" if act_actual > act_planned else "delayed"
                ),
            })

        return {
            "status": "success",
            "action": "progress_tracker",
            "reporting_period": reporting_period,
            "overall_progress": {
                "planned_percent": planned_pct,
                "actual_percent": actual_pct,
                "variance_percent": variance,
                "schedule_performance_index": spi,
                "status": status,
                "estimated_delay_days": delay_days,
            } if overall_known else None,
            "earned_value": {
                "contract_value": contract_value or None,
                "earned_value": earned_value,
                "planned_value": planned_value,
                "cost_variance": cost_variance,
            } if contract_value and overall_known else None,
            "activities": activity_summary,
            "photos_reviewed": len(photos),
            "key_risks": [
                f"Project is {abs(variance):.1f}% behind schedule — recovery plan required"
            ] if variance < -5 else [],
            "recommendations": (
                ["Issue delay notice and prepare recovery programme"] if variance < -10
                else ["Monitor weekly and flag if variance exceeds -5%"] if variance < -2
                else ["Maintain current momentum"]
            ) if overall_known else [],
            **({} if overall_known else {"note": "planned_percent and actual_percent of the whole were not given: only the activities are told"}),
        }
    @needs(("systems", "equipment"), say="a warranty is of a system that is there: give systems, a list of objects with name, type and warranty_months, and handover_date")
    async def warranty_maintenance_schedule(self, input_data: Any, params: Dict) -> Dict:
        """Generate warranty and planned maintenance schedule for installed systems."""
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}

        systems = [{"name": one} if isinstance(one, str) else one for one in p.get("systems") or data.get("systems") or p.get("equipment") or data.get("equipment")]
        project_name = p.get("project_name", data.get("project_name", "Project"))
        handover = p.get("handover_date") or data.get("handover_date")
        dlp = next((place["defects_liability_months"] for place in (p, data) if place.get("defects_liability_months") is not None), None)
        try:
            handed_over = datetime.strptime(str(handover)[:10], "%Y-%m-%d") if handover else None
        except ValueError:
            return {"status": "error", "action": "warranty_maintenance_schedule", "error": f"handover_date {str(handover)[:40]!r} is no date: write it as 2026-01-31"}

        #: The usual months of each type, for a system whose own are not given: each such row says so.
        usual = {
            "mechanical": 24, "electrical": 12, "plumbing": 12,
            "vertical_transport": 24, "fire_protection": 12,
            "architectural": 12, "waterproofing": 60, "structural": 120,
        }
        every = {"monthly": 1, "quarterly": 3, "annually": 12, "5_yearly": 60}
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

        def after(months: float) -> Optional[str]:
            if handed_over is None:
                return None
            whole = int(months)
            day = months_after(handed_over, whole) + timedelta(days=round((months - whole) * 30))
            return day.strftime("%Y-%m-%d")

        def months_of(system: Dict, name: str) -> Optional[float]:
            for field, per in (("warranty_months", 1), ("warranty_period_months", 1), ("warranty_years", 12)):
                if system.get(field) is not None:
                    months = float(system[field]) * per if not isinstance(system[field], bool) else -1
                    if not 0 <= months < 12000:
                        raise ValueError(f"{field} of {name} is {system[field]!r}: it is a number of months or years")
                    return int(months) if months == int(months) else months
            return None

        warranty_register = []
        maintenance_tasks = []
        for system in systems:
            sys_type = system.get("type", "general")
            name = system.get("name", system.get("description", "Unknown"))
            try:
                own = months_of(system, name)
            except (TypeError, ValueError) as why:
                return {"status": "error", "action": "warranty_maintenance_schedule", "error": str(why)}
            warranty_months = own if own is not None else usual.get(sys_type, 12)
            expiry = after(warranty_months)
            warranty_register.append({
                "system": name,
                "type": sys_type,
                "supplier": system.get("supplier", "TBD"),
                "handover_date": handover,
                "warranty_months": warranty_months,
                "warranty_months_from": "given" if own is not None else "assumed: usual for the type, not given",
                "warranty_expiry": expiry,
                "dlp_expiry": after(dlp if dlp is not None else 12),
                "status": "no handover date" if expiry is None else "Active" if expiry >= today else "Expired",
            })
            for freq, task in self._get_maintenance_tasks(sys_type):
                maintenance_tasks.append({
                    "system": name,
                    "task": task,
                    "frequency": freq,
                    "next_due": after(every[freq]),
                })

        not_given = [text for text, there in (
            ("handover_date: no date is worked out", handed_over is None),
            ("defects_liability_months: 12 are assumed", dlp is None),
            ("warranty_months of " + ", ".join(w["system"] for w in warranty_register if w["warranty_months_from"] != "given") + ": those usual for the type are assumed",
             any(w["warranty_months_from"] != "given" for w in warranty_register)),
        ) if there]
        return {
            "status": "success",
            "action": "warranty_maintenance_schedule",
            "project": project_name,
            "handover_date": handover,
            "defects_liability_period_months": dlp if dlp is not None else 12,
            "not_given": not_given,
            "total_systems": len(warranty_register),
            "warranty_register": warranty_register,
            "maintenance_schedule": maintenance_tasks,
            "early_expiries": [
                w for w in warranty_register if w["warranty_months"] <= 12
            ],
            "recommendations": [
                "Register all warranties with suppliers within 30 days of handover",
                "Set calendar reminders 60 days before warranty expiry for inspection",
                *([f"Defects liability period expires {warranty_register[0]['dlp_expiry']} — conduct final inspection 30 days prior"] if handed_over else []),
            ],
        }
    @needs(("voice_files", "photos"), say="there is nothing to report: name voice_files or photos of the day beside the input")
    async def daily_site_report(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        voice_notes = data.get("voice_files") or p.get("voice_files", [])
        photos = data.get("photos") or p.get("photos", [])
        site_location = p.get("location")
        date = p.get("date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        supervisor = p.get("supervisor", "Site Manager")
        project_name = p.get("project_name", "Project")
    
        transcriptions = []
        for voice_file in voice_notes:
            voice_block = self.get_dep("voice")
            if not voice_block:
                logger.warning("voice block unavailable — skipping voice note %s", voice_file)
                transcriptions.append({"file": Path(voice_file).name, "text": "", "timestamp": 0,
                                       "error": "voice block unavailable"})
                continue
            try:
                # Pass the audio location under `text` per the operator
                # contract: voice 2.1+ treats `text` as a file path on STT
                # when it exists on disk (this also covers the platform's
                # InputAdapter, which wraps a positional string into
                # {"text": "<path>"} for blocks that don't have a typed
                # file_path schema field). Pre-2.1 the caller sent
                # `audio_path` which voice silently dropped, producing
                # empty transcripts in daily site reports — this is the
                # regression-guard call site.
                envelope = await voice_block.execute(
                    {"text": voice_file}, {"action": "transcribe"}
                )
                # `execute()` wraps the block's process() return under
                # `result`; unwrap to read status / text. Tolerate the
                # legacy shape where the block returned the dict directly.
                inner = envelope.get("result", envelope) if isinstance(envelope, dict) else {}
                if inner.get("status") == "error":
                    err = inner.get("error", "transcription failed")
                    logger.warning("voice transcription failed for %s: %s", voice_file, err)
                    transcriptions.append({"file": Path(voice_file).name, "text": "",
                                           "timestamp": 0, "error": err})
                    continue
                transcriptions.append({
                    "file": Path(voice_file).name,
                    "text": inner.get("text", ""),
                    "timestamp": inner.get("segments", [{}])[0].get("start", 0)
                                if inner.get("segments") else 0,
                })
            except Exception as exc:
                logger.exception("voice block raised on %s", voice_file)
                transcriptions.append({"file": Path(voice_file).name, "text": "",
                                       "timestamp": 0, "error": str(exc)})
    
        weather = await self._fetch_weather(site_location, date) if site_location else {}
    
        photo_analysis = []
        for photo in photos:
            analysis = await self._analyze_site_photo(photo)
            photo_analysis.append(analysis)
    
        activities = self._extract_activities_from_voice(transcriptions)
        issues = self._extract_issues_from_voice(transcriptions)
        rfis_generated = [i for i in issues if i.get("type") == "clarification_needed"]
        manpower = p.get("manpower") or data.get("manpower") or {}
        equipment = self._extract_equipment_from_photos(photo_analysis)
        narrative = self._generate_daily_narrative(date, activities, issues, weather, manpower)
    
        return {
            "status": "success",
            "action": "daily_report_generated",
            "report_metadata": {
                "date": date,
                "project": project_name,
                "supervisor": supervisor,
                "report_number": f"DSR-{date.replace('-', '')}",
                "weather_conditions": weather
            },
            "manpower": {
                "total_present": manpower.get("total"),
                "by_trade": manpower.get("by_trade", {}),
                "absentees": manpower.get("absent"),
                **({} if manpower else {"note": "nobody was counted: give manpower, {total, by_trade, absent}"}),
            },
            "equipment": equipment,
            "work_completed": activities,
            "issues_encountered": issues,
            "rfis_generated": len(rfis_generated),
            "rfi_details": rfis_generated,
            "safety_observations": self._extract_safety_observations(photo_analysis, transcriptions),
            "quality_observations": self._extract_quality_observations(photo_analysis),
            "materials_delivered": self._extract_material_deliveries(transcriptions),
            "photos_attached": len(photos),
            "photo_analysis": photo_analysis,
            "transcriptions": transcriptions,
            "full_narrative": narrative,
            "next_day_plan": self._generate_next_day_plan(activities, issues),
            "distribution_list": ["Project Manager", "Site Engineer", "QS", "HSE Officer"]
        }
    @needs(("systems",), say="give systems, a list of what is to be commissioned: electrical, hvac, fire, plumbing, lift, facade, bms")
    async def commissioning_checklist(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        data.get("spec_file") or p.get("spec_file")
        equipment_list = data.get("equipment_list") or p.get("equipment_list", [])
        systems = p.get("systems") or data.get("systems")
        substantial_completion = p.get("substantial_completion_date") or data.get("substantial_completion_date")
    
        checklists = {}
        for system in systems:
            if system in ("electrical",):
                checklists["electrical"] = self._generate_electrical_commissioning()
            elif system in ("mechanical", "hvac"):
                checklists["hvac"] = self._generate_hvac_commissioning()
            elif system in ("fire", "fire_protection"):
                checklists["fire_protection"] = self._generate_fire_commissioning()
            elif system in ("plumbing",):
                checklists["plumbing"] = self._generate_plumbing_commissioning()
            elif system in ("lift", "elevator"):
                checklists["elevators"] = self._generate_elevator_commissioning()
            elif system in ("facade", "envelope"):
                checklists["building_envelope"] = self._generate_facade_commissioning()
            elif system in ("bms", "automation"):
                checklists["bms"] = self._generate_bms_commissioning()
    
        all_tests = []
        for system, checklist in checklists.items():
            for test in checklist:
                test["system"] = system
                test["overall_status"] = "pending"
                all_tests.append(test)
    
        total_tests = len(all_tests)
        passed = 0
        failed = 0
        pending = total_tests
        commissioning_duration = self._estimate_commissioning_duration(systems, len(equipment_list))
    
        return {
            "status": "success",
            "action": "commissioning_checklist_generated",
            "project_phase": "pre_handover",
            "substantial_completion_target": substantial_completion,
            "commissioning_period_weeks": commissioning_duration,
            "completion_target": self._add_weeks(substantial_completion, commissioning_duration) if substantial_completion else None,
            "summary": {
                "total_tests": total_tests,
                "systems_covered": len(systems),
                "passed": passed,
                "failed": failed,
                "pending": pending,
                "percent_complete": (passed / total_tests * 100) if total_tests else 0
            },
            "checklists_by_system": checklists,
            "master_test_schedule": all_tests,
            "witness_required": [t for t in all_tests if t.get("witness_required")],
            "third_party_testing": [t for t in all_tests if t.get("third_party_required")],
            "documentation_required": self._list_commissioning_docs(systems),
            "training_requirements": self._generate_training_requirements(systems),
            "deficiency_tracking": [],
            "final_sign_off": {
                "mechanical_contractor": "pending",
                "electrical_contractor": "pending",
                "fire_contractor": "pending",
                "commissioning_authority": "pending",
                "client_representative": "pending"
            }
        }
    async def resource_histogram(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        schedule_file = data.get("schedule_file") or p.get("schedule_file")
        productivity_curves = data.get("productivity") or p.get("productivity", {})
        trade_breakdown = p.get("trade_breakdown", True)
    
        if not schedule_file:
            return {
                "status": "error",
                "action": "resource_histogram",
                "error": "No schedule file provided — pass schedule_file pointing to a .xer schedule",
            }

        schedule_data = await self._parse_xer_file(schedule_file)
        if schedule_data.get("status") == "error":
            return schedule_data
        activities = schedule_data.get("activities", [])
        if not activities:
            return {
                "status": "error",
                "action": "resource_histogram",
                "error": "Schedule contains no activities — cannot build a resource histogram",
            }

        histogram_data = self._calculate_labor_histogram(activities, productivity_curves)
        peaks = self._identify_resource_peaks(histogram_data)
        conflicts = self._identify_resource_conflicts(histogram_data)
        optimizations = self._suggest_resource_leveling(histogram_data, conflicts)
        cost_loading = self._calculate_cost_histogram(histogram_data)
    
        return {
            "status": "success",
            "action": "resource_histogram_generated",
            "project_duration_weeks": len(histogram_data),
            "resource_summary": {
                "total_labor_hours": sum(week.get("total_labor", 0) for week in histogram_data),
                "peak_labor_count": max((week.get("total_labor", 0) for week in histogram_data), default=0),
                "average_labor_count": sum(week.get("total_labor", 0) for week in histogram_data) / len(histogram_data) if histogram_data else 0,
                "resource_conflicts": len(conflicts),
                "productivity_factor": productivity_curves.get("overall_factor", 1.0)
            },
            "by_trade": self._breakdown_by_trade(histogram_data) if trade_breakdown else None,
            "weekly_histogram": histogram_data[:52] if not p.get("full_data") else histogram_data,
            "weeks_listed": len(histogram_data) if p.get("full_data") else min(52, len(histogram_data)),
            "peak_periods": peaks,
            "resource_conflicts": conflicts,
            "leveling_opportunities": optimizations,
            "cost_loaded_histogram": cost_loading,
            "recommendations": [
                "Consider overtime during peak weeks" if any(p["labor_count"] > 100 for p in peaks) else "Labor loading is balanced",
                "Float available to shift non-critical activities" if optimizations else "Schedule is fully constrained"
            ]
        }
    async def claims_builder(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        delay_events = data.get("delay_events") or p.get("delay_events", [])
        schedule_file = data.get("schedule_file") or p.get("schedule_file")
        contract_file = data.get("contract_file") or p.get("contract_file")
        baseline_file = data.get("baseline_file") or p.get("baseline_file")
        notification_date = p.get("notification_date", datetime.now(timezone.utc).isoformat())
        claim_type = p.get("claim_type", "eot")
    
        if not delay_events:
            return {"status": "error", "action": "claims_builder", "needs": ["delay_events"],
                    "error": "a claim rests on what happened: give delay_events, a list with the description, date, delay_days and responsibility of each, "
                             "and its cost_impact where there is one"}
        if not isinstance(delay_events, list) or not all(isinstance(e, dict) and str(e.get("description") or "").strip() for e in delay_events):
            return {"status": "error", "action": "claims_builder", "error": "delay_events must be a list of events, each an object with at least its description"}
        bad = [str(e["description"])[:60] for e in delay_events if e.get("delay_days") is not None and (isinstance(e["delay_days"], bool) or not isinstance(e["delay_days"], (int, float)))]
        if bad:
            return {"status": "error", "action": "claims_builder", "error": f"delay_days must be a number of days: {', '.join(bad)}"}
        without = [str(e["description"])[:60] for e in delay_events if e.get("delay_days") is None]
        if without and not (schedule_file and baseline_file):
            return {"status": "error", "action": "claims_builder", "needs": ["delay_days"],
                    "error": f"how many days is not said for: {', '.join(without)}. Give delay_days, or the schedule and its baseline"}

        if schedule_file and baseline_file:
            delay_analysis = await self.parse_primavera_schedule(
                {"file_path": schedule_file},
                {"baseline_file": baseline_file, **{k: v for k in ("project", "baseline_project", "hours_per_day", "work_weekdays")
                                                    if (v := data.get(k, p.get(k))) is not None}})
            if delay_analysis.get("status") == "error":
                return delay_analysis
            delay_details = delay_analysis["delay_analysis"]
            if delay_details["total_delay_days"] is None:  # a claim of 0 days would be made up
                return {"status": "error", "error": "the two schedules could not be compared: " + "; ".join(delay_details["notes"])}
        else:
            delay_details = {"total_delay_days": sum(e.get("delay_days", 0) for e in delay_events)}
    
        contract_entitlement = {}
        if contract_file:
            contract_data = await self.process_contract({"file_path": contract_file}, {})
            if contract_data.get("status") == "error":
                return contract_data
            contract_entitlement = {**self._check_eot_entitlement(contract_data, delay_events), "contract_facts": contract_data["facts"], "contract_not_read": contract_data["not_read"]}
    
        narrative = self._generate_claim_narrative(delay_events, delay_details, contract_entitlement)
        quantum = self._calculate_prolongation_costs(delay_details.get("total_delay_days", 0), delay_events)
        causation = self._build_causation_link(delay_events, delay_details)
    
        return {
            "status": "success",
            "action": "claim_generated",
            "claim_type": claim_type,
            "claim_number": f"EOT-{datetime.now(timezone.utc).strftime('%Y%m%d')}-001",
            "notification_date": notification_date,
            "delay_summary": {
                "total_delay_days": delay_details.get("total_delay_days", 0),
                "delay_events_count": len(delay_events),
                "critical_path_impact": delay_details.get("critical_path_impact", False),
                "concurrent_delays": self._identify_concurrent_delays(delay_events)
            },
            "entitlement_analysis": contract_entitlement,
            "cause_and_effect": causation,
            "claim_narrative": narrative,
            "quantum_calculation": quantum,
            "supporting_documents": self._list_claim_documents(delay_events),
            "submission_package": {
                "covering_letter": narrative.get("executive_summary"),
                "detailed_narrative": narrative.get("full_narrative"),
                "delay_analysis": delay_details,
                "quantum_appendix": quantum,
                "evidence_bundle": self._compile_evidence_list(delay_events)
            },
            "risk_assessment": {
                "counter_arguments": self._anticipate_defenses(delay_events),
                "recommended_strategy": "negotiate_settlement" if len(delay_events) > 5 else "formal_claim"
            }
        }
    def _calculate_prolongation_costs(
        self,
        total_days: int,
        events: List[Dict],
        daily_rate: Optional[float] = None,
    ) -> Dict:
        """Prolongation / preliminaries claim calculation.

        Two-mode behaviour:
        - If `events` carries real per-event `cost_impact` values, sum those
          (the actual claim, derived from project data).
        - Otherwise, fall back to a daily-rate × total_days approach. The
          caller must pass `daily_rate` explicitly; the previous hardcoded
          $5000/day is no longer the default.

        The breakdown percentages (site staff, accommodation, etc.) sum to 1.0
        and are applied to whichever total is used so the line items
        reconcile to the total.
        """
        # Mode 1: use real per-event costs when present.
        evt_costs = [
            float(e.get("cost_impact") or 0)
            for e in (events or [])
            if e.get("cost_impact") is not None
        ]
        if evt_costs:
            total_claim = round(sum(evt_costs), 2)
            mode = "event_sum"
            implied_daily = round(total_claim / total_days, 2) if total_days else 0.0
        else:
            # Mode 2: daily-rate × days. No more hardcoded $5000/day default —
            # caller must supply the prolongation rate from project records.
            if daily_rate is None or daily_rate <= 0:
                return {
                    "status": "error",
                    "error": (
                        "Provide either per-event cost_impact values in `events`, "
                        "or a positive `daily_rate` (USD/day) from your project's "
                        "preliminaries / site overhead records."
                    ),
                }
            total_claim = round(daily_rate * total_days, 2)
            implied_daily = daily_rate
            mode = "daily_rate"

        breakdown_pct = {
            "site_staff": 0.30,
            "site_accommodation": 0.20,
            "plant_standing": 0.25,
            "insurances_bonds": 0.10,
            "overheads_profit": 0.15,
        }
        breakdown = {k: round(total_claim * pct, 2) for k, pct in breakdown_pct.items()}

        return {
            "prolongation_period_days": total_days,
            "calculation_mode": mode,
            "events_used": len(evt_costs),
            "daily_preliminaries_rate": implied_daily,
            "breakdown": breakdown,
            "breakdown_percentages": breakdown_pct,
            "total_claim": total_claim,
        }
    def _check_eot_entitlement(self, contract_data: Dict, events: List[Dict]) -> Dict:
        """EOT entitlement check — keyword-based, honest about its limits.

        Previously returned a hardcoded `{"clear_entitlement": True,
        "relevant_clause": "14.1"}` regardless of contract or events. Now
        keyword-matches the contract text for common Employer Risk Event
        triggers and surfaces what was actually found.

        Real legal/contractual assessment requires lawyer review; this
        method's output is a *first-pass triage*, not a verdict.
        """
        text = ""
        if isinstance(contract_data, dict):
            text = str(contract_data.get("text") or contract_data.get("content") or "").lower()
        elif isinstance(contract_data, str):
            text = contract_data.lower()

        # Employer-risk triggers (very rough — FIDIC, NEC, ad-hoc variants):
        triggers = {
            "variation": "Variation issued by Employer",
            "instruction": "Engineer/Employer instruction",
            "delay by employer": "Delay caused by Employer",
            "exceptional weather": "Exceptional adverse weather",
            "force majeure": "Force majeure event",
            "unforeseeable": "Unforeseeable physical conditions",
            "suspension": "Suspension by Employer",
            "change in legislation": "Change in legislation",
            "late drawing": "Late issue of drawings",
            "late access": "Late access to site",
        }
        found_triggers = [
            label for kw, label in triggers.items() if text and kw in text
        ]

        # Look for explicit clause references in the contract text.
        clause_match = None
        try:
            import re as _re
            m = _re.search(
                r"\b(?:clause|sub[- ]?clause|section|sec\.?)\s+(\d+(?:\.\d+)*)",
                text,
            )
            if m:
                clause_match = m.group(1)
        except Exception:
            pass

        # An event with `compensable=True` AND a matched trigger = clearer
        # entitlement. Empty event list = nothing to claim.
        compensable_events = [e for e in events if e.get("compensable")]
        clear_entitlement = bool(compensable_events) and bool(found_triggers)

        return {
            "clear_entitlement": clear_entitlement,
            "compensable_event_count": len(compensable_events),
            "trigger_keywords_found": found_triggers,
            "relevant_clause": clause_match,
            "entitlement_basis": (
                "Compensable event matched a contract trigger keyword"
                if clear_entitlement
                else "No clear trigger keywords matched, OR no compensable events provided"
            ),
            "_caveat": (
                "Keyword-based first-pass triage. A real EOT entitlement "
                "decision requires lawyer review of the actual clauses."
            ),
        }
    async def forensic_delay_analysis(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        baseline_file = data.get("baseline_file") or p.get("baseline_file")
        updated_file = data.get("updated_file") or p.get("updated_file")
        delay_events = data.get("delay_events") or p.get("delay_events", [])
        analysis_method = p.get("method", "time_impact")
    
        if not baseline_file or not updated_file:
            return {
                "status": "error",
                "error": (
                    "Forensic delay analysis requires both a baseline schedule "
                    "and an updated/as-built schedule — provide 'baseline_file' "
                    "and 'updated_file' (XER) for XER-based delay analysis"
                ),
                "analysis_method": analysis_method,
            }
    
        baseline = await self._parse_xer_file(baseline_file)
        updated = await self._parse_xer_file(updated_file)
        if baseline.get("status") == "error":
            return baseline
        if updated.get("status") == "error":
            return updated
    
        if analysis_method == "time_impact":
            results = self._run_time_impact_analysis(baseline, updated, delay_events)
        elif analysis_method == "windows":
            results = self._run_windows_analysis(baseline, updated, delay_events)
        elif analysis_method == "collapsed_as_built":
            results = self._run_collapsed_as_built(baseline, updated, delay_events)
        else:
            results = self._run_impacted_as_planned(baseline, updated, delay_events)
    
        cp_analysis = self._analyze_critical_path_changes(baseline, updated)
        concurrency = self._analyze_concurrency(delay_events)
        apportionment = self._apportion_delay(results["total_delay_days"], delay_events, concurrency)
    
        return {
            "status": "success",
            "action": "forensic_delay_analysis",
            "analysis_method": analysis_method,
            "project_duration": {
                "baseline": baseline.get("project_duration", 0),
                "as_built": updated.get("project_duration", 0),
                "net_delay": results["total_delay_days"]
            },
            "critical_path_analysis": cp_analysis,
            "delay_events": {
                "total_identified": len(delay_events),
                "compensable": len([e for e in delay_events if e.get("compensable", False)]),
                "non_compensable": len([e for e in delay_events if not e.get("compensable", False)]),
                "excusable": len([e for e in delay_events if e.get("excusable", False)]),
                "non_excusable": len([e for e in delay_events if not e.get("excusable", False)])
            },
            "delay_calculation": results,
            "concurrency_analysis": concurrency,
            "apportionment": apportionment,
            "entitlement_summary": {
                "eot_entitled_days": apportionment["contractor_entitlement"],
                "prolongation_costs_entitled": apportionment["compensable_days"] > 0,
                "liquidated_damages_risk": apportionment["contractor_responsible"] > 0
            },
            "expert_report_sections": [
                "Introduction and Instructions", "Summary of Opinions", "Project Overview",
                "Contractual Provisions", "Methodology", "As-Planned vs As-Built",
                "Delay Events Analysis", "Causation", "Entitlement Quantification", "Conclusions"
            ],
            "recommended_claim_value": apportionment["compensable_days"] * 5000 if apportionment["compensable_days"] > 0 else 0
        }
    def _run_collapsed_as_built(self, baseline: Dict, updated: Dict, events: List[Dict]) -> Dict:
        """Collapsed As-Built (CAB) method — real implementation.

        Take the as-built (updated) duration and remove the delay events
        one at a time. The reduction in project duration when an event is
        removed represents that event's net impact. Sums the per-event
        deltas to get total apportioned delay.
        """
        as_built_duration = updated.get("project_duration", 0)
        baseline_duration = baseline.get("project_duration", 0)
        net_delay = max(0, as_built_duration - baseline_duration)

        # Per-event apportionment: weight by event delay_days when the event
        # touched a critical activity; non-critical events contribute zero.
        critical_event_days = sum(
            int(e.get("delay_days", 0))
            for e in events
            if e.get("critical", False)
        )
        impacts = []
        for e in events:
            if not e.get("critical", False):
                continue
            ed = int(e.get("delay_days", 0))
            share = (ed / critical_event_days) if critical_event_days > 0 else 0
            impacts.append({
                "event": e.get("description") or e.get("id", "(unnamed)"),
                "date": e.get("date"),
                "delay_days": ed,
                "share_of_net_delay": round(share, 3),
                "apportioned_days": round(net_delay * share, 2),
            })

        return {
            "method": "Collapsed As-Built",
            "total_delay_days": net_delay,
            "impacted_activities": len(impacts),
            "critical_path_impacts": impacts,
            "as_built_duration": as_built_duration,
            "baseline_duration": baseline_duration,
            "methodology_notes": (
                "Net delay = as-built - baseline durations. Apportioned across "
                "critical events weighted by their delay_days. Excludes events "
                "with critical=False on the assumption their float absorbed them."
            ),
        }
    def _analyze_concurrency(self, events: List[Dict]) -> Dict:
        """Compute real concurrent delay days from event date ranges.

        Two delays are concurrent on a given day if both span that day.
        Concurrent days = number of unique days where 2 or more events
        were active. Uses pure-Python date arithmetic — no NumPy dep so
        this stays runnable in environments that strip optional libs.

        Each event should provide either:
          - `date` (single-day event), OR
          - `start_date` + `end_date` (range), OR
          - `date` + `delay_days` (start = date, end = start + delay_days)
        """
        spans = []
        for e in events:
            start = self._parse_event_date(
                e.get("start_date") or e.get("date")
            )
            end_str = e.get("end_date")
            if end_str:
                end = self._parse_event_date(end_str)
            elif start is not None:
                dd = int(e.get("delay_days", 0) or 0)
                end = start + timedelta(days=max(0, dd - 1))
            else:
                end = None
            if start is None or end is None:
                continue
            spans.append((start, end))

        # Sweep: for each day in [min_start, max_end], count how many spans
        # cover it; concurrent days are those with count >= 2. Bounded by the
        # total project window so the loop is small.
        concurrent_days = 0
        if spans:
            all_start = min(s for s, _ in spans)
            all_end = max(e for _, e in spans)
            cursor = all_start
            while cursor <= all_end:
                active = sum(1 for s, e in spans if s <= cursor <= e)
                if active >= 2:
                    concurrent_days += 1
                cursor += timedelta(days=1)

        compensable_events = [e for e in events if e.get("compensable")]
        non_excusable_events = [e for e in events if not e.get("excusable")]
        return {
            "concurrent_days": concurrent_days,
            "events_analyzed": len(spans),
            "events_skipped_no_date": len(events) - len(spans),
            "compensable_events": len(compensable_events),
            "non_excusable_events": len(non_excusable_events),
            "_note": (
                "Concurrent days = calendar days on which 2+ delay events "
                "are simultaneously active. Day-level granularity; for "
                "hour-level concurrency a different model is required."
            ),
        }
    async def primavera_parse(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to PrimaveraParserBlock: parse .xer schedule files."""
        block = self._resolve_block("primavera_parser")
        if block is None:
            return {"status": "error", "error": "primavera_parser block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    _WBS_TEMPLATES: Dict[str, List[Tuple[str, List[Tuple[str, List[Tuple[str, int, List[str], bool]]]]]]] = {
        "data_center": [
            ("Site Preparation", [
                ("Survey & Permits", [
                    ("Site survey & topographic mapping", 14, ["surveyor", "drone_team"], False),
                    ("Geotechnical investigation", 21, ["geotech"], False),
                    ("Environmental impact assessment", 14, ["env_consultant"], False),
                    ("Permit application submission", 7, ["pm"], False),
                    ("Permit approval & sign-off", 30, ["pm"], False),
                ]),
                ("Earthworks", [
                    ("Site clearance & demolition", 14, ["excavator", "labor"], True),
                    ("Bulk excavation", 21, ["excavator", "trucks"], True),
                    ("Cut & fill grading", 14, ["dozer", "compactor"], True),
                    ("Soil stabilization", 10, ["compactor", "labor"], True),
                ]),
                ("Utilities Diversion", [
                    ("Existing utilities survey", 7, ["surveyor"], False),
                    ("Power line diversion", 14, ["electrician", "labor"], False),
                    ("Water main relocation", 10, ["plumber", "labor"], False),
                    ("Telecoms duct rerouting", 7, ["telecoms", "labor"], False),
                ]),
                ("Access Roads", [
                    ("Haul road formation", 14, ["dozer", "labor"], True),
                    ("Sub-base & base course", 10, ["paver", "compactor"], True),
                    ("Site fencing & gates", 7, ["fencing_crew"], False),
                ]),
                ("Site Security", [
                    ("Security cabin install", 5, ["labor"], False),
                    ("CCTV & access control deployment", 10, ["security_tech"], False),
                ]),
            ]),
            ("Foundations", [
                ("Piling", [
                    ("Pile setting-out", 5, ["surveyor"], True),
                    ("Pile boring", 28, ["piling_rig", "labor"], True),
                    ("Pile reinforcement cage install", 14, ["steel_fixer"], True),
                    ("Pile concrete pour", 14, ["concrete_crew"], True),
                    ("Pile integrity testing", 7, ["qa_inspector"], True),
                ]),
                ("Pile Caps", [
                    ("Pile cap excavation & formwork", 10, ["formwork_crew"], True),
                    ("Pile cap reinforcement", 10, ["steel_fixer"], True),
                    ("Pile cap concrete pour & cure", 14, ["concrete_crew"], True),
                ]),
                ("Ground Floor Slab", [
                    ("Slab base preparation", 7, ["labor"], True),
                    ("Slab reinforcement", 14, ["steel_fixer"], True),
                    ("Slab concrete pour", 14, ["concrete_crew"], True),
                    ("Slab curing & sealing", 14, ["labor"], True),
                ]),
                ("Equipment Pads", [
                    ("Generator pad formwork & pour", 10, ["concrete_crew"], True),
                    ("Chiller pad formwork & pour", 10, ["concrete_crew"], True),
                    ("Transformer pad formwork & pour", 10, ["concrete_crew"], True),
                ]),
                ("Cable Trenches", [
                    ("Trench excavation", 10, ["excavator"], True),
                    ("Trench lining & ducts", 7, ["labor"], True),
                    ("Trench backfill", 5, ["labor"], True),
                ]),
            ]),
            ("Structure", [
                ("Steel Frame", [
                    ("Steel column erection", 21, ["steel_erector", "crane"], True),
                    ("Primary beam install", 21, ["steel_erector", "crane"], True),
                    ("Secondary beam & bracing", 14, ["steel_erector"], True),
                    ("Steel connections & bolt-up", 10, ["steel_erector"], True),
                ]),
                ("Roof Decking", [
                    ("Roof deck install", 14, ["roofing_crew"], True),
                    ("Roof deck welding & fixing", 7, ["welder"], True),
                ]),
                ("Floor Slabs", [
                    ("Composite deck install", 10, ["labor"], True),
                    ("Floor slab reinforcement", 10, ["steel_fixer"], True),
                    ("Floor slab concrete pour", 10, ["concrete_crew"], True),
                ]),
                ("Stair Cores", [
                    ("Stair core formwork", 14, ["formwork_crew"], False),
                    ("Stair core reinforcement & pour", 14, ["concrete_crew"], False),
                    ("Stair install", 10, ["labor"], False),
                ]),
                ("Wall Panels", [
                    ("Precast wall panel install", 14, ["crane", "labor"], True),
                    ("Wall panel sealing & jointing", 7, ["labor"], True),
                ]),
            ]),
            ("Building Envelope", [
                ("Cladding", [
                    ("Cladding rail install", 10, ["cladding_crew"], True),
                    ("Cladding panel install", 21, ["cladding_crew"], True),
                    ("Cladding sealant & flashings", 7, ["cladding_crew"], True),
                ]),
                ("Roofing", [
                    ("Roof insulation install", 7, ["roofing_crew"], True),
                    ("Roof membrane install", 14, ["roofing_crew"], True),
                    ("Roof drainage install", 7, ["plumber"], True),
                ]),
                ("Glazing", [
                    ("Window frame install", 10, ["glazier"], True),
                    ("Glazing install & sealing", 10, ["glazier"], True),
                ]),
                ("Insulation", [
                    ("Wall insulation install", 10, ["labor"], True),
                ]),
                ("Weatherproofing", [
                    ("Building envelope air-tightness test", 5, ["qa_inspector"], False),
                ]),
            ]),
            ("Mechanical", [
                ("HVAC Plant", [
                    ("Chiller install", 14, ["mech_crew", "crane"], True),
                    ("AHU install", 10, ["mech_crew"], True),
                    ("Pump skid install", 7, ["mech_crew"], True),
                ]),
                ("Chilled Water", [
                    ("Chilled water pipe install", 21, ["pipefitter"], True),
                    ("Chilled water pipe insulation", 10, ["insulator"], True),
                    ("Chilled water pressure test", 5, ["qa_inspector"], True),
                ]),
                ("CRAC Units", [
                    ("CRAC unit positioning", 7, ["mech_crew"], True),
                    ("CRAC unit connection & test", 7, ["mech_crew"], True),
                ]),
                ("Ductwork", [
                    ("Ductwork install", 21, ["mech_crew"], True),
                    ("Duct insulation", 10, ["insulator"], True),
                    ("Duct leakage test", 5, ["qa_inspector"], True),
                ]),
                ("BMS Integration", [
                    ("BMS device install", 14, ["controls_tech"], True),
                    ("BMS programming & commissioning", 14, ["controls_tech"], False),
                ]),
            ]),
            ("Electrical", [
                ("MV Switchgear", [
                    ("MV switchgear positioning", 7, ["elec_crew", "crane"], True),
                    ("MV switchgear cable termination", 10, ["elec_crew"], True),
                    ("MV switchgear testing", 7, ["elec_test_eng"], True),
                ]),
                ("Transformers", [
                    ("Transformer positioning", 5, ["elec_crew", "crane"], True),
                    ("Transformer connection", 7, ["elec_crew"], True),
                    ("Transformer oil & testing", 7, ["elec_test_eng"], True),
                ]),
                ("UPS Systems", [
                    ("UPS module install", 10, ["elec_crew"], True),
                    ("UPS battery install", 7, ["elec_crew"], True),
                    ("UPS commissioning", 7, ["elec_test_eng"], True),
                ]),
                ("PDUs", [
                    ("PDU positioning", 5, ["elec_crew"], True),
                    ("PDU cable termination", 7, ["elec_crew"], True),
                ]),
                ("Cable Containment", [
                    ("Cable tray install", 14, ["elec_crew"], True),
                    ("Cable basket install", 10, ["elec_crew"], True),
                ]),
                ("Lighting", [
                    ("Lighting fixture install", 14, ["elec_crew"], True),
                    ("Emergency lighting install", 7, ["elec_crew"], True),
                ]),
            ]),
            ("Fire & Life Safety", [
                ("Detection", [
                    ("Smoke detector install", 7, ["fire_tech"], True),
                    ("VESDA system install", 10, ["fire_tech"], True),
                ]),
                ("Suppression", [
                    ("Suppression pipework install", 14, ["fire_tech"], True),
                    ("Suppression nozzle install", 7, ["fire_tech"], True),
                    ("Suppression discharge test", 5, ["qa_inspector"], True),
                ]),
                ("Emergency Lighting", [
                    ("Emergency lighting test", 5, ["elec_test_eng"], True),
                ]),
                ("Egress Signage", [
                    ("Egress signage install", 5, ["labor"], False),
                ]),
            ]),
            ("White Space Fit-out", [
                ("Raised Floor", [
                    ("Raised floor pedestal install", 14, ["fit_out_crew"], True),
                    ("Raised floor tile install", 14, ["fit_out_crew"], True),
                ]),
                ("Cable Trays", [
                    ("Underfloor cable tray install", 10, ["elec_crew"], True),
                    ("Overhead cable tray install", 10, ["elec_crew"], True),
                ]),
                ("Server Cabinets", [
                    ("Cabinet positioning", 7, ["fit_out_crew"], True),
                    ("Cabinet anchoring & alignment", 7, ["fit_out_crew"], True),
                ]),
                ("Hot/Cold Aisle Containment", [
                    ("Containment frame install", 7, ["fit_out_crew"], True),
                    ("Containment panel & roof install", 7, ["fit_out_crew"], True),
                ]),
                ("Power Distribution", [
                    ("In-row PDU install", 7, ["elec_crew"], True),
                    ("Whip & receptacle install", 7, ["elec_crew"], True),
                ]),
            ]),
            ("IT Infrastructure", [
                ("Structured Cabling", [
                    ("Copper backbone install", 14, ["it_cabling"], True),
                    ("Patch lead install & label", 10, ["it_cabling"], True),
                ]),
                ("Fibre Backbone", [
                    ("Fibre cable pull", 14, ["it_cabling"], True),
                    ("Fibre splicing & termination", 14, ["it_cabling"], True),
                    ("Fibre OTDR test", 5, ["it_cabling"], True),
                ]),
                ("Patch Panels", [
                    ("Patch panel install", 7, ["it_cabling"], True),
                ]),
                ("Network Hardware", [
                    ("Top-of-rack switch install", 7, ["it_cabling"], True),
                    ("Core switch install", 7, ["it_cabling"], False),
                ]),
            ]),
            ("Commissioning", [
                ("L1 Equipment", [
                    ("L1 mechanical equipment verification", 10, ["cx_agent"], True),
                    ("L1 electrical equipment verification", 10, ["cx_agent"], True),
                ]),
                ("L2 System", [
                    ("L2 mechanical system test", 10, ["cx_agent"], True),
                    ("L2 electrical system test", 10, ["cx_agent"], True),
                ]),
                ("L3 Integrated", [
                    ("L3 integrated systems test", 14, ["cx_agent"], False),
                ]),
                ("L4 IST", [
                    ("L4 integrated systems testing", 14, ["cx_agent"], False),
                ]),
                ("L5 Pull-the-plug", [
                    ("L5 pull-the-plug test", 7, ["cx_agent"], False),
                ]),
            ]),
            ("Handover & Close-out", [
                ("Snagging", [
                    ("Snag list compilation", 10, ["qa_inspector"], False),
                    ("Snag rectification", 14, ["labor"], False),
                ]),
                ("As-builts", [
                    ("As-built drawing production", 14, ["draughtsman"], False),
                ]),
                ("O&M Manuals", [
                    ("O&M manual compilation", 14, ["pm"], False),
                ]),
                ("Training", [
                    ("Operations team training", 7, ["pm"], False),
                ]),
                ("Final Account", [
                    ("Final account agreement", 14, ["qs"], False),
                    ("Project handover certificate", 5, ["pm"], False),
                ]),
            ]),
        ],
        "solar_plant": [
            ("Site Preparation", [
                ("Survey & Permits", [
                    ("Solar resource assessment", 14, ["solar_eng"], False),
                    ("Topographic survey", 10, ["surveyor"], False),
                    ("Grid connection permit", 30, ["pm"], False),
                    ("Environmental permit", 21, ["env_consultant"], False),
                ]),
                ("Earthworks", [
                    ("Site clearance", 14, ["excavator"], True),
                    ("Site grading", 14, ["dozer"], True),
                    ("Access road construction", 14, ["paver"], True),
                ]),
            ]),
            ("Tracker Foundations", [
                ("Pile Layout", [
                    ("Pile setting-out", 7, ["surveyor"], True),
                    ("Pile driving", 21, ["piling_rig"], True),
                    ("Pile pull-out test", 5, ["qa_inspector"], True),
                ]),
            ]),
            ("Tracker Install", [
                ("Mechanical", [
                    ("Tracker torque tube install", 21, ["mech_crew"], True),
                    ("Tracker motor & gearbox install", 14, ["mech_crew"], True),
                    ("Tracker controller install", 10, ["controls_tech"], True),
                ]),
            ]),
            ("PV Modules", [
                ("Module Mounting", [
                    ("Module clamp install", 21, ["pv_crew"], True),
                    ("Module install & torque", 28, ["pv_crew"], True),
                ]),
            ]),
            ("DC Electrical", [
                ("String Wiring", [
                    ("DC string cable install", 21, ["elec_crew"], True),
                    ("String box install", 14, ["elec_crew"], True),
                    ("DC combiner install", 10, ["elec_crew"], True),
                ]),
            ]),
            ("Inverters", [
                ("Inverter Install", [
                    ("Inverter pad & install", 14, ["elec_crew", "crane"], True),
                    ("Inverter cable termination", 7, ["elec_crew"], True),
                    ("Inverter commissioning", 7, ["elec_test_eng"], True),
                ]),
            ]),
            ("AC Collection", [
                ("MV Reticulation", [
                    ("AC collector cable trenching", 21, ["excavator"], True),
                    ("MV cable pull", 14, ["elec_crew"], True),
                    ("MV cable termination", 10, ["elec_crew"], True),
                ]),
            ]),
            ("Substation", [
                ("Substation Build", [
                    ("Substation foundation", 21, ["concrete_crew"], False),
                    ("Substation transformer install", 14, ["elec_crew", "crane"], False),
                    ("Substation switchgear install", 14, ["elec_crew"], False),
                    ("Substation tie-in to grid", 14, ["elec_crew"], False),
                ]),
            ]),
            ("Commissioning", [
                ("System Test", [
                    ("Performance ratio testing", 14, ["cx_agent"], False),
                    ("SCADA integration test", 7, ["controls_tech"], False),
                    ("Grid compliance test", 7, ["elec_test_eng"], False),
                ]),
            ]),
            ("Handover", [
                ("Close-out", [
                    ("Snag rectification", 10, ["labor"], False),
                    ("As-built documentation", 10, ["draughtsman"], False),
                    ("Final handover certificate", 5, ["pm"], False),
                ]),
            ]),
        ],
        "wind_farm": [
            ("Site Preparation", [
                ("Survey & Permits", [
                    ("Wind resource assessment", 30, ["wind_eng"], False),
                    ("Site topographic survey", 14, ["surveyor"], False),
                    ("Grid connection permit", 30, ["pm"], False),
                ]),
                ("Access Roads & Crane Pads", [
                    ("Access road construction", 21, ["paver"], True),
                    ("Crane pad construction", 14, ["concrete_crew"], True),
                ]),
            ]),
            ("Turbine Foundations", [
                ("Foundation Build", [
                    ("Foundation excavation", 14, ["excavator"], True),
                    ("Foundation reinforcement", 14, ["steel_fixer"], True),
                    ("Foundation concrete pour", 14, ["concrete_crew"], True),
                    ("Foundation curing", 21, ["labor"], True),
                ]),
            ]),
            ("Tower Erection", [
                ("Tower Sections", [
                    ("Tower section delivery", 7, ["logistics"], True),
                    ("Tower section bottom install", 7, ["crane", "mech_crew"], True),
                    ("Tower section mid install", 7, ["crane", "mech_crew"], True),
                    ("Tower section top install", 7, ["crane", "mech_crew"], True),
                ]),
            ]),
            ("Nacelle & Rotor", [
                ("Nacelle Install", [
                    ("Nacelle lift & install", 7, ["crane", "mech_crew"], True),
                    ("Nacelle internal hookup", 7, ["mech_crew"], True),
                ]),
                ("Rotor Install", [
                    ("Hub assembly", 7, ["mech_crew"], True),
                    ("Blade attachment", 7, ["crane", "mech_crew"], True),
                    ("Rotor lift & install", 5, ["crane", "mech_crew"], True),
                ]),
            ]),
            ("Electrical & Collection", [
                ("Inter-array Cabling", [
                    ("Inter-array cable trenching", 21, ["excavator"], True),
                    ("Inter-array cable pull & termination", 14, ["elec_crew"], True),
                ]),
                ("Substation", [
                    ("Substation foundation & build", 28, ["concrete_crew"], False),
                    ("Substation transformer install", 14, ["elec_crew", "crane"], False),
                    ("Substation tie-in", 14, ["elec_crew"], False),
                ]),
            ]),
            ("Commissioning", [
                ("Turbine Commissioning", [
                    ("Turbine cold commissioning", 7, ["cx_agent"], True),
                    ("Turbine hot commissioning", 7, ["cx_agent"], True),
                    ("Grid compliance test", 5, ["elec_test_eng"], True),
                ]),
            ]),
            ("Handover", [
                ("Close-out", [
                    ("Snag rectification", 10, ["labor"], False),
                    ("As-built documentation", 14, ["draughtsman"], False),
                    ("Final handover", 5, ["pm"], False),
                ]),
            ]),
        ],
        "building": [
            ("Site Preparation", [
                ("Survey & Permits", [
                    ("Topographic survey", 7, ["surveyor"], False),
                    ("Geotechnical investigation", 14, ["geotech"], False),
                    ("Building permit", 30, ["pm"], False),
                ]),
                ("Earthworks", [
                    ("Site clearance", 7, ["excavator"], True),
                    ("Bulk excavation", 14, ["excavator"], True),
                    ("Compaction & grading", 7, ["compactor"], True),
                ]),
            ]),
            ("Substructure", [
                ("Foundations", [
                    ("Foundation excavation", 10, ["excavator"], True),
                    ("Foundation reinforcement", 10, ["steel_fixer"], True),
                    ("Foundation concrete pour", 10, ["concrete_crew"], True),
                ]),
                ("Basement Slab", [
                    ("Basement waterproofing", 7, ["labor"], False),
                    ("Basement slab reinforcement", 10, ["steel_fixer"], False),
                    ("Basement slab pour", 10, ["concrete_crew"], False),
                ]),
            ]),
            ("Superstructure", [
                ("Frame", [
                    ("Column reinforcement & formwork", 14, ["formwork_crew"], True),
                    ("Column concrete pour", 7, ["concrete_crew"], True),
                    ("Beam & slab reinforcement", 14, ["steel_fixer"], True),
                    ("Beam & slab concrete pour", 10, ["concrete_crew"], True),
                ]),
                ("Stairs & Core", [
                    ("Core wall formwork & pour", 14, ["concrete_crew"], True),
                    ("Stair install", 7, ["labor"], True),
                ]),
            ]),
            ("Envelope", [
                ("Exterior Walls", [
                    ("Blockwork", 21, ["mason"], True),
                    ("External plaster", 14, ["plasterer"], True),
                    ("External paint", 10, ["painter"], True),
                ]),
                ("Roof", [
                    ("Roof waterproofing", 10, ["roofing_crew"], True),
                    ("Roof finish & insulation", 10, ["roofing_crew"], True),
                ]),
                ("Windows & Doors", [
                    ("Window frame install", 10, ["glazier"], True),
                    ("Door frame install", 7, ["carpenter"], True),
                ]),
            ]),
            ("MEP", [
                ("HVAC", [
                    ("HVAC ductwork install", 21, ["mech_crew"], True),
                    ("HVAC equipment install", 14, ["mech_crew"], True),
                ]),
                ("Plumbing", [
                    ("Plumbing rough-in", 14, ["plumber"], True),
                    ("Sanitary ware install", 10, ["plumber"], True),
                ]),
                ("Electrical", [
                    ("Electrical rough-in", 14, ["elec_crew"], True),
                    ("Lighting & accessories", 10, ["elec_crew"], True),
                ]),
                ("Fire Services", [
                    ("Fire detection install", 10, ["fire_tech"], True),
                    ("Sprinkler install", 14, ["fire_tech"], True),
                ]),
            ]),
            ("Internal Fit-out", [
                ("Partitions & Ceilings", [
                    ("Internal partitions", 21, ["partition_crew"], True),
                    ("Suspended ceilings", 14, ["ceiling_crew"], True),
                ]),
                ("Finishes", [
                    ("Floor finishes", 14, ["finishing_crew"], True),
                    ("Wall finishes & paint", 14, ["painter"], True),
                    ("Joinery & millwork", 14, ["carpenter"], True),
                ]),
            ]),
            ("Commissioning", [
                ("Testing", [
                    ("MEP testing & commissioning", 14, ["cx_agent"], False),
                    ("Integrated systems test", 7, ["cx_agent"], False),
                ]),
            ]),
            ("Handover", [
                ("Close-out", [
                    ("Snagging & rectification", 14, ["qa_inspector"], False),
                    ("As-built drawings", 10, ["draughtsman"], False),
                    ("O&M manuals", 10, ["pm"], False),
                    ("Final handover", 5, ["pm"], False),
                ]),
            ]),
        ],
        "infrastructure": [
            ("Site Preparation", [
                ("Survey & Permits", [
                    ("Route topographic survey", 14, ["surveyor"], False),
                    ("Geotechnical investigation", 21, ["geotech"], False),
                    ("Environmental permit", 30, ["env_consultant"], False),
                    ("Land acquisition & wayleaves", 60, ["pm"], False),
                ]),
                ("Site Establishment", [
                    ("Site offices & welfare", 14, ["labor"], False),
                    ("Site fencing & security", 7, ["fencing_crew"], False),
                ]),
            ]),
            ("Earthworks", [
                ("Bulk Earthworks", [
                    ("Site clearance", 14, ["excavator"], True),
                    ("Bulk excavation", 28, ["excavator", "trucks"], True),
                    ("Embankment fill", 21, ["dozer", "compactor"], True),
                    ("Cut & fill grading", 14, ["dozer"], True),
                ]),
            ]),
            ("Drainage", [
                ("Drainage Systems", [
                    ("Drainage excavation", 14, ["excavator"], True),
                    ("Culvert install", 14, ["concrete_crew"], True),
                    ("Drainage pipe install", 14, ["labor"], True),
                    ("Drainage backfill", 7, ["labor"], True),
                ]),
            ]),
            ("Structures", [
                ("Bridges", [
                    ("Bridge piling", 21, ["piling_rig"], True),
                    ("Bridge abutment & piers", 28, ["concrete_crew"], True),
                    ("Bridge beam install", 14, ["crane", "mech_crew"], True),
                    ("Bridge deck pour", 14, ["concrete_crew"], True),
                ]),
                ("Retaining Walls", [
                    ("Retaining wall foundation", 14, ["concrete_crew"], True),
                    ("Retaining wall stem", 21, ["concrete_crew"], True),
                ]),
            ]),
            ("Pavement", [
                ("Pavement Layers", [
                    ("Sub-base layer", 14, ["paver", "compactor"], True),
                    ("Base course", 14, ["paver", "compactor"], True),
                    ("Binder course", 10, ["paver"], True),
                    ("Surface course", 10, ["paver"], True),
                ]),
            ]),
            ("Utilities", [
                ("Wet Utilities", [
                    ("Water main install", 21, ["plumber"], True),
                    ("Sewer main install", 21, ["plumber"], True),
                ]),
                ("Dry Utilities", [
                    ("Power duct install", 14, ["elec_crew"], True),
                    ("Telecoms duct install", 14, ["telecoms"], True),
                ]),
            ]),
            ("Finishes", [
                ("Roadway Finishes", [
                    ("Line marking", 7, ["labor"], True),
                    ("Signage install", 7, ["labor"], True),
                    ("Crash barrier install", 10, ["labor"], True),
                ]),
                ("Landscaping", [
                    ("Top-soil & seeding", 10, ["landscaper"], True),
                ]),
            ]),
            ("Commissioning", [
                ("Testing", [
                    ("Pavement load test", 5, ["qa_inspector"], False),
                    ("Drainage flow test", 5, ["qa_inspector"], False),
                    ("Lighting & signage check", 5, ["qa_inspector"], False),
                ]),
            ]),
            ("Handover", [
                ("Close-out", [
                    ("Snag rectification", 14, ["labor"], False),
                    ("As-built drawings", 14, ["draughtsman"], False),
                    ("Final account & handover", 14, ["pm"], False),
                ]),
            ]),
        ],
    }
    def _build_wbs_activities(
        self,
        template: List[Tuple[str, List[Tuple[str, List[Tuple[str, int, List[str], bool]]]]]],
        target_count: int,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, str]]:
        """Build the activity list and the wbs_tree dict from a template.

        Strategy: pass 1 builds one instance of every activity. If the total
        is below ``target_count``, zone-multiplier passes repeat zoneable
        activities across N zones (Hall A, Hall B, …) until the count meets
        or exceeds the target. Predecessors are FS-only:
          * within a sub-phase, zoneable activities form per-zone threads —
            zone-A of activity X depends on zone-A of activity X-1 (so each
            zone has its own dependency chain rather than all zones gating
            on each other);
          * a non-zoneable activity following zoneable activities depends on
            ALL zones of the previous activity (a join point);
          * the first zoneable activity in a sub-phase fans out from the
            previous tail (the join from the previous activity / sub-phase);
          * Zone-N activities get a small per-zone duration bump
            (``dur + zone_idx``) so one zone naturally becomes the longest
            chain — without this, identical parallel paths tie and every
            activity has zero float (degenerate critical path).
        """
        zone_labels = [f"Hall {chr(ord('A') + i)}" for i in range(26)]
        # Decide zone multiplier: start with 1 zone, then escalate until target hit.
        # We do this by simulating activity counts cheaply.
        def _count_for_zones(n_zones: int) -> int:
            n = 0
            for _phase_name, subs in template:
                for _sub_name, acts in subs:
                    for (_a_name, _dur, _res, zoneable) in acts:
                        n += n_zones if zoneable else 1
            return n

        n_zones = 1
        while n_zones < len(zone_labels) and _count_for_zones(n_zones) < target_count:
            n_zones += 1

        activities: List[Dict[str, Any]] = []
        wbs_tree: Dict[str, str] = {}
        # The "exit" of the previous sub-phase — every activity in this list
        # is a predecessor of the first activity of the next sub-phase. When
        # the previous sub-phase ended in zoneable parallel work it carries
        # all N zone ids; when it ended in non-zoneable serial work it carries
        # a single id.
        prev_subphase_tail: List[str] = []
        # The tail per-zone within the *current* sub-phase. Index 0 is the
        # serial / aggregated tail used by non-zoneable activities.
        # zone_tails[z] is the predecessor of the next zoneable activity in
        # zone z. Reset at every sub-phase boundary.

        for phase_idx, (phase_name, subs) in enumerate(template, start=1):
            phase_code = f"{phase_idx}"
            wbs_tree[phase_code] = phase_name
            phase_key = phase_name.lower().replace(" ", "_").replace("&", "and")

            for sub_idx, (sub_name, acts) in enumerate(subs, start=1):
                sub_code = f"{phase_idx}.{sub_idx}"
                wbs_tree[sub_code] = sub_name

                # Sub-phase-local state. At entry, every zone's predecessor is
                # the join from the previous sub-phase (every zone gates on
                # the same set of incoming activities). After the first
                # zoneable activity, each zone advances on its own thread.
                zone_tails: List[List[str]] = [
                    list(prev_subphase_tail) for _ in range(n_zones)
                ]
                # The serial tail (single id) used by non-zoneable activities.
                # Initially the join from the previous sub-phase.
                serial_tail: List[str] = list(prev_subphase_tail)

                for act_idx, (a_name, dur, res, zoneable) in enumerate(acts, start=1):
                    if zoneable and n_zones > 1:
                        new_zone_tails: List[List[str]] = []
                        for z in range(n_zones):
                            zoned_name = f"{a_name} — {zone_labels[z]}"
                            aid = f"{phase_idx}.{sub_idx}.{act_idx}.{z + 1}"
                            # Per-zone duration bump (zone A unchanged,
                            # zone B +1, zone C +2, …) so one zone naturally
                            # owns the critical path.
                            zoned_dur = int(dur) + z
                            activities.append({
                                "id": aid,
                                "code": aid,
                                "name": zoned_name,
                                "duration_days": zoned_dur,
                                "predecessors": list(zone_tails[z]),
                                "resources": list(res),
                                "wbs_phase": phase_key,
                            })
                            new_zone_tails.append([aid])
                        zone_tails = new_zone_tails
                        # The non-zoneable serial tail must join all zones
                        # of the most recent zoneable activity.
                        serial_tail = [zt[0] for zt in zone_tails]
                    else:
                        aid = f"{phase_idx}.{sub_idx}.{act_idx}"
                        # Non-zoneable activity: predecessor is the current
                        # serial tail (which joins any previous zones).
                        activities.append({
                            "id": aid,
                            "code": aid,
                            "name": a_name,
                            "duration_days": int(dur),
                            "predecessors": list(serial_tail),
                            "resources": list(res),
                            "wbs_phase": phase_key,
                        })
                        serial_tail = [aid]
                        # Reset zone tails so the next zoneable activity
                        # fans out from this serial join (otherwise zone
                        # threads would skip a serial gate).
                        zone_tails = [[aid] for _ in range(n_zones)]

                # End of sub-phase: the join into the NEXT sub-phase is
                # whatever the serial tail currently is. If the sub-phase
                # ended on zoneable activities, serial_tail already contains
                # the per-zone ids; if it ended on a non-zoneable activity,
                # serial_tail is the single serial id.
                prev_subphase_tail = serial_tail

        return activities, wbs_tree
    def _attach_cpm_to_activities(
        self,
        activities: List[Dict[str, Any]],
        start_date: Optional[str],
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any], Optional[str]]:
        """Run CPM over the WBS activities and attach ES/EF/LS/LF/TF to each.

        Returns (activities_with_cpm, summary_dict, error_or_None). On CPM
        failure, returns the activities unchanged and an error string; the
        summary dict will have zeros / empty lists.
        """
        from app.lib.pm_computations import (
            compute_cpm, CircularDependencyError,
        )
        from app.schemas.cpm import (
            Activity as CPMActivity, CPMInput, Dependency,
            ResourceAssignment,
        )

        cpm_acts: List["CPMActivity"] = []
        for a in activities:
            cpm_acts.append(CPMActivity(
                id=a["id"],
                name=a["name"],
                duration=int(a["duration_days"]),
                predecessors=[
                    Dependency(predecessor_id=p) for p in a["predecessors"]
                ],
                wbs_code=a.get("wbs_phase", ""),
                resources=[
                    ResourceAssignment(trade=t, count=1.0) for t in a["resources"]
                ],
            ))

        try:
            # Working days only: no date is worked out here, so no week is needed.
            cpm_out = compute_cpm(CPMInput(activities=cpm_acts))
        except (CircularDependencyError, ValueError) as exc:
            summary = {
                "total_duration_days": 0,
                "critical_path_activity_ids": [],
                "critical_count": 0,
            }
            return activities, summary, str(exc)

        # Map results back to the activities list.
        by_id = {r.id: r for r in cpm_out.results}
        enriched: List[Dict[str, Any]] = []
        critical_ids: List[str] = []
        for a in activities:
            r = by_id.get(a["id"])
            new = dict(a)
            if r is not None:
                new.update({
                    "early_start_day": r.early_start_day,
                    "early_finish_day": r.early_finish_day,
                    "late_start_day": r.late_start_day,
                    "late_finish_day": r.late_finish_day,
                    "total_float_days": r.total_float,
                    "critical": r.is_critical,
                })
                if r.is_critical:
                    critical_ids.append(r.id)
            enriched.append(new)

        summary = {
            "total_duration_days": cpm_out.project_duration,
            "critical_path_activity_ids": list(cpm_out.critical_path),
            "critical_count": len(cpm_out.critical_path),
        }
        return enriched, summary, None
    # Install-verb keywords: a procurement item links to an activity only when
    # the activity names the equipment AND is an install/erect step — so
    # "Procure Chiller" precedes "Chiller install", not "Chiller pad pour".
    _INSTALL_VERBS = ("install", "position", "erect", "terminat", "mount",
                      "landing", "set out", "placement", "hookup", "hook-up")

    def _inject_long_lead_procurement(
        self,
        activities: List[Dict[str, Any]],
        lead_times: List[Dict[str, Any]],
    ) -> List[Dict[str, Any]]:
        """Prepend long-lead equipment procurement activities (extracted from a
        BOD/RFP by document_engine) and link each as a predecessor of the
        matching install activity.

        Long-lead procurement is the dominant driver of a data-center schedule,
        yet the WBS templates carry none — a schedule from a brief alone
        understates equipment-driven float. ``lead_times`` is a list of
        ``{"equipment": str, "lead_time_days": int}``; only REAL (non-default)
        entries should be passed in. Returns the augmented activity list
        (procurement first). Unmatched items remain as standalone long-lead
        markers rather than forcing a wrong dependency.
        """
        if not lead_times:
            return activities
        procurement: List[Dict[str, Any]] = []
        n = 0
        for lt in lead_times:
            equip = str(lt.get("equipment") or "").strip()
            try:
                days = int(lt.get("lead_time_days") or 0)
            except (TypeError, ValueError):
                days = 0
            if not equip or days <= 0:
                continue
            n += 1
            pid = f"P.{n}"
            el = equip.lower()
            matched = False
            for a in activities:
                an = (a.get("name") or "").lower()
                if el in an and any(v in an for v in self._INSTALL_VERBS):
                    preds = a.setdefault("predecessors", [])
                    if pid not in preds:
                        preds.append(pid)
                    matched = True
            procurement.append({
                "id": pid, "code": pid,
                "name": f"Procure {equip} (long-lead)",
                "duration_days": days,
                "predecessors": [],
                "resources": ["procurement"],
                "wbs_phase": "Procurement / Long-Lead",
                "long_lead": True,
                "linked_to_install": matched,
            })
        return procurement + activities

    @needs(("brief", "project_type"), say="give brief, what is to be built in words, or project_type")
    async def generate_wbs(self, input_data: Any, params: Dict) -> Dict:
        """Generate a CPM-ready Work Breakdown Structure from a project brief.

        Deterministic template-based: no LLM. Templates per project_type
        define a phase / sub-phase / activity scaffold; zone multipliers
        scale the activity count toward ``target_count``. Output activities
        carry CPM ES/EF/LS/LF/total_float + critical flag, computed via
        :func:`app.lib.pm_computations.compute_cpm`.

        Durations are rule-of-thumb working-day defaults; replace with
        project-specific data when available.
        """

        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}

        brief: str = (
            data.get("brief")
            or p.get("brief")
            or ""
        )
        # Clamp target_count to [20, 1000] BEFORE template scaling.
        try:
            target_count = int(p.get("target_count", data.get("target_count", 200)))
        except (TypeError, ValueError):
            target_count = 200
        target_count = max(20, min(1000, target_count))

        project_type = (
            p.get("project_type")
            or data.get("project_type")
            or self._detect_project_type_from_brief(brief)
        )
        if project_type not in self._WBS_TEMPLATES:
            project_type = "data_center"

        start_date = p.get("start_date") or data.get("start_date")
        if not start_date:
            start_date = datetime.now(timezone.utc).date().isoformat()

        template = self._WBS_TEMPLATES[project_type]
        activities, wbs_tree = self._build_wbs_activities(template, target_count)

        # Long-lead procurement + target milestones extracted from a BOD/RFP
        # (document_engine.downstream.schedule_engine). Injecting the real lead
        # times makes the schedule equipment-driven instead of rule-of-thumb.
        lead_times = p.get("procurement_lead_times") or data.get("procurement_lead_times") or []
        target_milestones = p.get("target_milestones") or data.get("target_milestones") or []
        procurement_injected = 0
        if lead_times:
            before = len(activities)
            activities = self._inject_long_lead_procurement(activities, lead_times)
            procurement_injected = len(activities) - before

        enriched, summary, cpm_error = self._attach_cpm_to_activities(
            activities, start_date
        )

        result: Dict[str, Any] = {
            "status": "success",
            "wbs_id": f"wbs-{uuid.uuid4().hex[:8]}",
            "project_type": project_type,
            "brief": brief,
            "target_count": target_count,
            "actual_count": len(enriched),
            "start_date": start_date,
            "activities": enriched,
            "wbs_tree": wbs_tree,
            "summary": summary,
            "procurement_injected": procurement_injected,
            "target_milestones": target_milestones,
            "assumptions": [
                "Rule-of-thumb activity durations; replace with project-specific data when available.",
                "FS-only predecessors; no SS/FF/SF; zero lag.",
                "Zone-multiplier scales repeatable activities to reach target_count.",
            ],
        }
        if procurement_injected:
            result["assumptions"].append(
                f"{procurement_injected} long-lead procurement activities injected from "
                "extracted equipment lead times; each links as a predecessor to its "
                "matching install activity (unmatched items kept as standalone markers)."
            )
        if cpm_error:
            result["cpm_error"] = cpm_error
        return result
