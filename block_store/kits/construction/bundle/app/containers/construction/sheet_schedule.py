"""A programme in a plain sheet (.xlsx), and which rows of two programmes are the same activity.

What a sheet does not say is None and is named in ``notes``: a unit, a date, a percentage and a number of an activity
are read, never supposed. Two programmes are compared only by what tells their rows apart.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from datetime import date, datetime, timedelta
from typing import Any, Dict, Iterable, List, NamedTuple, Optional, Tuple

HEADER_ROWS = 10  # a header stands in one of the first rows

_JOINED = {"startdate": "start date", "enddate": "end date", "finishdate": "finish date", "taskname": "task name", "taskid": "task id",
           "activityname": "activity name", "activityid": "activity id", "wbscode": "wbs code", "wbsid": "wbs id", "percentcomplete": "percent complete"}
_UNITS = {**dict.fromkeys(("d", "dy", "dys", "day", "days"), "days"), **dict.fromkeys(("w", "wk", "wks", "week", "weeks"), "weeks"),
          **dict.fromkeys(("h", "hr", "hrs", "hour", "hours"), "hours"), **dict.fromkeys(("mo", "mon", "mons", "month", "months"), "months"),
          **dict.fromkeys(("ed", "eday", "edays"), "elapsed days"), **dict.fromkeys(("ew", "ewk", "ewks", "eweek", "eweeks"), "elapsed weeks"),
          **dict.fromkeys(("eh", "ehr", "ehrs", "ehour", "ehours"), "elapsed hours")}
#: A column of another plan than the one the sheet is about.
_OTHER_PLAN = {"baseline", "bl", "variance", "late", "constraint", "remaining"}


def _words(value: Any) -> List[str]:
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", str(value if value is not None else "")).lower().replace("_", " ")
    found = re.findall(r"[a-z]+|[0-9]+|[%#]", text)
    return " ".join(_JOINED.get(w, w) for w in found).split()


def _column(words: List[str]) -> Optional[Tuple[str, int]]:
    """Which field a header names, and how plainly: the lowest number wins where two columns name one field."""
    has, text = set(words), " ".join(words)
    if not has:
        return None
    if has & {"predecessor", "predecessors", "pred", "preds", "dependencies", "dependency"}:
        return "predecessors", 0
    if has & {"successor", "successors", "resource", "resources", "calendar", "parent"}:
        return None
    if "wbs" in has and "name" not in has:
        return "wbs", 0
    if has & {"%", "pct", "percent", "progress"} and has & {"complete", "completion", "completed", "progress", "done"}:
        return "progress", 0
    if "status" in has:
        return "status", 0
    if has & {"id", "code"} and (has & {"activity", "task", "unique"} or text in ("id", "code")):
        return "id", 0 if text in ("activity id", "task code", "activity code", "unique id") else 1
    if has & {"duration", "dur", "drtn"}:
        return ("duration", 2 if has & {"actual", "completion"} else 0) if not has & _OTHER_PLAN else None
    for field, names in (("finish", {"finish", "end"}), ("start", {"start"})):
        if has & names and not has & {"slack", "float", "type"}:
            if has & _OTHER_PLAN:
                return None
            return field, 0 if has <= names | {"date"} else 2 if "actual" in has else 1
    if has & {"no", "number", "#"} and has & {"activity", "task"}:
        return "id", 2
    if has & {"name", "description", "activity", "task"}:
        if has & {"type", "mode", "manager", "notes", "no", "number", "#", "cost", "id", "code"}:
            return None
        return "name", 3 if "wbs" in has else 0 if "name" in has else 1
    return None


def header(row: Iterable[Any]) -> Optional[Dict[str, int]]:
    """Field -> column when this row is the header of a programme: a name, and a duration or a date."""
    best: Dict[str, Tuple[int, int]] = {}
    for index, value in enumerate(row):
        named = _column(_words(value)) if isinstance(value, str) else None
        if named and (named[0] not in best or named[1] < best[named[0]][0]):
            best[named[0]] = (named[1], index)
    if "name" not in best or not best.keys() & {"duration", "start", "finish"}:
        return None
    return {field: index for field, (_, index) in best.items()}


def _number(text: str) -> Optional[float]:
    text = text.strip()
    if re.fullmatch(r"[0-9]{1,3}(,[0-9]{3})+(\.[0-9]+)?", text):
        text = text.replace(",", "")
    text = text.replace(",", ".")
    return float(text) if re.fullmatch(r"[0-9]+(\.[0-9]*)?|\.[0-9]+", text) else None


def _plain_number(value: Any) -> Optional[float]:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) else None


def _tidy(value: Optional[float]) -> Any:
    if value is None:
        return None
    value = round(value, 6)
    return int(value) if value == int(value) else value


def _label(value: Any) -> str:
    """A number or a code as it reads: 1010, not 1010.0."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    return "" if value is None else str(value).strip()


def _unit(words: Iterable[str]) -> Optional[str]:
    return next((_UNITS[w] for w in words if w in _UNITS), None)


def duration(value: Any, number_format: str, stated: Optional[str]) -> Tuple[Optional[float], Optional[str]]:
    """(how many, of what). The cell's own unit counts before the column's; without either the unit is None."""
    if isinstance(value, timedelta):
        hours = value.total_seconds() / 3600
        return (hours, "hours") if hours >= 0 else (None, None)
    number = _plain_number(value)
    if number is not None:
        shown = _unit(_words(" ".join(re.findall(r'"([^"]*)"', number_format or ""))))
        return (number, shown or stated) if number >= 0 else (None, None)
    found = re.fullmatch(r"([0-9.,]+)\s*([A-Za-z]*)\.?\s*\??", value.strip()) if isinstance(value, str) else None
    number = _number(found[1]) if found else None
    if number is None or found[2] and found[2].lower() not in _UNITS:
        return None, None
    return number, _UNITS[found[2].lower()] if found[2] else stated


class _Percent(NamedTuple):
    value: Optional[float]
    unsure: bool = False  # a plain figure of 1 or less: a share, or a very small percentage


def percent(value: Any, number_format: str) -> _Percent:
    """A percentage as the sheet shows it: a cell that shows 50% holds 0.5."""
    number = _plain_number(value)
    if number is not None:
        if "%" in re.sub(r'"[^"]*"|\\.', "", number_format or ""):
            return _Percent(number * 100)
        return _Percent(number, 0 < number <= 1)
    if isinstance(value, str) and (found := re.fullmatch(r"([0-9.,]+)\s*(%?)", value.strip())):
        number = _number(found[1])
        return _Percent(number, not found[2] and number is not None and 0 < number <= 1)
    return _Percent(None)


_SLASHED = re.compile(r"([0-9]{1,2})[/.-]([0-9]{1,2})[/.-]([0-9]{4}|[0-9]{2})(?:\s+([0-9]{1,2}:[0-9]{2}(?::[0-9]{2})?))?")
_NAMED = ("%d-%b-%y", "%d-%b-%Y", "%d %b %Y", "%d %b %y", "%d %B %Y", "%d-%B-%Y", "%b %d, %Y", "%B %d, %Y")


def day(value: Any, month_first: Optional[bool] = False) -> Optional[datetime]:
    """The date a cell holds, or None. ``month_first`` None: a date that reads both ways is not read at all."""
    if isinstance(value, datetime):
        return value
    if isinstance(value, date):
        return datetime(value.year, value.month, value.day)
    if not isinstance(value, str):
        return None
    text = re.sub(r"\s*(?:\*|\bA)$", "", value.strip())  # P6 marks an actual date with A and a constrained one with *
    text = re.sub(r"^(?:mon|tue|wed|thu|fri|sat|sun)[a-z]*\.?,?\s+", "", text, flags=re.IGNORECASE)
    try:
        return datetime.fromisoformat(text.replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        pass
    if found := _SLASHED.fullmatch(text):
        first, second, year = int(found[1]), int(found[2]), int(found[3])
        if month_first is None and first != second and first <= 12 and second <= 12:
            return None
        swapped = second > 12 or (bool(month_first) and first <= 12)
        month, of_month = (first, second) if swapped else (second, first)
        try:
            return datetime.fromisoformat(f"{year + 2000 if year < 100 else year:04d}-{month:02d}-{of_month:02d}T{(found[4] or '00:00').zfill(5)}")
        except ValueError:
            return None
    if found := re.fullmatch(r"([0-9]{4})/([0-9]{1,2})/([0-9]{1,2})", text):
        try:
            return datetime(int(found[1]), int(found[2]), int(found[3]))
        except ValueError:
            return None
    for form in _NAMED:
        try:
            return datetime.strptime(text, form)
        except ValueError:
            continue
    return None


def _month_first(texts: List[str], notes: List[str]) -> Optional[bool]:
    """How this sheet writes 01/02/2030, by the dates in it that can only be read one way."""
    slashed = [(int(m[1]), int(m[2]), t) for t in texts if (m := _SLASHED.fullmatch(re.sub(r"\s*(?:\*|\bA)$", "", t.strip())))]
    day_first = any(a > 12 for a, _, _ in slashed)
    month_first = any(b > 12 for _, b, _ in slashed)
    both_ways = [t for a, b, t in slashed if a <= 12 and b <= 12 and a != b]
    if day_first and month_first:
        if both_ways:
            notes.append(f"the sheet writes dates with the day first and with the month first, so {len(both_ways)} of them, such as {both_ways[0]!r}, are not read")
        return None
    if both_ways and not month_first and not day_first:
        notes.append(f"dates such as {both_ways[0]!r} are read with the day first; nothing in the sheet says which it is")
    return month_first


def _days_of(value: Optional[float], unit: Optional[str], hours_per_day: Optional[float], days_per_week: Optional[int]) -> Optional[float]:
    if value is None or unit in (None, "days"):
        return value
    if value == 0:
        return 0.0
    if unit == "hours" and hours_per_day:
        return value / hours_per_day
    if unit == "weeks" and days_per_week:
        return value * days_per_week
    return None


def read_rows(sheet: Any, first_row: int, columns: Dict[str, int], headings: Tuple[Any, ...], hours_per_day: Optional[float] = None,
              days_per_week: Optional[int] = None) -> Tuple[List[Dict[str, Any]], List[str]]:
    """The activities below the header, and what has to be said of them."""
    notes: List[str] = []
    rows, nameless = [], []
    for number, cells in enumerate(sheet.iter_rows(min_row=first_row), start=first_row):
        got = {field: cells[i] for field, i in columns.items() if i < len(cells)}
        name = getattr(got.get("name"), "value", None)
        if name is None or not str(name).strip():
            held = {f: getattr(got.get(f), "value", None) for f in ("id", "start", "finish", "duration")}
            if any(held[f] is not None and str(held[f]).strip() for f in ("start", "finish", "duration")):
                said = (f"{f} {v:%Y-%m-%d}" if isinstance(v, (datetime, date)) else f"{f} {str(v)[:40]}" for f, v in held.items() if v is not None and str(v).strip())
                nameless.append(f"row {number} ({', '.join(said)})")
            continue
        if header([c.value for c in cells]) is not None:  # P6 writes its header twice
            continue
        rows.append((number, {f: getattr(c, "value", None) for f, c in got.items()}, {f: getattr(c, "number_format", "") or "" for f, c in got.items()}))

    if nameless:
        notes.append(f"{len(nameless)} {'row holds' if len(nameless) == 1 else 'rows hold'} dates or a duration and no name, and {'is' if len(nameless) == 1 else 'are'} not among the activities: {'; '.join(nameless[:20])}"
                     + (f"; and {len(nameless) - 20} more" if len(nameless) > 20 else ""))
    month_first = _month_first([v[f] for _, v, _ in rows for f in ("start", "finish") if isinstance(v.get(f), str)], notes)
    stated = _unit(w for w in _words(headings[columns["duration"]]) if w not in ("duration", "dur")) if "duration" in columns else None
    shares = [percent(v.get("progress"), f.get("progress", "")) for _, v, f in rows]
    points = any(p.value is not None and p.value > 1 for p in shares)  # a column of 25, 50 and 1 is in percent
    numbers = Counter(_label(v.get("wbs")) for _, v, _ in rows)

    activities: List[Dict[str, Any]] = []
    unread: Dict[str, List[str]] = {}
    untold: Counter = Counter()
    for (number, values, formats), share in zip(rows, shares):
        dates = {}
        for field in ("start", "finish"):
            found = day(values.get(field), month_first)
            if found is None and values.get(field) not in (None, ""):
                unread.setdefault(field, []).append(f"row {number}: {str(values[field])[:40]!r}")
            dates[field] = found.isoformat() if found else None
        given, unit = duration(values.get("duration"), formats.get("duration", ""), stated)
        if given is None and values.get("duration") not in (None, ""):
            unread.setdefault("duration", []).append(f"row {number}: {str(values['duration'])[:40]!r}")
        days = _days_of(given, unit, hours_per_day, days_per_week)
        if given is not None:
            untold[unit if days is None else "none" if unit is None else ""] += 1
        done = share.value
        if done is not None and (share.unsure and not points or done > 100):
            unread.setdefault("progress", []).append(f"row {number}: {str(values['progress'])[:40]!r}")
            done = None
        code, wbs = _label(values.get("id")), _label(values.get("wbs"))
        kind = "id" if code else "wbs" if wbs and numbers[wbs] == 1 else "row"
        identity = code or (wbs if kind == "wbs" else f"row {number}")
        said = _label(values.get("predecessors"))
        activities.append({
            "id": identity, "id_from": kind, "row": number, "task_id": identity, "task_code": code or wbs,
            "task_name": str(values["name"]).strip(), "name": str(values["name"]).strip(),
            "duration": _tidy(days), "duration_given": _tidy(given), "duration_unit": unit,
            "target_start_date": dates["start"], "target_end_date": dates["finish"],
            "start": dates["start"] or "", "finish": dates["finish"] or "",
            "percent_complete": _tidy(done), "status": _label(values.get("status")) or None,
            "total_float": None, "free_float": None,  # a sheet of rows states no float; 0 would call every row critical
            "wbs": wbs, "predecessors": [p.strip() for p in re.split(r"[,;]", said) if p.strip()], "successors": [],
        })

    total = len(activities)
    for field, column in (("start", "start date"), ("finish", "finish date"), ("duration", "duration"), ("progress", "percentage")):
        bad = unread.get(field, [])
        if field not in columns:
            if field != "progress":
                notes.append(f"the sheet has no column with a {column}")
            continue
        if bad:
            why = " (a share or a percentage: the cell does not say)" if field == "progress" else ""
            notes.append(f"{len(bad)} of {total} rows hold a {column} that cannot be read{why}, such as {bad[0]}")
        empty = sum(v.get(field) in (None, "") for _, v, _ in rows)
        if empty and field != "progress":
            notes.append(f"{empty} of {total} rows hold no {column}")
    if untold.pop("none", 0):
        notes.append("the sheet does not say the unit of its durations; they are taken as days")
    untold.pop("", None)
    for unit, count in untold.items():
        ask = {"hours": "; give hours_per_day", "weeks": "; give work_weekdays, the days that are worked"}.get(str(unit), "")
        notes.append(f"{count} durations are in {unit}, and the sheet does not say how many working days that is{ask}: see duration_given and duration_unit")
    twice = [i for i, n in Counter(a["id"] for a in activities if a["id_from"] == "id").items() if n > 1]
    if twice:
        notes.append(f"{len(twice)} activity ids stand on more than one row, such as {twice[0]}")
    return activities, notes


# --- which rows of two programmes are the same activity ---------------------------------------------------------------


class Paired(NamedTuple):
    same: List[Tuple[Dict[str, Any], Dict[str, Any]]]  # (now, before)
    new: List[Dict[str, Any]]
    gone: List[Dict[str, Any]]
    unclear: List[str]
    notes: List[str]
    left: List[Dict[str, Any]]  # each row of either sheet that is not compared, with the reason


def _name(activity: Dict[str, Any]) -> str:
    return " ".join(str(activity.get("name") or "").split()).casefold()


def _once(activities: List[Dict[str, Any]], key: Any) -> Tuple[Dict[Any, Dict[str, Any]], set]:
    """The activities whose key is theirs alone, by key, and the keys that several bear."""
    count = Counter(k for a in activities if (k := key(a)))
    return {k: a for a in activities if (k := key(a)) and count[k] == 1}, {k for k, n in count.items() if n > 1}


def _numbers(ids: List[str]) -> List[Tuple[str, Tuple[int, ...]]]:
    """Each number as its letters and its figures: "A1010" is ("A", (1010,)), "1.2" is ("", (1, 2)); [] when one is none."""
    found = [re.fullmatch(r"([A-Za-z\-_ ]*)([0-9]+(?:\.[0-9]+)*)", i) for i in ids]
    return [(m[1], tuple(int(n) for n in m[2].split("."))) for m in found if m] if ids and all(found) else []


def _runs(ids: List[str]) -> bool:
    """Whether the numbers run on without a gap, each one step behind another: such a number can be the row's place, given anew
    when a row goes or comes. A gap shows that a number stays with its row."""
    numbers = sorted(set(_numbers(ids)))
    if not numbers:
        return False
    if all(len(n) == 1 for _, n in numbers):
        steps = {b[1][0] - a[1][0] for a, b in zip(numbers, numbers[1:]) if a[0] == b[0]}
        return len(steps) <= 1
    held = set(numbers)
    return all(n[-1] <= 1 or (letters, (*n[:-1], n[-1] - 1)) in held for letters, n in numbers)


def _is_place(now: List[str], before: List[str]) -> bool:
    """Whether a number tells the row's place and not the activity, as far as the two sheets show it: a plain count 1, 2, 3, or
    numbers that run on in both sheets and are not the same ones."""
    if not now or not before:
        return False
    count = all(i.isdigit() for i in (*now, *before)) and all([int(i) for i in ids] == list(range(int(ids[0]), int(ids[0]) + len(ids))) for ids in (now, before))
    return count or (set(now) != set(before) and _runs(now) and _runs(before))


def pair(now: List[Dict[str, Any]], before: List[Dict[str, Any]]) -> Paired:
    """The same activity in both programmes, by what tells it apart in each.

    Primavera's own codes are the activities' names for good. The number in a plain sheet may only be the row's place: one
    row less moves every number after it. So a number is followed only while it is each row's own and stays the same thing.
    It is not where it stands beside another activity's name in the other sheet, where it is a row's place and several rows
    bear one name, or where the WBS beside it disagrees. Then the names decide. A name that several rows bear is told apart
    by its WBS number, while that one stays; or it is unclear, and such rows are named and not compared.
    """
    notes: List[str] = []
    sheet = any("id_from" in a for a in (*now, *before))
    kinds = [{a.get("id_from", "id") for a in side} - {"row"} for side in (now, before)]
    by_number = kinds[0] == kinds[1] and len(kinds[0]) == 1

    def number(a: Dict[str, Any]) -> Any:
        return a.get("id") if by_number and a.get("id_from") != "row" else None

    ids_now, twice_now = _once(now, number)
    ids_before, twice_before = _once(before, number)
    twins = {n for side in (now, before) for n, times in Counter(_name(a) for a in side).items() if n and times > 1}
    if sheet and by_number:
        in_order = [[str(a["id"]) for a in sorted((a for a in side if number(a) is not None), key=lambda a: a.get("row") or 0)] for side in (now, before)]
        names_now, names_before = ({_name(a) for a in side} for side in (now, before))
        both = ids_now.keys() & ids_before.keys()
        moved = [i for i in both if _name(ids_now[i]) != _name(ids_before[i]) and (_name(ids_now[i]) in names_before or _name(ids_before[i]) in names_now)]
        place = _is_place(*in_order)
        apart = [i for i in both if place and ids_now[i].get("id_from") == "id" and ids_now[i].get("wbs") and ids_before[i].get("wbs") and ids_now[i]["wbs"] != ids_before[i]["wbs"]]
        why = (f"the numbers in the two sheets are not of the same activities ({len(moved)} stand beside another one's name)" if moved else
               "the numbers in the two sheets can be the rows' places, and several rows bear one name" if twins and place else
               f"the numbers in the two sheets stand beside another WBS number in {len(apart)} rows" if apart else "")
        if why:
            notes.append(f"{why}, so the rows are matched by name")
            ids_now, ids_before, twice_now, twice_before = {}, {}, set(), set()
            by_number = False

    same = [(ids_now[i], ids_before[i]) for i in ids_now if i in ids_before]
    renamed = [a for a, b in same if _name(a) != _name(b)]
    if sheet and renamed:
        notes.append(f"{len(renamed)} activities have another name under the same number, such as {renamed[0]['id']}")
    done_now, done_before = {id(a) for a, _ in same}, {id(b) for _, b in same}
    unclear = [f"{i} stands on more than one row" for i in sorted(twice_now | twice_before, key=str)]
    shut = twice_now | twice_before
    left = [_not_compared(a, side, "its number stands on more than one row") for side, rows in (("programme", now), ("baseline", before)) for a in rows if number(a) in shut] if shut else []
    left_now = [a for a in now if id(a) not in done_now and number(a) not in shut]
    left_before = [b for b in before if id(b) not in done_before and number(b) not in shut]
    if not sheet:
        return Paired(same, left_now, left_before, unclear, notes, left)

    # A row with a number of its own that the other sheet does not have is another activity, whatever its name.
    loose_now = [a for a in left_now if number(a) is None]
    loose_before = [b for b in left_before if number(b) is None]
    wbs_stays = not _wbs_moved(now, before)
    for key in (_name, lambda a: (a.get("wbs"), _name(a)) if wbs_stays and a.get("wbs") and _name(a) else None):
        one, many = _once(loose_now, key)
        other, many_other = _once(loose_before, key)
        for k in one.keys() & other.keys() - many - many_other:
            same.append((one[k], other[k]))
        done_now, done_before = {id(a) for a, _ in same}, {id(b) for _, b in same}
        loose_now = [a for a in loose_now if id(a) not in done_now]
        loose_before = [b for b in loose_before if id(b) not in done_before]
    shared = {_name(a) for a in loose_now} & {_name(b) for b in loose_before}
    for name in sorted(shared):
        rows = [a for a in loose_now if _name(a) == name], [b for b in loose_before if _name(b) == name]
        unclear.append(f"{rows[0][0]['name']!r} stands {len(rows[0])} times in the programme and {len(rows[1])} in the baseline, and nothing tells the rows apart")
        left += [_not_compared(a, side, "several rows bear its name and nothing tells them apart") for side, some in zip(("programme", "baseline"), rows) for a in some]
    new = [a for a in left_now if id(a) not in done_now and not (number(a) is None and _name(a) in shared)]
    gone = [b for b in left_before if id(b) not in done_before and not (number(b) is None and _name(b) in shared)]
    return Paired(same, new, gone, unclear, notes, left)


def _not_compared(a: Dict[str, Any], side: str, why: str) -> Dict[str, Any]:
    return {"in": side, "row": a.get("row"), "id": a.get("id"), "name": a.get("name"), "start": a.get("start") or None, "finish": a.get("finish") or None,
            "delay_days": None, "why": why}


def _wbs_moved(now: List[Dict[str, Any]], before: List[Dict[str, Any]]) -> bool:
    """Whether the WBS numbers of the two sheets can have been given anew: they run on in both, and are not the same ones."""
    mine, theirs = ([str(a["wbs"]) for a in side if a.get("wbs")] for side in (now, before))
    return bool(mine and theirs) and set(mine) != set(theirs) and _runs(mine) and _runs(theirs)
