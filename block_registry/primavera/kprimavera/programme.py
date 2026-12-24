"""One schedule out of a file: the project that was asked for, its calendars, activities, links and assigned hours.

Every duration is turned into working days by the hours of the activity's own calendar. What the file does not say is
left empty and named; nothing is filled in.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from difflib import get_close_matches
from fractions import Fraction
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from . import p6xml, xer
from .models import CPMInput, Refused, WorkCalendar, exact, hours_of_a_day, plain
from .week import a_date, declared_week, needs_working_week

#: The kinds an activity of a list may name, by how they may be written.
_KINDS = {**{k.removeprefix("TT_").lower(): v for k, v in xer.KINDS.items()}, **{v: v for v in xer.KINDS.values()},
          "milestone": "finish_milestone", "task_dependent": "task", "resource_dependent": "task"}
#: What an entry of ``activities`` may hold: its own facts, and what this block's answers say of an activity.
KNOWN = {
    "id", "name", "duration", "duration_days", "wbs", "wbs_code", "type", "predecessors", "resources", "manpower", "cost",
    "start", "finish", "status", "started", "finished", "actual_start", "actual_finish", "percent_complete", "calendar",
    "constraints", "hours_per_day", "duration_hours", "remaining_duration", "total_float_days", "man_hours",
    "early_start_day", "early_finish_day", "late_start_day", "late_finish_day", "late_start", "late_finish", "remaining_start",
    "total_float", "total_float_hours", "free_float", "critical", "on_longest_path", "float_in_file",
}
#: An entry that holds one of these is an answer of this block handed back: its start and finish were worked out, not asked for.
ANSWERED = ("early_start_day", "duration_hours")
#: What the status of an activity of a list may be, and what it says. Capitals, "_" and "-" make no difference.
STATUSES = {"not started": "not started", "in progress": "in progress", "complete": "complete", "completed": "complete",
            "tk notstart": "not started", "tk active": "in progress", "tk complete": "complete"}
_LINK = {"id", "predecessor_id", "type", "lag", "lag_days", "lag_hours", "lag_calendar"}
#: These follow the activities they are linked to, or sum the ones under them: they drive no date.
SUMMARIES = ("level_of_effort", "wbs_summary")
_LEFT_OUT = "left out of the network, as they drive no date (level of effort, WBS summary): "
#: What is said of the calendar the file counts lags on, by how its name begins.
_LAG_SAID = {"pred": "lags are counted on the earlier activity's calendar, as the file sets",
             "succ": "lags are counted on the later activity's calendar, as the file sets",
             "proj": "lags are counted on the project's calendar, as the file sets",
             "24ho": "lags are elapsed time in the file, 24 hours a day and every day; they are shown in days of 24 hours"}


def shown(names: list[str], most: int = 10) -> str:
    """Names in a sentence, the first few and how many more."""
    return ", ".join(str(n) for n in names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def hours(value: Any, what: str) -> Any:
    """An hour count as a file writes it; None when the cell is empty."""
    if value is None or not str(value).strip():
        return None
    try:
        return exact(str(value))
    except ValueError:
        raise Refused(f"{what} is {value!r} in the file, not a number of hours") from None


@dataclass
class Programme:
    source: str
    project: dict[str, Any]
    projects: list[dict[str, Any]]
    calendars: dict[str, dict[str, Any]]
    tasks: list[dict[str, Any]]
    wbs: list[dict[str, Any]]
    resources: dict[str, dict[str, Any]]
    assignments: list[dict[str, Any]]
    currency: str
    notes: list[str] = field(default_factory=list)

    # ---------- as the caller sees it ----------
    def activity(self, t: dict[str, Any]) -> dict[str, Any]:
        """One activity as it is answered. It can be handed back as an entry of ``activities``."""
        return {
            "id": t["code"], "name": t["name"], "type": t["kind"], "status": t["progress"] or t["status"],
            "wbs": t["wbs_code"], "calendar": t["calendar"], "hours_per_day": plain(t["hours_per_day"]),
            "duration": plain(t["days"]), "duration_hours": plain(t["hours"]),
            "remaining_duration": plain(t["remaining_days"]), "total_float_days": plain(t["float_days"]),
            "percent_complete": plain(t["percent"]), "start": _iso(t["start"]), "finish": _iso(t["finish"]),
            "started": t["started"] is not None, "finished": t["finished"] is not None,
            "actual_start": _iso(t["started"]), "actual_finish": _iso(t["finished"]),
            "constraints": [{"type": name or given, "date": _iso(at)} for name, given, at in t["constraints"]],
            "predecessors": [{
                "id": link["id"], "type": link["type"], "lag": plain(link["lag"]), "lag_hours": plain(link["lag_hours"]),
                **({"lag_calendar": link["calendar"]} if link["lag_hours"] and link["calendar"] != t["calendar"] else {}),
            } for link in t["links"]],
        }

    def view(self) -> dict[str, Any]:
        by_project = Counter(t["kind"] for t in self.tasks)
        return {
            "source": self.source,
            "project": {**{k: _iso(v) if isinstance(v, date) else v for k, v in self.project.items()
                           if k not in ("lag_calendar", "options")},
                        "schedule_options": {**self.project["options"], "lag_calendar": self.project["lag_calendar"]}},
            "projects_in_file": self.projects,
            "activity_count": len(self.tasks), "activities_by_type": dict(by_project),
            "link_count": sum(len(t["links"]) for t in self.tasks),
            "calendars": [{
                "id": c["id"], "name": c["name"], "hours_per_day": plain(c["hours_per_day"]),
                "work_weekdays": c["data"]["week"] if c["data"] else None,
                "holidays": [d.isoformat() for d in c["data"]["holidays"]] if c["data"] else None,
                "worked_dates": [d.isoformat() for d in c["data"]["worked_dates"]] if c["data"] else None,
                "days_with_other_hours": {d.isoformat(): plain(exact(Fraction(m, 60))) for d, m in c["data"]["other_hours"].items()}
                if c["data"] else None,
            } for c in self.calendars.values()],
            "activities": [self.activity(t) for t in self.tasks], "notes": list(self.notes),
        }

    # ---------- the network ----------
    def network(self) -> tuple[list[dict[str, Any]], list[str]]:
        """The activities the critical path runs over, in the shape ``Activity`` takes, and what was left out."""
        summaries = {t["code"] for t in self.tasks if t["kind"] in SUMMARIES}
        no_days = [t["code"] for t in self.tasks if t["code"] not in summaries and t["days"] is None]
        if no_days:
            raise Refused(f"the working days of {shown(no_days)} are not known: the file gives no duration, or no "
                          "calendar with the hours of a working day; give hours_per_day")
        said, rows = [], []
        if summaries:
            said.append(_LEFT_OUT + shown(sorted(summaries)))
        for t in self.tasks:
            if t["code"] in summaries:
                continue
            links = [link for link in t["links"] if link["id"] not in summaries]
            no_lag = [link["id"] for link in links if link["lag"] is None]
            if no_lag:
                raise Refused(f"the lag from {shown(no_lag)} to {t['code']} is in hours and its calendar gives no hours "
                              "for a working day; give hours_per_day")
            rows.append({"id": t["code"], "name": t["name"], "type": t["kind"], "duration": t["days"], "wbs_code": t["wbs_code"],
                         "predecessors": [{"predecessor_id": x["id"], "type": x["type"], "lag": x["lag"]} for x in links]})
        if not rows:
            raise Refused("the project holds only level-of-effort and WBS summary activities: there is no network")
        return rows, said

    def week(self, given: Mapping[str, Any]) -> tuple[WorkCalendar | None, str]:
        """The working week dates and weeks are counted on, and where it comes from: the caller, else the project's
        default calendar in the file, else the calendar most activities are on."""
        declared = declared_week(given)
        if declared is not None:
            return declared, "the working week you gave"
        name = self.reference()
        calendar = self.calendars.get(name)
        if calendar is None or not calendar["data"] or not calendar["data"]["week"]:
            return None, ""
        data = calendar["data"]
        said = f"calendar {calendar['name'] or name!r} in the file"
        others = sum(1 for t in self.tasks if t["calendar"] and t["calendar"] != name)
        if others:
            said += f"; {others} activities are on other calendars, and each is worked out on its own"
        return WorkCalendar(work_weekdays=data["week"], holidays=data["holidays"], worked_dates=data["worked_dates"]), said

    def reference(self) -> str:
        """The id of the calendar ``week`` takes from the file."""
        used = Counter(t["calendar"] for t in self.tasks if t["calendar"])
        name = self.project.get("calendar") or ""
        return name if name in self.calendars or not used else max(used, key=lambda c: (used[c], c))

    def labour(self) -> tuple[list[dict[str, Any]], list[str]]:
        """The labour hours the file assigns, one row for each, and what is not labour or cannot be placed. On started
        work ``done`` is what was worked so far, where the file says it; the row's hours are then those and what is left."""
        rows, said, unknown, loose, unsaid = [], [], 0, [], []
        placed = {t["code"]: t for t in self.tasks if t["kind"] not in SUMMARIES}
        for a in self.assignments:
            resource = self.resources.get(a["resource"])
            if resource is None or not resource["kind"]:
                unknown += 1
            elif resource["kind"] == "labour":
                what = f"the hours of {resource['name'] or a['resource']!r} on {a['code']}"
                qty, t, done = hours(a["planned"], what), placed.get(a["code"]), None
                if t is not None and (t["started"] or t["finished"]):
                    worked = [hours(part, what) for part in a["actual"]]
                    left = 0 if t["finished"] else hours(a["remaining"], what)
                    if worked and left is not None:
                        done = sum(worked)
                        qty = done + left
                    elif qty:
                        unsaid.append(a["code"])
                if not qty:
                    continue
                if qty < 0:
                    raise Refused(f"the hours of {resource['name'] or a['resource']!r} on {a['code']} are less than zero")
                if a["code"] not in placed:
                    loose.append(f"{a['code']} ({plain(qty)} hours)")
                    continue
                rows.append({"task_code": a["code"], "rsrc_id": a["resource"], "target_qty": qty, "done": done,
                             "trade": resource["name"] or resource["code"] or a["resource"],
                             "hours_per_day": placed[a["code"]]["hours_per_day"]})
        if unknown:
            said.append(f"{unknown} assignments were not counted: the file does not say if the resource is labour")
        if loose:
            said.append(f"labour on activities outside the network was not placed: {shown(loose)}")
        if unsaid:
            said.append(f"the file does not say how many hours were worked so far on {shown(sorted(set(unsaid)))}: the hours "
                        "planned for them are spread from the actual start to the finish")
        if rows:
            said.append("each activity's hours are spread evenly over its working days")
        return rows, said


def _iso(day: date | None) -> str | None:
    """The date, without its time."""
    return None if day is None else _date(day).isoformat()


def _date(at: date | None) -> date | None:
    return at.date() if isinstance(at, datetime) else at


# ---------- out of the file ----------
def _project(raw: dict[str, Any], wanted: Any) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """The project asked for by id or name, or the only one that holds activities."""
    known = {p["id"]: p for p in raw["projects"]}
    if len(known) == 1:  # activities that name no project are of the only one
        for t in raw["tasks"]:
            t["project"] = t["project"] or next(iter(known))
    count = Counter(t["project"] for t in raw["tasks"])
    held = [known.get(i) or {"id": i, "name": "", "calendar": "", "data_date": None, "planned_start": None,
                             "must_finish": None, "scheduled_finish": None, "lag_calendar": "", "options": {}} for i in count]
    listing = [{"id": p["id"], "name": p["name"], "activities": count[p["id"]]} for p in held]
    names = "; ".join(f"{p['name'] or p['id']} (id {p['id']}, {p['activities']} activities)" for p in listing)
    if wanted is None or (isinstance(wanted, str) and not wanted.strip()):
        if len(held) > 1:
            raise Refused(f"the file holds {len(held)} projects; name one as project: {names}")
        return held[0], listing
    if isinstance(wanted, bool) or not isinstance(wanted, (str, int)):
        raise Refused(f"project is {wanted!r}; give a project's id or name")
    text = str(wanted).strip()
    match = [p for p in held if p["id"] == text] or [p for p in held if p["name"] == text]
    if len(match) != 1:
        raise Refused(f"the file holds {'no' if not match else 'more than one'} project {text!r}; it holds: {names}")
    return match[0], listing


def _hours_per_day(calendar: dict[str, Any], notes: list[str]) -> Any:
    """The hours the calendar counts as a day: what it states, else its shift when every worked day has the same."""
    try:
        stated = hours(calendar["hours"], "")
    except Refused:
        notes.append(f"the hours of a day in calendar {calendar['name'] or calendar['id']!r} are not a number: {calendar['hours']!r}")
        stated = None
    worked = {m for m in calendar["data"]["minutes"].values() if m} if calendar["data"] else set()
    shift = exact(Fraction(next(iter(worked)), 60)) if len(worked) == 1 else None
    if stated and 0 < stated <= 24:
        if shift is not None and shift != stated:
            notes.append(f"calendar {calendar['name'] or calendar['id']!r} counts {plain(stated)} hours as a day and works "
                         f"{plain(shift)}; durations use the {plain(stated)} it counts")
        return stated
    return shift


def assemble(raw: dict[str, Any], project: Any = None, hours_per_day: Any = None) -> Programme:
    """The programme of one project. ``hours_per_day`` is used only where the file gives none."""
    notes = list(raw["notes"])
    chosen, listing = _project(raw, project)
    fallback = hours_of_a_day(hours_per_day)
    calendars = {c["id"]: {**c, "hours_per_day": _hours_per_day(c, notes)} for c in raw["calendars"] if c["id"]}
    wbs = [w for w in raw["wbs"] if not w["project"] or not chosen["id"] or w["project"] == chosen["id"]]
    wbs_code = {w["id"]: w["code"] or w["name"] for w in wbs}

    tasks, unreadable, no_hours = [], [], []
    for t in raw["tasks"]:
        if t["project"] != chosen["id"]:
            continue
        code = t["code"]
        if not code.strip():
            raise Refused("an activity in the file has neither a code nor an id")
        per_day = calendars.get(t["calendar"], {}).get("hours_per_day") or fallback
        planned = hours(t["planned"], f"the duration of {code}")
        if planned is None and t["kind"].endswith("milestone"):
            planned = 0
        if planned is not None and planned < 0:
            raise Refused(f"the duration of {code} is less than zero in the file")
        remaining, slack, percent = (_soft(t[k], f"{k} of {code}", unreadable) for k in ("remaining", "float", "percent"))
        if per_day is None and planned:
            no_hours.append(code)
        tasks.append({
            **t, "wbs_code": wbs_code.get(t["wbs"], ""), "hours_per_day": per_day, "hours": planned,
            "days": _in_days(planned, per_day), "remaining_days": _in_days(remaining, per_day),
            "remaining_hours": remaining, "float_hours": slack,
            "float_days": _in_days(slack, per_day), "percent": percent, "links": [],
            "start": _date(t["started"] or t["early_start"] or t["target_start"]),
            "finish": _date(t["finished"] or t["early_finish"] or t["target_finish"]),
        })
    twice = sorted(c for c, n in Counter(t["code"] for t in tasks).items() if n > 1)
    if twice:
        raise Refused(f"the same activity code stands on more than one activity: {shown(twice)}")
    if no_hours:
        notes.append(f"the file gives no hours of a working day for {shown(no_hours)}, so their days are not known: "
                     "give hours_per_day")
    if unreadable:
        notes.append(f"not numbers in the file, and left empty: {shown(unreadable)}")

    by_id = {t["id"]: t for t in tasks}
    outside: Counter[str] = Counter()
    own_calendar = chosen["lag_calendar"]
    lagged = False
    for link in raw["links"]:
        task, before = by_id.get(link["of"]), by_id.get(link["to"])
        if task is None or before is None:
            if task is not None or before is not None:
                outside[(task or before)["code"]] += 1
            continue
        if link["type"] is None:
            raise Refused(f"the link from {before['code']} to {task['code']} is of type {link['given']!r}; "
                          "FS, SS, FF and SF are known")
        lag_hours = hours(link["lag"], f"the lag from {before['code']} to {task['code']}") or 0
        lagged = lagged or bool(lag_hours)
        if own_calendar.startswith("24"):
            counted, per_day = "24 hours", 24
        elif own_calendar.startswith("succ"):
            counted, per_day = task["calendar"], task["hours_per_day"]
        elif own_calendar.startswith("proj"):
            counted, per_day = chosen["calendar"], calendars.get(chosen["calendar"], {}).get("hours_per_day") or fallback
        else:
            counted, per_day = before["calendar"], before["hours_per_day"]
        task["links"].append({"id": before["code"], "type": link["type"], "lag_hours": lag_hours,
                              "lag": _in_days(lag_hours, per_day), "calendar": counted})
    for t in tasks:
        t["linked_outside"] = bool(outside[t["code"]])
    if outside:
        notes.append(f"{sum(outside.values())} links to activities outside this project were not used, at: {shown(sorted(outside))}")
    if lagged:
        notes.append(_LAG_SAID.get(own_calendar[:4], "lags are counted on the earlier activity's calendar: the file does not "
                                   "say which calendar counts them"))
    return Programme(
        source=raw["source"], project=chosen, projects=listing, calendars=calendars, tasks=tasks, wbs=wbs,
        resources={r["id"]: r for r in raw["resources"]},
        assignments=[{**a, "code": by_id[a["task"]]["code"]} for a in raw["assignments"] if a["task"] in by_id],
        currency=raw["currency"], notes=notes)


def _soft(value: Any, what: str, unreadable: list[str]) -> Any:
    try:
        return hours(value, "")
    except Refused:
        unreadable.append(what)
        return None


def _in_days(count: Any, per_day: Any) -> Any:
    """Hours as working days; no hours is no days whatever the calendar."""
    if count is None:
        return None
    if count == 0:
        return 0
    return None if per_day is None else exact(Fraction(count) / Fraction(per_day))


# ---------- opening ----------
def decode(data: bytes) -> str:
    """The text of a .xer export: what its first bytes declare, else UTF-8 when it is that, else Primavera's own
    Windows-1252."""
    for mark, name in ((b"\xef\xbb\xbf", "utf-8-sig"), (b"\xff\xfe", "utf-16"), (b"\xfe\xff", "utf-16")):
        if data.startswith(mark):
            return data.decode(name, errors="replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", errors="replace")


def file_bytes(path: Any) -> bytes:
    if not isinstance(path, (str, Path)) or not str(path).strip():
        raise Refused(f"file_path is {path!r}; give the path of a .xer or P6 .xml file")
    where = Path(path)
    if not where.is_file():
        raise Refused(f"there is no file {str(path)!r}")
    try:
        return where.read_bytes()
    except OSError as exc:
        raise Refused(f"the file {str(path)!r} cannot be read: {exc.strerror or exc}") from None


def open_schedule(content: Any, project: Any = None, hours_per_day: Any = None) -> Programme:
    """A schedule out of the content of a .xer or P6 XML file (text or bytes). Its content says which it is."""
    if not isinstance(content, (str, bytes, bytearray)):
        raise Refused(f"content is {content!r}; give the text or the bytes of a .xer or P6 .xml file")
    if not content.strip():
        raise Refused("the schedule is empty: give the content of a .xer or P6 .xml file")
    data = content.encode("utf-8") if isinstance(content, str) else bytes(content)
    if re.match(rb"(\xef\xbb\xbf)?\s*<", data) or data[:4] in (b"\xff\xfe<\x00", b"\xfe\xff\x00<"):
        if isinstance(content, str):  # text is already decoded: what it declares about its bytes no longer holds
            data = re.sub(rb"^(\xef\xbb\xbf)?\s*<\?xml[^>]*\?>", b"", data)
        raw = p6xml.read(data.lstrip() if data[:1].isspace() else data)
    else:
        raw = xer.read(content if isinstance(content, str) else decode(data))
    return assemble(raw, project, hours_per_day)


# ---------- given as a list ----------
def _links(raw: Any, of: str) -> list[dict[str, Any]]:
    """An activity's predecessors: ids, or mappings with ``id``, ``type`` (FS, SS, FF, SF) and ``lag`` in working days."""
    if raw is None or raw == "":
        return []
    if not isinstance(raw, (list, tuple)):
        raw = [part.strip() for part in raw.split(",")] if isinstance(raw, str) else [raw]
    out = []
    for item in raw:
        link = item if isinstance(item, Mapping) else {"id": item}
        only_known(link, _LINK, f"a predecessor of {of}")
        before = link.get("id", link.get("predecessor_id"))
        if isinstance(before, bool) or not isinstance(before, (str, int)) or not str(before).strip():
            raise Refused(f"a predecessor of {of} is {item!r}; give an id, or id, type and lag")
        kind = str(link.get("type") or "FS").strip().upper()
        if kind not in ("FS", "SS", "FF", "SF"):
            raise Refused(f"the link from {before} to {of} is of type {link.get('type')!r}; FS, SS, FF and SF are known")
        lag = link.get("lag", link.get("lag_days"))
        try:
            out.append({"predecessor_id": str(before).strip(), "type": kind, "lag": exact(lag) if lag is not None else 0,
                        "lag_calendar": link.get("lag_calendar")})
        except ValueError:
            raise Refused(f"the lag from {before} to {of} is {lag!r}, not a number of working days") from None
    return out


def only_known(entry: Mapping[str, Any], known: set[str], whose: str) -> None:
    """Refuse a field that is not known: left out in silence it would take its link or its days with it."""
    strange = sorted(str(k) for k in entry if k not in known)
    if strange:
        like = get_close_matches(strange[0], sorted(known), 1, 0.6)
        raise Refused(f"{whose} gives {strange[0]!r}, which is not known here" + (f"; did you mean {like[0]!r}?" if like else "")
                      + f" It may give: {', '.join(sorted(known))}")


def _crew(entry: Mapping[str, Any], of: str) -> list[dict[str, Any]]:
    """The people on an activity: ``resources`` as trades with a count, or ``manpower`` as one number."""
    rows, heads = entry.get("resources"), entry.get("manpower")
    if rows in (None, []) and heads is None:
        return []
    if rows and heads is not None:
        raise Refused(f"{of} gives both resources and manpower; give its people once")
    if heads is not None:
        rows = [{"trade": "people", "count": heads}]
    if not isinstance(rows, (list, tuple)) or not all(isinstance(r, Mapping) for r in rows):
        raise Refused(f"the resources of {of} are {rows!r}; give a list of trade and count")
    out = []
    for r in rows:
        only_known(r, {"trade", "count"}, f"the people on {of}")
        try:
            count = exact(r.get("count"))
        except ValueError:
            count = -1
        if count < 0 or not str(r.get("trade") or "").strip():
            raise Refused(f"the people on {of} are {dict(r)!r}; give a trade and a count of zero or more")
        out.append({"trade": str(r["trade"]).strip(), "count": float(count)})
    return out


def given_activities(activities: Any) -> list[dict[str, Any]]:
    """A caller's own list, checked: ids once each, durations in working days, links, people, dates and cost."""
    if not isinstance(activities, (list, tuple)) or not activities:
        raise Refused("activities is empty: give a list of activities, each with an id and a duration in working days")
    out, seen = [], set()
    for n, entry in enumerate(activities, start=1):
        if not isinstance(entry, Mapping):
            raise Refused(f"activity {n} is {entry!r}; give a mapping with an id and a duration")
        code = entry.get("id")
        if isinstance(code, bool) or not isinstance(code, (str, int)) or not str(code).strip():
            raise Refused(f"activity {n} has no id")
        code = str(code).strip()
        if code in seen:
            raise Refused(f"the id {code} stands on more than one activity")
        seen.add(code)
        only_known(entry, KNOWN, code)
        days = entry.get("duration", entry.get("duration_days"))
        if days is not None:
            try:
                days = exact(days)
            except ValueError:
                days = -1
            if days < 0:
                raise Refused(f"the duration of {code} is {entry.get('duration', entry.get('duration_days'))!r}; give a "
                              "number of working days, zero or more")
        slack, progress = entry.get("total_float_days"), _progress(entry, days, code)
        out.append({
            "id": code, "name": a_text(entry.get("name"), f"the name of {code}"), "duration": days,
            "wbs_code": a_text(entry.get("wbs", entry.get("wbs_code")), f"the wbs of {code}"), "type": _kind(entry.get("type"), code),
            "progress": progress, "constrained": bool(entry.get("constraints")), "answered": any(k in entry for k in ANSWERED), "calendar": a_text(entry.get("calendar"), f"the calendar of {code}"),
            "predecessors": _links(entry.get("predecessors"), code), "resources": _crew(entry, code),
            "cost": money(entry.get("cost"), code), "total_float_days": slack if isinstance(slack, (int, float)) else None,
            "start": a_date(entry["start"], f"the start of {code}") if entry.get("start") not in (None, "") else None,
            "finish": a_date(entry["finish"], f"the finish of {code}") if entry.get("finish") not in (None, "") else None,
        })
    return out


def _kind(given: Any, code: str) -> str:
    """The kind of an activity of a list, in this block's words; an ordinary one when none is given."""
    text = a_text(given, f"the type of {code}")
    kind = _KINDS.get(re.sub(r"[\s-]+", "_", text.lower()).removeprefix("tt_")) if text else "task"
    if kind is None:
        raise Refused(f"the type of {code} is {given!r}; it is one of {', '.join(sorted(set(xer.KINDS.values())))}, or is left out")
    return kind


def _progress(entry: Mapping[str, Any], days: Any, code: str) -> str:
    """How far an activity of a list is: not started, in progress or complete. Whatever says that work has begun counts,
    and what cannot be read is refused by its name: left out in silence, it would be worked out as if nothing had begun."""
    left, text = entry.get("remaining_duration"), a_text(entry.get("status"), f"the status of {code}")
    try:
        same = left is None or days is None or plain(exact(left)) == plain(days)
    except ValueError:
        raise Refused(f"the remaining duration of {code} is {left!r}; give a number of working days") from None
    status = STATUSES.get(re.sub(r"[\s_-]+", " ", text.lower()).strip()) if text else ""
    if status is None:
        raise Refused(f"the status of {code} is {entry['status']!r}; it is one of not started, in progress, complete, or is left out")
    percent, given = 0, entry.get("percent_complete")
    if given not in (None, "") or given is False:
        try:
            percent = exact(given.strip().removesuffix("%") if isinstance(given, str) else given)
        except ValueError:
            percent = -1
        if not 0 <= percent <= 100:
            raise Refused(f"the percent complete of {code} is {given!r}; give a number from 0 to 100")
    said = {}
    for key in ("started", "finished"):
        if entry.get(key) not in (None, "", True, False):
            raise Refused(f"{key} on {code} is {entry[key]!r}; give true or false")
        said[key] = bool(entry.get(key))
    for key, name in (("actual_start", "started"), ("actual_finish", "finished")):
        if entry.get(key) not in (None, ""):
            a_date(entry[key], f"the {key.replace('_', ' ')} of {code}")
            said[name] = True
    if status == "complete" or said["finished"] or percent == 100:
        return "complete"
    return "in progress" if status == "in progress" or said["started"] or percent or not same else "not started"


def plain_network(rows: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], list[str]]:
    """The activities of a list that make a network, and what was left out. A list counts plain working days of one
    week: with progress, date constraints or several calendars in it, its critical path would be a wrong one."""
    file = "give the file itself (file_path or content): its data date, calendars and constraints are applied"
    summaries = {r["id"] for r in rows if r["type"] in SUMMARIES}
    kept = [r for r in rows if r["id"] not in summaries]
    if not kept:
        raise Refused("the list holds only level-of-effort and WBS summary activities: there is no network")
    begun, held = [r["id"] for r in kept if r["progress"] != "not started"], [r["id"] for r in kept if r["constrained"]]
    if begun:
        raise Refused(f"work has started or finished on {shown(begun)}: the critical path runs over what remains from the data "
                      f"date, which a list does not hold; {file}. Or give a list of what remains: the finished activities left out, the days "
                      "left as the duration of the started ones, and the data date as project_start")
    if held:
        raise Refused(f"date constraints stand on {shown(held)}, and a list of working days cannot place them; {file}")
    for key in ("start", "finish"):
        dated = [r["id"] for r in kept if r[key] and not r["answered"]]
        if dated:
            raise Refused(f"{key} is given on {shown(dated)}: here the days and the links of a list place its activities and no date does, "
                          f"so leave {key} out; look_ahead and compare read it. Where a date must be kept, {file}")
    calendars = {r["calendar"] for r in kept if r["calendar"]}
    if len(calendars) > 1:
        raise Refused(f"the activities are on {len(calendars)} calendars, whose days are not the same days: the critical path "
                      f"can be wrong; {file}")
    apart = [r["id"] for r in kept if any(x["lag_calendar"] and x["predecessor_id"] not in summaries for x in r["predecessors"])]
    if apart:
        raise Refused(f"the lags of {shown(apart)} are counted on another calendar than the activities; {file}")
    said = [_LEFT_OUT + shown(sorted(summaries))] if summaries else []
    again = [r["id"] for r in kept if r["start"] or r["finish"]]
    if again:
        said.append(f"the start and finish on {shown(again)} are those of an earlier answer: they were not used, and are worked out anew "
                    "from the days and the links")
    return [{**r, "predecessors": [{k: v for k, v in x.items() if k != "lag_calendar"} for x in r["predecessors"]
                                   if x["predecessor_id"] not in summaries]} for r in kept], said


def a_text(value: Any, what: str) -> str:
    """A name or a title; a number is one as it is written."""
    if value is None:
        return ""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise Refused(f"{what} is {value!r}; give text")
    return str(value).strip()


def money(value: Any, of: str) -> Decimal | None:
    """An amount exactly as written; None when none is given."""
    if value is None or value == "":
        return None
    try:
        amount = Decimal(str(value).strip()) if not isinstance(value, bool) else Decimal("nan")
    except InvalidOperation:
        amount = Decimal("nan")
    if not amount.is_finite() or amount < 0 or amount.adjusted() > 15:
        raise Refused(f"the cost of {of} is {value!r}; give an amount of zero or more")
    return amount


def network_input(rows: list[dict[str, Any]], start: date | None, week: WorkCalendar | None,
                  band: float | None) -> CPMInput:
    """The kernel's input. An activity without a duration is refused by its id."""
    missing = [r["id"] for r in rows if r["duration"] is None]
    if missing:
        raise Refused(f"no duration is given for {shown(missing)}")
    if start is not None and week is None:
        raise Refused(needs_working_week("calendar dates from the project start"))
    keys = ("id", "name", "type", "duration", "predecessors", "wbs_code", "resources")
    try:
        return CPMInput(activities=[{k: r[k] for k in keys if k in r} for r in rows], project_start=start, calendar=week,
                        near_critical_band_days=band)
    except ValidationError as exc:
        why = "; ".join(str(e["msg"]).removeprefix("Value error, ") for e in exc.errors()[:5])
        raise Refused(f"the network cannot be read: {why}") from None
