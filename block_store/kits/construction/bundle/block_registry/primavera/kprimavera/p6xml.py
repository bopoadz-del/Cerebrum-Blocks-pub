"""Reading a schedule in Primavera's own XML (an ``APIBusinessObjects`` document), whatever version its namespace names."""

from __future__ import annotations

import xml.etree.ElementTree as ET
from datetime import date, datetime
from typing import Any
from xml.parsers import expat

from .models import Refused
from .passes import FORCED, HOLDS, LATE
from .xer import week_of

_DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_LINKS = {"finish to start": "FS", "start to start": "SS", "finish to finish": "FF", "start to finish": "SF"}
_KINDS = {"start milestone": "start_milestone", "finish milestone": "finish_milestone",
          "level of effort": "level_of_effort", "wbs summary": "wbs_summary"}
_LAG_CALENDARS = ("predecessor", "successor", "24hour", "project")
_STATUS = {"not started": "not started", "in progress": "in progress", "completed": "complete"}
KNOWN = (*HOLDS, *FORCED, LATE)
_RESOURCES = {"labor": "labour", "nonlabor": "equipment", "material": "material"}


def _name(element: ET.Element) -> str:
    return element.tag.rsplit("}", 1)[-1]


def _all(element: ET.Element, name: str) -> list[ET.Element]:
    return [child for child in element if _name(child) == name]


def _text(element: ET.Element, *names: str) -> str:
    """The text of the first of these children that holds any."""
    for name in names:
        for child in _all(element, name):
            if (child.text or "").strip():
                return child.text.strip()
    return ""


_FLOATS = ("start", "finish", "smallest")
_CRITICAL = {"critical float": "total float", "longest path": "longest path"}


def _day(notes: list[str], element: ET.Element, *names: str) -> datetime | None:
    """The date and time of the first of these children that holds one; text that is no date is named and left empty."""
    text = _text(element, *names)
    try:
        return datetime.fromisoformat(text[:16] if len(text) > 10 else text) if text else None
    except ValueError:
        notes.append(f"not a date, and left empty: {names[0]} {text!r}")
        return None


def _shifts(entry: ET.Element) -> list[tuple[int, int]]:
    """A day's ``WorkTime`` entries, in minutes of the day. P6 writes a shift's last minute (11:59), not its end."""
    found = []
    for shift in _all(entry, "WorkTime"):
        start, finish = _text(shift, "Start"), _text(shift, "Finish")
        if not (start and finish):
            continue
        first, last = (int(t.split(":")[0]) * 60 + int(t.split(":")[1]) for t in (start, finish))
        last += 1 if last % 5 == 4 else 0
        found.append((first, last if last > first else last + 24 * 60))
    return found


def _options(project: ET.Element) -> dict[str, Any]:
    """How the file asks to be scheduled, in the words ``xer`` uses for the same."""
    given = next(iter(_all(project, "ScheduleOptions")), project)
    yes = lambda name: _text(given, name).lower() in ("1", "true", "y")
    kind = _text(given, "ComputeTotalFloatType")
    path = _text(given, "CriticalActivityPathType") or _text(project, "CriticalActivityPathType")
    return {
        "progress": _text(given, "OutOfSequenceScheduleType").lower(),
        "lag_from": _text(given, "StartToStartLagCalculationType").lower(),
        "float": next((word for word in _FLOATS if kind.lower().startswith(word)), kind),
        "critical_by": _CRITICAL.get(path.lower(), path),
        "critical_float_hours": _text(given, "CriticalActivityFloatThreshold") or _text(project, "CriticalActivityFloatLimit"),
        "open_ends_critical": yes("MakeOpenEndedActivitiesCritical"), "expected_finish": yes("UseExpectedFinishDates"),
        "other_projects_ignored": yes("IgnoreOtherProjectRelationships"),
    }


def _calendar(element: ET.Element, notes: list[str]) -> dict[str, Any]:
    entry = {"id": _text(element, "ObjectId"), "name": _text(element, "Name"), "hours": _text(element, "HoursPerDay"),
             "based_on": _text(element, "BaseCalendarObjectId"), "data": None}
    shifts: dict[int, list[tuple[int, int]]] = {}
    try:
        for week in _all(element, "StandardWorkWeek"):
            for day in _all(week, "StandardWorkHours"):
                shifts[_DAYS.index(_text(day, "DayOfWeek").lower())] = _shifts(day)
        if shifts:
            entry["data"] = week_of(shifts, {
                date.fromisoformat(_text(exception, "Date")[:10]): _shifts(exception)
                for group in _all(element, "HolidayOrExceptions") for exception in _all(group, "HolidayOrException")})
    except (ValueError, IndexError) as exc:
        notes.append(f"the working days of calendar {entry['name'] or entry['id']!r} cannot be read ({exc})")
    return entry


def _no_doctype(*_args: Any) -> None:
    raise Refused("the XML declares a document type; a Primavera export has none, and it is not opened")


def read(data: bytes) -> dict[str, Any]:
    """The document in the plain form ``programme.assemble`` takes."""
    look = expat.ParserCreate()
    look.StartDoctypeDeclHandler = _no_doctype
    try:
        look.Parse(data, True)
        root = ET.fromstring(data)
    except (expat.ExpatError, ET.ParseError, LookupError, ValueError) as exc:
        if isinstance(exc, Refused):
            raise
        raise Refused(f"the XML cannot be read: {exc}") from None
    holders = [e for e in root.iter() if _name(e) == "Project" and _all(e, "Activity")]
    if not holders:
        loose = _all(root, "Activity")
        if not loose:
            raise Refused("no Primavera activities found in the XML: it is not a P6 XML export, or it holds no schedule")
        holders = [root]
    notes: list[str] = []
    baselines = [_text(e, "Id", "Name") for e in root.iter() if _name(e) == "BaselineProject"]
    if baselines:
        notes.append(f"baseline projects in the file were not read: {', '.join(baselines[:10])}")

    out: dict[str, Any] = {"source": "p6xml", "currency": "", "notes": notes, "projects": [], "tasks": [], "links": [],
                           "wbs": [], "assignments": [],
                           "calendars": [_calendar(e, notes) for e in root.iter() if _name(e) == "Calendar"]}
    out["resources"] = [{
        "id": _text(r, "ObjectId"), "code": _text(r, "Id"), "name": _text(r, "Name"), "type": _text(r, "ResourceType"),
        "kind": _RESOURCES.get(_text(r, "ResourceType").replace(" ", "").lower(), ""), "unit": _text(r, "UnitOfMeasureObjectId"),
        "calendar": _text(r, "CalendarObjectId"),
    } for r in root.iter() if _name(r) == "Resource"]
    for p in holders:
        project = _text(p, "ObjectId")
        if p is not root:
            out["projects"].append({
                "id": project, "name": _text(p, "Id", "Name"), "calendar": _text(p, "ActivityDefaultCalendarObjectId"),
                "data_date": _day(notes, p, "DataDate"), "planned_start": _day(notes, p, "PlannedStartDate"),
                "must_finish": _day(notes, p, "MustFinishByDate"), "scheduled_finish": _day(notes, p, "ScheduledFinishDate", "FinishDate"),
                "lag_calendar": next((word for option in _all(p, "ScheduleOptions") for word in _LAG_CALENDARS
                                      if _text(option, "RelationshipLagCalendar").lower().replace(" ", "").startswith(word)), ""),
                "options": _options(p),
            })
        out["wbs"] += [{"id": _text(w, "ObjectId"), "code": _text(w, "Code"), "name": _text(w, "Name"),
                        "parent": _text(w, "ParentObjectId"), "project": project}
                       for w in _all(p, "WBS")]
        costs: dict[str, list[str]] = {}
        for money in [*_all(p, "ResourceAssignment"), *_all(p, "ActivityExpense")]:
            if _text(money, "PlannedCost"):
                costs.setdefault(_text(money, "ActivityObjectId"), []).append(_text(money, "PlannedCost"))
        for a in _all(p, "Activity"):
            kind, status = _text(a, "Type"), _text(a, "Status")
            out["tasks"].append({
                "id": _text(a, "ObjectId"), "code": _text(a, "Id") or _text(a, "ObjectId"), "name": _text(a, "Name"),
                "project": project, "wbs": _text(a, "WBSObjectId"), "calendar": _text(a, "CalendarObjectId"),
                "type": kind, "kind": _KINDS.get(kind.lower(), "task"),
                "status": status, "progress": _STATUS.get(status.lower(), ""),
                "planned": _text(a, "PlannedDuration"), "remaining": _text(a, "RemainingDuration"),
                "float": _text(a, "TotalFloat"), "percent": _text(a, "PhysicalPercentComplete"),
                "free_float": _text(a, "FreeFloat"), "longest": {"1": "Y", "true": "Y", "0": "N", "false": "N"}.get(
                    _text(a, "IsLongestPath").lower(), ""),
                "started": _day(notes, a, "ActualStartDate"), "finished": _day(notes, a, "ActualFinishDate"),
                "early_start": _day(notes, a, "RemainingEarlyStartDate", "StartDate"),
                "early_finish": _day(notes, a, "RemainingEarlyFinishDate", "FinishDate"),
                "target_start": _day(notes, a, "PlannedStartDate"), "target_finish": _day(notes, a, "PlannedFinishDate"),
                "late_start": _day(notes, a, "RemainingLateStartDate", "LateStartDate"),
                "late_finish": _day(notes, a, "RemainingLateFinishDate", "LateFinishDate"),
                "external_start": _day(notes, a, "ExternalEarlyStartDate"), "external_finish": _day(notes, a, "ExternalLateFinishDate"),
                "suspended": _day(notes, a, "SuspendDate"), "resumed": _day(notes, a, "ResumeDate"),
                "expected": _day(notes, a, "ExpectedFinishDate"),
                "constraints": [(_text(a, f"{which}ConstraintType").lower() if _text(a, f"{which}ConstraintType").lower() in KNOWN else None,
                                 _text(a, f"{which}ConstraintType"), _day(notes, a, f"{which}ConstraintDate"))
                                for which in ("Primary", "Secondary") if _text(a, f"{which}ConstraintType")],
                "costs": costs.get(_text(a, "ObjectId"), []),
            })
        for r in _all(p, "Relationship"):
            given = _text(r, "Type")
            out["links"].append({"of": _text(r, "SuccessorActivityObjectId"), "to": _text(r, "PredecessorActivityObjectId"),
                                 "lag": _text(r, "Lag"), "given": given,
                                 "type": _LINKS.get(given.lower()) if given else "FS"})
        out["assignments"] += [{
            "task": _text(r, "ActivityObjectId"), "resource": _text(r, "ResourceObjectId"),
            "planned": _text(r, "PlannedUnits"), "remaining": _text(r, "RemainingUnits"),
            "actual": [_text(r, "ActualUnits")] if _text(r, "ActualUnits") else [],
            "start": _day(notes, r, "PlannedStartDate"), "finish": _day(notes, r, "PlannedFinishDate"),
        } for r in _all(p, "ResourceAssignment")]
    return out
