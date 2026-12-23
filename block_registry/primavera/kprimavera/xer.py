"""Reading a Primavera P6 .xer export: tab-separated tables, each a %T line, a %F line of names and %R rows."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .models import Refused

#: The first day of P6's day numbers (they are a spreadsheet's).
_DAY_ZERO = date(1899, 12, 30)
_LINKS = {"PR_FS": "FS", "PR_SS": "SS", "PR_FF": "FF", "PR_SF": "SF"}
KINDS = {"TT_TASK": "task", "TT_RSRC": "task", "TT_MILE": "start_milestone", "TT_STARTMILE": "start_milestone",
          "TT_FINMILE": "finish_milestone", "TT_LOE": "level_of_effort", "TT_WBS": "wbs_summary"}
_STATUS = {"TK_NOTSTART": "not started", "TK_ACTIVE": "in progress", "TK_COMPLETE": "complete"}
_RESOURCES = {"RT_LABOR": "labour", "RT_EQUIP": "equipment", "RT_MAT": "material"}
#: What a constraint code asks for, in the words Primavera shows.
_CONSTRAINTS = {
    "CS_MSO": "start on", "CS_MSOA": "start on or after", "CS_MSOB": "start on or before",
    "CS_MEO": "finish on", "CS_MEOA": "finish on or after", "CS_MEOB": "finish on or before",
    "CS_MANDSTART": "mandatory start", "CS_MANDFIN": "mandatory finish", "CS_ALAP": "as late as possible",
}
_FLOATS = {"FT_FF": "finish", "FT_SF": "start"}
_CRITICAL = {"CT_TOTFLOAT": "total float", "CT_DRIVPATH": "longest path"}
_ISO = re.compile(r"\d{4}-\d\d-\d\d( \d\d:\d\d(:\d\d)?)?", re.ASCII)
_DATES = ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%b-%y %H:%M", "%d-%b-%y")


def tables(text: str) -> dict[str, list[dict[str, str]]]:
    """Every table of the export by its name, each row as a mapping of its columns. Primavera ends its file with %E:
    without it the end is missing, and what is left would pass for a shorter schedule."""
    found: dict[str, list[dict[str, str]]] = {}
    name, fields = "", []
    for line in re.split(r"\r\n|\r|\n", text):
        cells = line.split("\t")
        if cells[0] == "%T":
            name, fields = (cells[1].strip() if len(cells) > 1 else ""), []
            found.setdefault(name, [])
        elif cells[0] == "%F":
            fields = [c.strip() for c in cells[1:]]
        elif cells[0] == "%R" and name and fields:
            found[name].append(dict(zip(fields, cells[1:])))
        elif cells[0].strip() == "%E":
            break
    else:
        if any(found.values()):
            raise Refused("the .xer has no end mark (%E): it is cut short, so activities or links of it are missing; export or "
                          "copy it again")
    found.pop("", None)
    return found


def a_moment(value: Any) -> datetime | None:
    """The date and time in a cell; None when it is empty or is not a date."""
    text = str(value or "").strip()
    if not text:
        return None
    if _ISO.fullmatch(text):  # nearly every date of an export; the forms below take many times as long
        try:
            return datetime.fromisoformat(text)
        except ValueError:
            return None
    for form in _DATES:
        try:
            return datetime.strptime(text, form)
        except ValueError:
            continue
    return None


def a_day(value: Any) -> date | None:
    """The day in a date cell; None when it is empty or is not a date."""
    found = a_moment(value)
    return None if found is None else found.date()


# ---------- the calendar's own data ----------
_NODE = re.compile(r"\(\s*\d*\|\|([^()]*)\(([^()]*)\)\s*\(")


def _node(text: str, at: int, depth: int) -> tuple[str, str, list[Any], int]:
    """One ``(0||name(attributes)(children))`` starting at ``at``: its name, attributes, children and end."""
    head = _NODE.match(text, at)
    if head is None or depth > 8:
        raise ValueError(f"unreadable at character {at}")
    children, at = [], head.end()
    while True:
        while at < len(text) and text[at].isspace():
            at += 1
        if text[at:at + 1] != "(":
            break
        *child, at = _node(text, at, depth + 1)
        children.append(child)
    closing = re.compile(r"\)\s*\)").match(text, at)
    if closing is None:
        raise ValueError(f"unreadable at character {at}")
    return head.group(1).strip(), head.group(2), children, closing.end()


def _shift(attributes: str) -> tuple[int, int]:
    """One shift, ``s|08:00|f|12:00``, in minutes of the day; one that ends at or before its start runs past midnight."""
    parts = attributes.split("|")
    given = dict(zip(parts[::2], parts[1::2]))
    start, finish = (int(h) * 60 + int(m) for h, m in (given[k].strip().split(":")[:2] for k in ("s", "f")))
    return start, finish if finish > start else finish + 24 * 60


def calendar_data(text: str) -> dict[str, Any]:
    """The working week, holidays and worked days in a calendar's ``clndr_data``.

    ``shifts`` are the shifts of each weekday (Monday=0) and ``exceptions`` those of each date that is written apart; the
    other entries are read off them. P6 numbers the days of a week from Sunday=1 and its
    exceptions by day number; an exception with no shift is a day off, one with a shift is worked.
    """
    *root, _end = _node(re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip(), 0, 0)
    parts = {name: children for name, _attributes, children in root[2]}
    if "DaysOfWeek" not in parts:
        raise ValueError("it holds no days of the week")
    return week_of({(int(name) + 5) % 7: [_shift(shift[1]) for shift in shifts]
                    for name, _attributes, shifts in parts["DaysOfWeek"] if name in list("1234567")},
                   {_DAY_ZERO + timedelta(days=int(attributes.split("|")[1])): [_shift(shift[1]) for shift in shifts]
                    for _name, attributes, shifts in parts.get("Exceptions", [])})


def week_of(shifts: dict[int, list[tuple[int, int]]], exceptions: dict[date, list[tuple[int, int]]]) -> dict[str, Any]:
    """A calendar out of its shifts, with what is asked of it most: the days worked, the days off, the days worked
    though their weekday is not, and the days with other hours than their weekday."""
    amount = lambda day: sum(end - start for start, end in day)
    minutes = {d: amount(day) for d, day in shifts.items()}
    week = sorted(d for d, m in minutes.items() if m > 0)
    return {
        "shifts": shifts, "exceptions": exceptions, "minutes": minutes, "week": week,
        "holidays": sorted(d for d, day in exceptions.items() if not day and d.weekday() in week),
        "worked_dates": sorted(d for d, day in exceptions.items() if day and d.weekday() not in week),
        "other_hours": {d: amount(day) for d, day in sorted(exceptions.items())
                        if day and d.weekday() in week and amount(day) != minutes[d.weekday()]},
    }


# ---------- the whole export ----------
def _options(project: dict[str, str], given: dict[str, str]) -> dict[str, Any]:
    """How the file asks to be scheduled. What it does not say is empty; a code that is not known stays as it is written."""
    yes = lambda key: given.get(key, "").strip().upper() == "Y"
    told = "sched_retained_logic" in given or "sched_progress_override" in given
    said = lambda known, code: known.get(code.strip().upper(), code.strip())
    return {
        "progress": "" if not told else "progress override" if yes("sched_progress_override") else
        "retained logic" if yes("sched_retained_logic") else "actual dates",
        "lag_from": {"Y": "early start", "N": "actual start"}.get(given.get("sched_lag_early_start_flag", "").strip().upper(), ""),
        "float": said(_FLOATS, given.get("sched_float_type", "")),
        "critical_by": said(_CRITICAL, project.get("critical_path_type", "")),
        "critical_float_hours": project.get("critical_drtn_hr_cnt", ""),
        "open_ends_critical": yes("sched_open_critical_flag"), "expected_finish": yes("sched_use_expect_end_flag"),
        "other_projects_ignored": given.get("sched_outer_depend_type", "").strip().upper() == "SD_NONE",
    }


def read(text: str) -> dict[str, Any]:
    """The export in the plain form ``programme.assemble`` takes. Numbers stay as the file writes them."""
    found = tables(text)
    if not found:
        raise Refused("not a Primavera .xer export: no %T table sections found")
    rows = found.get("TASK") or []
    if not rows:
        raise Refused("no schedule activities (TASK rows) found in the .xer")
    header = text.lstrip("\ufeff").split("\n", 1)[0].rstrip("\r").split("\t")
    currency = header[8].strip() if header[0] == "ERMHDR" and len(header) > 8 else ""
    notes: list[str] = []

    unreadable: list[str] = []

    def day(row: dict[str, str], *fields: str) -> datetime | None:
        """The date and time of the first of these cells that is filled; one that is no date is named and left empty."""
        text = next((row[f] for f in fields if (row.get(f) or "").strip()), "")
        found = a_moment(text)
        if text and found is None:
            unreadable.append(text)
        return found

    calendars = []
    for r in found.get("CALENDAR", []):
        entry = {"id": r.get("clndr_id", ""), "name": r.get("clndr_name", ""), "hours": r.get("day_hr_cnt", ""),
                 "based_on": r.get("base_clndr_id", ""), "data": None}
        if (r.get("clndr_data") or "").strip():
            try:
                entry["data"] = calendar_data(r["clndr_data"])
            except (ValueError, KeyError, IndexError, OverflowError) as exc:
                notes.append(f"the working days of calendar {entry['name'] or entry['id']!r} cannot be read ({exc})")
        calendars.append(entry)

    options = {r.get("proj_id"): r for r in found.get("SCHEDOPTIONS", [])}
    projects = [{
        "id": r.get("proj_id", ""), "name": r.get("proj_short_name", ""), "calendar": r.get("clndr_id", ""),
        "data_date": day(r, "last_recalc_date"), "planned_start": day(r, "plan_start_date"),
        "must_finish": day(r, "plan_end_date"), "scheduled_finish": day(r, "scd_end_date"),
        "lag_calendar": options.get(r.get("proj_id"), {}).get("sched_calendar_on_relationship_lag", "").lower().removeprefix("rcal_"),
        "options": _options(r, options.get(r.get("proj_id"), {})),
    } for r in found.get("PROJECT", [])]

    costs: dict[str, list[str]] = {}
    for table in ("TASKRSRC", "PROJCOST"):
        for r in found.get(table, []):
            if (r.get("target_cost") or "").strip():
                costs.setdefault(r.get("task_id", ""), []).append(r["target_cost"])
    tasks = [{
        "id": r.get("task_id", ""), "code": r.get("task_code") or r.get("task_id", ""), "name": r.get("task_name", ""),
        "project": r.get("proj_id", ""), "wbs": r.get("wbs_id", ""), "calendar": r.get("clndr_id", ""),
        "type": r.get("task_type", ""), "kind": KINDS.get(r.get("task_type", "").upper(), "task"),
        "status": r.get("status_code", ""), "progress": _STATUS.get(r.get("status_code", "").upper(), ""),
        "planned": r.get("target_drtn_hr_cnt", ""), "remaining": r.get("remain_drtn_hr_cnt", ""),
        "float": r.get("total_float_hr_cnt", ""), "percent": r.get("phys_complete_pct", ""),
        "free_float": r.get("free_float_hr_cnt", ""), "longest": r.get("driving_path_flag", "").strip().upper(),
        "started": day(r, "act_start_date"), "finished": day(r, "act_end_date"),
        "early_start": day(r, "early_start_date"), "early_finish": day(r, "early_end_date"),
        "late_start": day(r, "late_start_date"), "late_finish": day(r, "late_end_date"),
        "target_start": day(r, "target_start_date"), "target_finish": day(r, "target_end_date"),
        "external_start": day(r, "external_early_start_date"), "external_finish": day(r, "external_late_end_date"),
        "suspended": day(r, "suspend_date"), "resumed": day(r, "resume_date"), "expected": day(r, "expect_end_date"),
        "constraints": [(_CONSTRAINTS.get(r[code].strip().upper()), r[code].strip(), day(r, at))
                        for code, at in (("cstr_type", "cstr_date"), ("cstr_type2", "cstr_date2")) if (r.get(code) or "").strip()],
        "costs": costs.get(r.get("task_id", ""), []),
    } for r in rows]

    links = []
    for r in found.get("TASKPRED", []):
        given = (r.get("pred_type") or "").strip()
        links.append({"of": r.get("task_id", ""), "to": r.get("pred_task_id", ""), "lag": r.get("lag_hr_cnt", ""),
                      "type": _LINKS.get(given.upper()) if given else "FS", "given": given})
    assignments = [{"task": r.get("task_id", ""), "resource": r.get("rsrc_id", ""),
                    "planned": r.get("target_qty", ""), "remaining": r.get("remain_qty", ""),
                    "actual": [r[k] for k in ("act_reg_qty", "act_ot_qty") if (r.get(k) or "").strip()],
                    "start": day(r, "target_start_date", "act_start_date"),
                    "finish": day(r, "target_end_date", "act_end_date")}
                   for r in found.get("TASKRSRC", [])]
    if unreadable:
        notes.append(f"not dates, and left empty: {', '.join(unreadable[:10])}")
    return {
        "source": "xer", "currency": currency if re.fullmatch(r"[A-Z]{3}", currency) else "", "notes": notes,
        "projects": projects, "calendars": calendars, "tasks": tasks, "links": links,
        "wbs": [{"id": r.get("wbs_id", ""), "code": r.get("wbs_short_name", ""), "name": r.get("wbs_name", ""),
                 "parent": r.get("parent_wbs_id", ""), "project": r.get("proj_id", "")}
                for r in found.get("PROJWBS", [])],
        "resources": [{"id": r.get("rsrc_id", ""), "code": r.get("rsrc_short_name", ""), "name": r.get("rsrc_name", ""),
                       "type": r.get("rsrc_type", ""), "kind": _RESOURCES.get(r.get("rsrc_type", "").upper(), ""),
                       "unit": r.get("unit_id", ""), "calendar": r.get("clndr_id", "")} for r in found.get("RSRC", [])],
        "assignments": assignments,
    }
