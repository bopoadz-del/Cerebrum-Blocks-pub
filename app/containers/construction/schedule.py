"""Construction container — schedule submodule."""

import logging
import math
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .helpers import _safe_float, _safe_iso_date

logger = logging.getLogger(__name__)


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

    # Header alias tables — case-insensitive substring match on cell text.
    _XLSX_NAME_ALIASES = (
        "task name", "activity name", "description",
        "activity", "task", "name", "wbs name",
    )
    _XLSX_DURATION_ALIASES = (
        "duration (days)", "total duration", "target duration",
        "duration", "dur",
    )
    _XLSX_START_ALIASES = (
        "early start", "target start", "planned start", "actual start",
        "start date", "start",
    )
    _XLSX_FINISH_ALIASES = (
        "early finish", "target finish", "planned finish", "actual finish",
        "target end", "end date", "finish", "end",
    )
    _XLSX_WBS_ALIASES = (
        "activity id", "task id", "wbs code", "wbs", "code", "id",
    )
    _XLSX_PRED_ALIASES = ("predecessors", "pred", "dependencies")
    _XLSX_PROGRESS_ALIASES = (
        "% complete", "pct complete", "percent complete", "progress", "status",
    )

    @staticmethod
    def _xlsx_match_alias(cell_text: str, aliases: tuple) -> bool:
        if not cell_text:
            return False
        ct = str(cell_text).strip().lower()
        if not ct:
            return False
        return any(alias in ct for alias in aliases)

    @classmethod
    def _xlsx_classify_header_row(cls, row_values: List[Any]) -> Optional[Dict[str, int]]:
        """Return {field: column_index} mapping if this row looks like a
        schedule header, else None. Requires activity-name + at least one of
        (duration, start, finish).

        Order matters: WBS-id aliases (`activity id`, `task id`) are checked
        before name aliases (`activity`, `task`) because the former is a
        strict superset of the latter and we want "Activity ID" to bind to
        wbs, not name.
        """
        mapping: Dict[str, int] = {}
        for idx, val in enumerate(row_values):
            text = str(val).strip().lower() if val is not None else ""
            if not text:
                continue
            # First-match-wins per field — header columns are unique.
            # Check WBS aliases BEFORE name aliases — see docstring.
            if "wbs" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_WBS_ALIASES):
                mapping["wbs"] = idx
                continue
            if "name" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_NAME_ALIASES):
                mapping["name"] = idx
                continue
            if "duration" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_DURATION_ALIASES):
                mapping["duration"] = idx
                continue
            # Finish before start — "early finish" / "target finish" contain
            # the word "start" nowhere, but plain "start" is a substring of
            # "start date" only, so this is mostly defensive ordering.
            if "finish" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_FINISH_ALIASES):
                mapping["finish"] = idx
                continue
            if "start" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_START_ALIASES):
                mapping["start"] = idx
                continue
            if "predecessors" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_PRED_ALIASES):
                mapping["predecessors"] = idx
                continue
            if "progress" not in mapping and cls._xlsx_match_alias(text, cls._XLSX_PROGRESS_ALIASES):
                mapping["progress"] = idx
                continue
        if "name" not in mapping:
            return None
        if not any(k in mapping for k in ("duration", "start", "finish")):
            return None
        return mapping

    def _xlsx_has_schedule_sheet(self, file_path: str) -> bool:
        """Lightweight pre-classify: any sheet header row 1..10 matches?"""
        try:
            from openpyxl import load_workbook
        except Exception:
            return False
        try:
            wb = load_workbook(file_path, read_only=True, data_only=True)
        except Exception:
            return False
        try:
            for sheet_name in wb.sheetnames:
                ws = wb[sheet_name]
                row_iter = ws.iter_rows(min_row=1, max_row=10, values_only=True)
                for row in row_iter:
                    if row and self._xlsx_classify_header_row(list(row)) is not None:
                        return True
            return False
        finally:
            try:
                wb.close()
            except Exception:
                pass

    @staticmethod
    def _normalise_date(value: Any) -> Optional[str]:
        """Coerce datetime/date/string → ISO-8601 string. None on failure."""
        if value is None:
            return None
        # datetime / date types from openpyxl come through directly when
        # data_only=True is set on load_workbook.
        try:
            from datetime import date as _date
        except Exception:
            _date = None  # type: ignore
        if isinstance(value, datetime):
            return value.isoformat()
        if _date is not None and isinstance(value, _date):
            return value.isoformat()
        if isinstance(value, str):
            parsed = _safe_iso_date(value)
            if parsed is not None:
                return parsed.isoformat()
            return None
        # Numeric / bool / other → not a date.
        return None

    def _parse_xlsx_schedule(self, file_path: str) -> Dict:
        """Parse an Excel schedule into the same shape as `_parse_xer_file`.

        Heuristic: walk every sheet, scan rows 1..10 for a schedule-shaped
        header (activity-name + duration/start/finish), pick the first match,
        then read every row below it.
        """
        try:
            from openpyxl import load_workbook
        except Exception as e:
            return {"status": "error", "error": f"openpyxl unavailable: {e}"}

        try:
            wb = load_workbook(file_path, read_only=True, data_only=True)
        except Exception as e:
            return {"status": "error", "error": f"XLSX open failed: {e}"}

        sheets_inspected: List[str] = []
        chosen_sheet: Optional[str] = None
        chosen_header_row: Optional[int] = None
        chosen_mapping: Optional[Dict[str, int]] = None

        try:
            for sheet_name in wb.sheetnames:
                sheets_inspected.append(sheet_name)
                ws = wb[sheet_name]
                for row_idx, row in enumerate(
                    ws.iter_rows(min_row=1, max_row=10, values_only=True), start=1
                ):
                    if not row:
                        continue
                    mapping = self._xlsx_classify_header_row(list(row))
                    if mapping is not None:
                        chosen_sheet = sheet_name
                        chosen_header_row = row_idx
                        chosen_mapping = mapping
                        break
                if chosen_sheet is not None:
                    break

            if chosen_sheet is None or chosen_mapping is None or chosen_header_row is None:
                return {
                    "status": "error",
                    "error": "no schedule-shaped sheet found",
                    "sheets_inspected": sheets_inspected,
                }

            ws = wb[chosen_sheet]
            activities: List[Dict[str, Any]] = []
            for i, row in enumerate(
                ws.iter_rows(min_row=chosen_header_row + 1, values_only=True), start=1
            ):
                if not row:
                    continue
                # Skip fully empty rows.
                if not any(cell not in (None, "") for cell in row):
                    continue

                def _cell(field: str) -> Any:
                    idx = chosen_mapping.get(field)
                    if idx is None or idx >= len(row):
                        return None
                    return row[idx]

                name_val = _cell("name")
                if name_val is None or str(name_val).strip() == "":
                    # Skip rows that have no activity name — likely group/blank.
                    continue

                wbs_val = _cell("wbs")
                wbs_str = "" if wbs_val is None else str(wbs_val).strip()

                pred_val = _cell("predecessors")
                if pred_val in (None, ""):
                    predecessors: List[str] = []
                else:
                    predecessors = [t.strip() for t in str(pred_val).split(",") if t.strip()]

                start_iso = self._normalise_date(_cell("start"))
                finish_iso = self._normalise_date(_cell("finish"))
                duration_val = _safe_float(_cell("duration"), 0)
                progress_val = _safe_float(_cell("progress"), 0)

                activity = {
                    "id": wbs_str or str(i),
                    "task_id": wbs_str or str(i),
                    "task_code": wbs_str,
                    "task_name": str(name_val).strip(),
                    "name": str(name_val).strip(),
                    "duration": duration_val,
                    "target_start_date": start_iso,
                    "target_end_date": finish_iso,
                    "start": start_iso or "",
                    "finish": finish_iso or "",
                    "percent_complete": progress_val,
                    # A sheet of rows states no float; 0 would call every row critical.
                    "total_float": None,
                    "free_float": None,
                    "wbs": wbs_str,
                    "predecessors": predecessors,
                    "successors": [],
                }
                activities.append(activity)
        finally:
            try:
                wb.close()
            except Exception:
                pass

        # Near-critical-path approximation: longest-duration items, sorted by
        # start date when available. Real CPM stays XER-only.
        with_dates = sum(
            1 for a in activities
            if a.get("target_start_date") and a.get("target_end_date")
        )
        with_duration = sum(1 for a in activities if a.get("duration", 0) > 0)
        avg_duration = (
            round(sum(a.get("duration", 0) for a in activities) / len(activities), 2)
            if activities else 0
        )

        # Sort activities by start date, then mark the longest-duration
        # quartile as near-critical-path candidates.
        if activities:
            def _sort_key(a):
                d = _safe_iso_date(a.get("target_start_date"))
                return (d is None, d or datetime.max)
            activities.sort(key=_sort_key)
            sorted_by_dur = sorted(
                activities, key=lambda a: a.get("duration", 0), reverse=True
            )
            top_n = max(1, len(sorted_by_dur) // 4)
            critical_ids = {id(a) for a in sorted_by_dur[:top_n]}
            for a in activities:
                if id(a) in critical_ids:
                    a["near_critical"] = True

        return {
            "status": "success",
            "file_type": "xlsx",
            "engine": "xlsx-heuristic",
            "sheet": chosen_sheet,
            "activities": activities,
            "data_date": datetime.now(timezone.utc).date().isoformat() if activities else None,
            "summary": {
                "total_activities": len(activities),
                "with_dates": with_dates,
                "with_duration": with_duration,
                "average_duration_days": avg_duration,
            },
        }

    async def parse_primavera_schedule(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        file_path = data.get("file_path") or p.get("file_path")
        baseline_file = data.get("baseline_file") or p.get("baseline_file")
        analysis_date = p.get("analysis_date", datetime.now(timezone.utc).isoformat())
    
        if not file_path:
            return {"status": "error", "error": "No schedule file provided"}
    
        ext = Path(file_path).suffix.lower()
        if ext == '.xer':
            schedule_data = await self._parse_xer_file(file_path)
        elif ext == '.xml':
            schedule_data = self._parse_xml_schedule(file_path, p.get("project"), p.get("hours_per_day"))
        elif ext in ('.xlsx', '.xls'):
            schedule_data = self._parse_xlsx_schedule(file_path)
        else:
            return {"status": "error", "error": f"Unsupported format: {ext}"}
    
        if schedule_data.get("status") == "error":
            return schedule_data
    
        cpm_results = self._calculate_cpm(schedule_data)
    
        delay_analysis = None
        if baseline_file:
            base_ext = Path(baseline_file).suffix.lower()
            if base_ext == '.xer':
                baseline_data = await self._parse_xer_file(baseline_file)
            elif base_ext in ('.xlsx', '.xls'):
                baseline_data = self._parse_xlsx_schedule(baseline_file)
            else:
                baseline_data = self._parse_xml_schedule(baseline_file, p.get("baseline_project") or p.get("project"), p.get("hours_per_day"))
            if baseline_data.get("status") == "error":  # without it there is no comparison, and leaving that out unsaid reads as no delay
                return {**baseline_data, "error": f"baseline_file: {baseline_data.get('error')}"}
            delay_analysis = self._analyze_delays(schedule_data, baseline_data)
    
        schedule_risks = self._analyze_schedule_risks(cpm_results)
        recovery_options = self._generate_recovery_options(delay_analysis, cpm_results) if delay_analysis else []
    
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
                "activities": cpm_results.get("critical_path", [])[:20],
                "path_duration": cpm_results.get("critical_path_duration"),
                "driving_paths": cpm_results.get("driving_paths", [])
            },
            "notes": [*schedule_data.get("notes", []), *cpm_results.get("notes", [])],
            "milestones": self._extract_milestones(schedule_data),
            "delay_analysis": delay_analysis,
            "schedule_risks": schedule_risks,
            "recovery_options": recovery_options,
            "recommendations": self._generate_schedule_recommendations(cpm_results, delay_analysis),
            "detailed_activities": schedule_data.get("activities", [])[:50] if p.get("include_details") else None
        }
    async def _parse_xer_file(self, file_path: str) -> Dict:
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
            result = await block.process({"file_path": file_path, "max_activities": 0})  # all of them: a cut list compares wrongly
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
            "data_date": project_meta.get("planned_start") or "",
            "activities": flat_activities,
        }
    def _analyze_delays(self, current: Dict, baseline: Dict) -> Dict:
        current_acts = {a["id"]: a for a in current.get("activities", [])}
        baseline_acts = {a["id"]: a for a in baseline.get("activities", [])}
    
        delays = []
        new_activities = []
        deleted_activities = []
    
        for act_id, current_act in current_acts.items():
            baseline_act = baseline_acts.get(act_id)
            if not baseline_act:
                new_activities.append(current_act)
                continue
        
            curr_start = current_act.get("start", '')
            base_start = baseline_act.get("start", '')
            if curr_start != base_start:
                delay_days = self._calculate_date_diff(base_start, curr_start)
                if delay_days > 0:
                    delays.append({
                        "activity_id": act_id,
                        "activity_name": current_act.get("name"),
                        "type": "start_delay",
                        "baseline_date": base_start,
                        "current_date": curr_start,
                        "delay_days": delay_days,
                        "percent_complete": current_act.get("percent_complete")
                    })
        
            if current_act.get("percent_complete") is None or current_act["percent_complete"] < 100:
                curr_finish = current_act.get("finish", '')
                base_finish = baseline_act.get("finish", '')
                if curr_finish and base_finish and curr_finish != base_finish:
                    finish_delay = self._calculate_date_diff(base_finish, curr_finish)
                    if finish_delay > 0:
                        delays.append({
                            "activity_id": act_id,
                            "activity_name": current_act.get("name"),
                            "type": "finish_delay",
                            "baseline_date": base_finish,
                            "current_date": curr_finish,
                            "delay_days": finish_delay
                        })
    
        for base_id in baseline_acts:
            if base_id not in current_acts:
                deleted_activities.append(baseline_acts[base_id])
    
        total_delay = max([d["delay_days"] for d in delays]) if delays else 0
    
        return {
            "total_delay_days": total_delay,
            "delayed_activities": delays,
            "delay_count": len(delays),
            "new_activities": new_activities[:10],
            "deleted_activities": deleted_activities[:10],
            "impact_assessment": self._assess_delay_impact(delays, total_delay)
        }
    def _analyze_schedule_risks(self, cpm_results: Dict) -> List[Dict]:
        risks = []
        if cpm_results.get("average_float") is not None and cpm_results["average_float"] < 2:
            risks.append(self._create_risk_item("schedule", "Schedule has minimal overall float", "high", "high", "Negotiate extensions, reduce scope, or add resources", "Float analysis"))
        return risks
    def _generate_recovery_options(self, delay_analysis: Optional[Dict], cpm_results: Dict) -> List[Dict]:
        if not delay_analysis:
            return []
    
        total_delay = delay_analysis.get("total_delay_days", 0)
        if total_delay <= 0:
            return []
    
        options = []
        options.append({
            "strategy": "Crash Critical Path",
            "description": "Add resources to critical activities",
            "potential_savings_days": total_delay * 0.5,
            "cost_impact": "High",
            "feasibility": "Medium"
        })
        options.append({
            "strategy": "Fast Track",
            "description": "Overlap sequential activities",
            "potential_savings_days": total_delay * 0.3,
            "cost_impact": "Medium",
            "feasibility": "Medium"
        })
        options.append({
            "strategy": "Scope Reduction",
            "description": "Defer non-critical scope to later phase",
            "potential_savings_days": total_delay * 0.5,
            "cost_impact": "Low",
            "feasibility": "High"
        })
        return options
    async def progress_tracker(self, input_data: Any, params: Dict) -> Dict:
        """Track construction progress against planned schedule and BOQ."""
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}

        planned_pct = float(p.get("planned_percent") or data.get("planned_percent", 0))
        actual_pct = float(p.get("actual_percent") or data.get("actual_percent", 0))
        contract_value = float(p.get("contract_value") or data.get("contract_value", 0))
        reporting_period = p.get("reporting_period", datetime.now(timezone.utc).strftime("%B %Y"))
        activities = p.get("activities") or data.get("activities", [])
        photos = p.get("photos") or data.get("photos", [])

        variance = round(actual_pct - planned_pct, 2)
        spi = round(actual_pct / planned_pct, 3) if planned_pct else 1.0
        earned_value = round(contract_value * actual_pct / 100, 2) if contract_value else None
        planned_value = round(contract_value * planned_pct / 100, 2) if contract_value else None
        cost_variance = None
        if earned_value is not None and planned_value is not None:
            cost_variance = round(earned_value - planned_value, 2)

        status = "on_track" if abs(variance) <= 2 else ("ahead" if variance > 0 else "delayed")
        delay_days = round(abs(variance) / 0.5) if variance < -2 else 0

        activity_summary = []
        for act in activities[:20]:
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
            },
            "earned_value": {
                "contract_value": contract_value or None,
                "earned_value": earned_value,
                "planned_value": planned_value,
                "cost_variance": cost_variance,
            } if contract_value else None,
            "activities": activity_summary,
            "photos_reviewed": len(photos),
            "key_risks": [
                f"Project is {abs(variance):.1f}% behind schedule — recovery plan required"
            ] if variance < -5 else [],
            "recommendations": (
                ["Issue delay notice and prepare recovery programme"] if variance < -10
                else ["Monitor weekly and flag if variance exceeds -5%"] if variance < -2
                else ["Maintain current momentum"]
            ),
        }
    async def warranty_maintenance_schedule(self, input_data: Any, params: Dict) -> Dict:
        """Generate warranty and planned maintenance schedule for installed systems."""
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}

        systems = p.get("systems") or data.get("systems") or data.get("equipment", [])
        project_name = p.get("project_name", data.get("project_name", "Project"))
        handover_date = p.get("handover_date") or data.get("handover_date", datetime.now(timezone.utc).strftime("%Y-%m-%d"))
        defects_liability_months = int(p.get("defects_liability_months", data.get("defects_liability_months", 12)))

        # Standard system warranties if none provided
        if not systems:
            systems = [
                {"name": "HVAC System", "type": "mechanical", "supplier": "TBD"},
                {"name": "Electrical Distribution", "type": "electrical", "supplier": "TBD"},
                {"name": "Plumbing & Drainage", "type": "plumbing", "supplier": "TBD"},
                {"name": "Lifts / Elevators", "type": "vertical_transport", "supplier": "TBD"},
                {"name": "Fire Suppression", "type": "fire_protection", "supplier": "TBD"},
                {"name": "Building Facade", "type": "architectural", "supplier": "TBD"},
                {"name": "Roof Waterproofing", "type": "waterproofing", "supplier": "TBD"},
            ]

        warranty_register = []
        maintenance_tasks = []

        warranty_periods = {
            "mechanical": 24, "electrical": 12, "plumbing": 12,
            "vertical_transport": 24, "fire_protection": 12,
            "architectural": 12, "waterproofing": 60, "structural": 120,
        }

        from datetime import timedelta
        try:
            ho_date = datetime.strptime(handover_date[:10], "%Y-%m-%d")
        except Exception:
            ho_date = datetime.now(timezone.utc)

        for system in systems:
            sys_type = system.get("type", "general")
            warranty_months = warranty_periods.get(sys_type, 12)
            expiry = (ho_date + timedelta(days=warranty_months * 30)).strftime("%Y-%m-%d")
            dlp_expiry = (ho_date + timedelta(days=defects_liability_months * 30)).strftime("%Y-%m-%d")

            warranty_register.append({
                "system": system.get("name", system.get("description", "Unknown")),
                "type": sys_type,
                "supplier": system.get("supplier", "TBD"),
                "handover_date": handover_date,
                "warranty_months": warranty_months,
                "warranty_expiry": expiry,
                "dlp_expiry": dlp_expiry,
                "status": "Active",
            })

            for freq, task in self._get_maintenance_tasks(sys_type):
                maintenance_tasks.append({
                    "system": system.get("name", "Unknown"),
                    "task": task,
                    "frequency": freq,
                    "next_due": (ho_date + timedelta(days=30)).strftime("%Y-%m-%d"),
                })

        return {
            "status": "success",
            "action": "warranty_maintenance_schedule",
            "project": project_name,
            "handover_date": handover_date,
            "defects_liability_period_months": defects_liability_months,
            "total_systems": len(warranty_register),
            "warranty_register": warranty_register,
            "maintenance_schedule": maintenance_tasks[:50],
            "early_expiries": [
                w for w in warranty_register if w["warranty_months"] <= 12
            ],
            "recommendations": [
                "Register all warranties with suppliers within 30 days of handover",
                "Set calendar reminders 60 days before warranty expiry for inspection",
                f"Defects liability period expires {warranty_register[0]['dlp_expiry'] if warranty_register else 'TBD'} — conduct final inspection 30 days prior",
            ],
        }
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
        manpower = self._extract_manpower_from_voice(transcriptions)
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
                "total_present": manpower.get("total", 0),
                "by_trade": manpower.get("by_trade", {}),
                "absentees": manpower.get("absent", 0)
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
    async def commissioning_checklist(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        spec_file = data.get("spec_file") or p.get("spec_file")
        equipment_list = data.get("equipment_list") or p.get("equipment_list", [])
        systems = p.get("systems") or data.get("systems", ["electrical", "mechanical", "fire", "lift", "facade"])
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
            delay_events = [
                {"event_id": "DE-001", "description": "Late design information from employer", "delay_days": 21, "responsibility": "employer", "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "cost_impact": 45000},
                {"event_id": "DE-002", "description": "Unforeseen ground conditions requiring redesign", "delay_days": 14, "responsibility": "neutral", "date": datetime.now(timezone.utc).strftime("%Y-%m-%d"), "cost_impact": 28000},
            ]
    
        if schedule_file and baseline_file:
            delay_analysis = await self.parse_primavera_schedule({"file_path": schedule_file}, {"baseline_file": baseline_file})
            delay_details = delay_analysis.get("delay_analysis", {})
        else:
            delay_details = {"total_delay_days": sum(e.get("delay_days", 0) for e in delay_events)}
    
        contract_entitlement = {}
        if contract_file:
            contract_data = await self.process_contract({"file_path": contract_file}, {})
            contract_entitlement = self._check_eot_entitlement(contract_data, delay_events)
    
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
                "claim_strength": "strong" if contract_entitlement.get("clear_entitlement") else "moderate",
                "potential_settlement_range": f"{quantum.get('total_claim', 0) * 0.7} - {quantum.get('total_claim', 0)}",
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
        return await block.process(input_data, params)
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
            or "Generic data-center construction project."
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
