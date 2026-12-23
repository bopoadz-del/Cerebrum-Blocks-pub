"""Reading a Primavera P6 .xer export: tab-separated tables, each a %T line, a %F line of names and %R rows."""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta
from typing import Any

from .models import Refused

#: The first day of P6's day numbers (they are a spreadsheet's).
_DAY_ZERO = date(1899, 12, 30)
_LINKS = {"PR_FS": "FS", "PR_SS": "SS", "PR_FF": "FF", "PR_SF": "SF"}
_KINDS = {"TT_TASK": "task", "TT_RSRC": "task", "TT_MILE": "start_milestone", "TT_STARTMILE": "start_milestone",
          "TT_FINMILE": "finish_milestone", "TT_LOE": "level_of_effort", "TT_WBS": "wbs_summary"}
_STATUS = {"TK_NOTSTART": "not started", "TK_ACTIVE": "in progress", "TK_COMPLETE": "complete"}
_RESOURCES = {"RT_LABOR": "labour", "RT_EQUIP": "equipment", "RT_MAT": "material"}
_DATES = ("%Y-%m-%d %H:%M", "%Y-%m-%d", "%Y-%m-%d %H:%M:%S", "%d-%b-%y %H:%M", "%d-%b-%y")


def tables(text: str) -> dict[str, list[dict[str, str]]]:
    """Every table of the export by its name, each row as a mapping of its columns."""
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
        elif cells[0] == "%E":
            break
    found.pop("", None)
    return found


def a_day(value: Any) -> date | None:
    """The day in a date cell; None when it is empty or is not a date."""
    text = str(value or "").strip()
    for form in _DATES:
        try:
            return datetime.strptime(text, form).date()
        except ValueError:
            continue
    return None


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


def _minutes(attributes: str) -> int:
    """The minutes of one shift, ``s|08:00|f|12:00``; a shift that ends at or before its start runs past midnight."""
    parts = attributes.split("|")
    given = dict(zip(parts[::2], parts[1::2]))
    start, finish = (int(h) * 60 + int(m) for h, m in (given[k].strip().split(":")[:2] for k in ("s", "f")))
    return finish - start if finish > start else finish - start + 24 * 60


def calendar_data(text: str) -> dict[str, Any]:
    """The working week, holidays and worked days in a calendar's ``clndr_data``.

    ``minutes`` is the minutes worked on each weekday (Monday=0). P6 numbers the days of a week from Sunday=1 and its
    exceptions by day number; an exception with no shift is a day off, one with a shift is worked.
    """
    *root, _end = _node(re.sub(r"[\x00-\x1f\x7f]+", " ", text).strip(), 0, 0)
    parts = {name: children for name, _attributes, children in root[2]}
    if "DaysOfWeek" not in parts:
        raise ValueError("it holds no days of the week")
    minutes = {(int(name) + 5) % 7: sum(_minutes(shift[1]) for shift in shifts)
               for name, _attributes, shifts in parts["DaysOfWeek"] if name in list("1234567")}
    week = sorted(d for d, m in minutes.items() if m > 0)
    off, on = set(), set()
    for _name, attributes, shifts in parts.get("Exceptions", []):
        day = _DAY_ZERO + timedelta(days=int(attributes.split("|")[1]))
        if shifts and day.weekday() not in week:
            on.add(day)
        elif not shifts and day.weekday() in week:
            off.add(day)
    return {"minutes": minutes, "week": week, "holidays": sorted(off), "worked_dates": sorted(on)}


# ---------- the whole export ----------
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

    def day(row: dict[str, str], *fields: str) -> date | None:
        """The date of the first of these cells that is filled; one that is no date is named and left empty."""
        text = next((row[f] for f in fields if (row.get(f) or "").strip()), "")
        found = a_day(text)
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

    options = {r.get("proj_id"): r.get("sched_calendar_on_relationship_lag", "") for r in found.get("SCHEDOPTIONS", [])}
    projects = [{
        "id": r.get("proj_id", ""), "name": r.get("proj_short_name", ""), "calendar": r.get("clndr_id", ""),
        "data_date": day(r, "last_recalc_date"), "planned_start": day(r, "plan_start_date"),
        "must_finish": day(r, "plan_end_date"), "scheduled_finish": day(r, "scd_end_date"),
        "lag_calendar": options.get(r.get("proj_id"), "").lower().removeprefix("rcal_"),
    } for r in found.get("PROJECT", [])]

    costs: dict[str, list[str]] = {}
    for table in ("TASKRSRC", "PROJCOST"):
        for r in found.get(table, []):
            if (r.get("target_cost") or "").strip():
                costs.setdefault(r.get("task_id", ""), []).append(r["target_cost"])
    tasks = [{
        "id": r.get("task_id", ""), "code": r.get("task_code") or r.get("task_id", ""), "name": r.get("task_name", ""),
        "project": r.get("proj_id", ""), "wbs": r.get("wbs_id", ""), "calendar": r.get("clndr_id", ""),
        "type": r.get("task_type", ""), "kind": _KINDS.get(r.get("task_type", "").upper(), "task"),
        "status": r.get("status_code", ""), "progress": _STATUS.get(r.get("status_code", "").upper(), ""),
        "planned": r.get("target_drtn_hr_cnt", ""), "remaining": r.get("remain_drtn_hr_cnt", ""),
        "float": r.get("total_float_hr_cnt", ""), "percent": r.get("phys_complete_pct", ""),
        "started": day(r, "act_start_date"), "finished": day(r, "act_end_date"),
        "early_start": day(r, "early_start_date"), "early_finish": day(r, "early_end_date"),
        "target_start": day(r, "target_start_date"), "target_finish": day(r, "target_end_date"),
        "constraint": r.get("cstr_type", ""), "costs": costs.get(r.get("task_id", ""), []),
    } for r in rows]

    links = []
    for r in found.get("TASKPRED", []):
        given = (r.get("pred_type") or "").strip()
        links.append({"of": r.get("task_id", ""), "to": r.get("pred_task_id", ""), "lag": r.get("lag_hr_cnt", ""),
                      "type": _LINKS.get(given.upper()) if given else "FS", "given": given})
    assignments = [{"task": r.get("task_id", ""), "resource": r.get("rsrc_id", ""),
                    "planned": r.get("target_qty", ""), "remaining": r.get("remain_qty", ""),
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
                       "unit": r.get("unit_id", "")} for r in found.get("RSRC", [])],
        "assignments": assignments,
    }
