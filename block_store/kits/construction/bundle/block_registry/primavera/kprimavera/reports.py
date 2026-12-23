"""What is coming, and what moved: the look-ahead window and a baseline set against an update. Dates only."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime, timedelta
from typing import Any

from .models import Refused
from .xer import a_day


def _date_of(entry: Mapping[str, Any], *keys: str) -> date | None:
    """The first of these keys that holds a date; a date that can be read two ways is not guessed at."""
    for key in keys:
        value = entry.get(key)
        if isinstance(value, datetime):
            return value.date()
        if isinstance(value, date):
            return value
        text = str(value or "").strip()
        found = a_day(text) or a_day(text[:10].replace("/", "-"))
        if found is not None:
            return found
    return None


def _number(entry: Mapping[str, Any], *keys: str) -> float | None:
    for key in keys:
        value = entry.get(key)
        if value is None or value == "" or isinstance(value, bool):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            raise Refused(f"the {key.replace('_', ' ')} of {entry.get('id')!r} is {value!r}, not a number") from None
    return None


def _today() -> date:
    """The clock, in one place, for the caller that says it may be used."""
    return date.today()


def select_look_ahead(activities: list[dict[str, Any]], *, as_of: date | None = None,
                      window_days: int = 21) -> dict[str, Any]:
    """The activities whose dates touch the calendar days from ``as_of``, both ends counted: 21 days from the 1st end
    on the 21st. An activity without a readable date is named under ``without_dates``. Without ``as_of`` the clock's
    date is used and ``as_of_is_today`` says so."""
    if isinstance(window_days, bool) or not isinstance(window_days, int) or window_days < 1:
        raise Refused(f"window_days must be >= 1, a whole number of days; got {window_days!r}")
    first = as_of or _today()
    try:
        last = first + timedelta(days=window_days - 1)
    except OverflowError:
        raise Refused(f"a window of {window_days} days runs past the last date a calendar holds") from None
    chosen, undated = [], []
    for entry in activities or []:
        if not isinstance(entry, Mapping):
            raise Refused(f"an activity is {entry!r}; give a mapping with an id, a start and a finish")
        code = entry.get("code") or entry.get("id") or ""
        start = _date_of(entry, "start", "early_start", "es", "target_start")
        finish = _date_of(entry, "finish", "early_finish", "ef", "target_finish")
        if start is None and finish is None:
            undated.append(code)
            continue
        begin, end = start or finish, finish or start
        if end < begin:
            begin, end = end, begin
        if end < first or begin > last:
            continue
        total_float = _number(entry, "total_float", "total_float_days")
        critical = entry.get("is_critical")
        chosen.append({
            "id": entry.get("id") or code, "code": code, "name": entry.get("name") or "",
            "wbs": entry.get("wbs") or entry.get("wbs_id") or "",
            "start": start.isoformat() if start else None, "finish": finish.isoformat() if finish else None,
            "remaining_duration_days": _number(entry, "remaining_duration", "remaining_duration_days"),
            "total_float_days": total_float,
            "is_critical": bool(critical) if critical is not None else None if total_float is None else total_float <= 0,
            "percent_complete": entry.get("percent_complete"), "status": entry.get("status") or "",
        })
    chosen.sort(key=lambda a: (a["start"] or a["finish"], a["finish"] or a["start"], str(a["id"])))
    return {"as_of": first.isoformat(), "as_of_is_today": as_of is None, "window_days": window_days,
            "window_end": last.isoformat(), "activities": chosen, "count": len(chosen), "without_dates": undated}


def compare_schedules(baseline: list[dict[str, Any]], update: list[dict[str, Any]]) -> dict[str, Any]:
    """What moved between a baseline and an update, activity by activity, by id. Days are calendar days; a later date
    is positive. Each entry holds ``id``, ``name``, ``start``, ``finish`` (dates) and, when known, ``duration`` and
    ``links``."""
    before, after = {a["id"]: a for a in baseline}, {a["id"]: a for a in update}
    shared = [i for i in after if i in before]
    if not shared:
        raise Refused("the baseline and the update share no activity id: they are not two states of one schedule")
    moved, same, undated, nothing = [], 0, [], 0
    for i in shared:
        old, new = before[i], after[i]
        shift = {k: (new[k] - old[k]).days if old.get(k) and new.get(k) else None for k in ("start", "finish")}
        lasts = None if old.get("duration") is None or new.get("duration") is None else new["duration"] - old["duration"]
        if None in shift.values():
            undated.append(i)
        nothing += lasts is None and set(shift.values()) == {None}
        links = {k: sorted(new["links"] - old["links"] if k == "added" else old["links"] - new["links"])
                 for k in ("added", "removed")} if "links" in old and "links" in new else {}
        if not any(shift.values()) and not lasts and not any(links.values()):
            same += None not in shift.values()
            continue
        moved.append({
            "id": i, "name": new.get("name") or old.get("name") or "",
            "baseline_start": _iso(old.get("start")), "update_start": _iso(new.get("start")), "start_moved_days": shift["start"],
            "baseline_finish": _iso(old.get("finish")), "update_finish": _iso(new.get("finish")), "finish_moved_days": shift["finish"],
            "duration_changed_days": lasts, "links_added": links.get("added", []), "links_removed": links.get("removed", []),
        })
    if nothing == len(shared):
        raise Refused("nothing can be compared: the activities the two share hold no dates and no durations")
    moved.sort(key=lambda m: (-(m["finish_moved_days"] or 0), -(m["start_moved_days"] or 0), m["id"]))
    ends = [max((a["finish"] for a in side.values() if a.get("finish")), default=None) for side in (before, after)]
    return {
        "baseline_finish": _iso(ends[0]), "update_finish": _iso(ends[1]),
        "project_finish_moved_days": (ends[1] - ends[0]).days if all(ends) else None,
        "compared": len(shared), "changed": moved, "unchanged_count": same,
        "later": [m["id"] for m in moved if (m["finish_moved_days"] or 0) > 0],
        "earlier": [m["id"] for m in moved if (m["finish_moved_days"] or 0) < 0],
        "added": [{"id": i, "name": after[i].get("name") or ""} for i in after if i not in before],
        "removed": [{"id": i, "name": before[i].get("name") or ""} for i in before if i not in after],
        "dates_missing": undated,
    }


def _iso(day: date | None) -> str | None:
    return day.isoformat() if day else None
