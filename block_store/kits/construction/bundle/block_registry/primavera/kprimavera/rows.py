"""A schedule built from the caller's own rows.

Each figure of a row is ``{"value": ..., "basis": {"label": "where it was read"}}``; one that is assumed says so and
why: ``{"basis": {"assumed": true, "reason": "..."}}``. Nothing is supplied here: no activity, norm, crew, shift,
duration or sequence. A row that lacks one is refused by its id and the others are still built.
"""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Mapping
from fractions import Fraction
from typing import Any

from .models import Refused, exact, plain
from .programme import only_known

#: How a norm is written; turning one into another is arithmetic, not a figure.
NORM_UNITS = ("mh_per_unit", "output_per_tradesman_day", "output_per_crew_day")
FIGURES = ("quantity", "norm", "crew", "shift_hours", "duration_days")
_ROW = {"id", "name", "wbs", "trade", "predecessors", *FIGURES}


def _figure(row: Mapping[str, Any], key: str, problems: list[str]) -> Any:
    given = row.get(key)
    if given is None:
        return None
    name = key.replace("_", " ")
    try:
        value = exact(given.get("value")) if isinstance(given, Mapping) else None
    except ValueError:
        value = None
    if value is None or value < 0 or (value == 0 and key != "duration_days"):
        problems.append(f"{name} is not a positive number" + (", or zero for a milestone" if key == "duration_days" else ""))
        return None
    basis = given.get("basis")
    if not isinstance(basis, Mapping) or not (basis.get("assumed") or str(basis.get("label") or "").strip()):
        problems.append(f"{name} has no basis: say where it was read, or mark it assumed with the reason")
        return None
    if basis.get("assumed") and not str(basis.get("reason") or "").strip():
        problems.append(f"{name} is assumed with no reason")
        return None
    if key == "shift_hours" and value > 24:
        problems.append("shift hours are more than a day has")
        return None
    return value


def row_duration(row: Mapping[str, Any]) -> tuple[Any, Any, list[str]]:
    """(working days, man-hours or None, problems) of one row. Man-hours become whole days: a crew that needs two and
    a half days is on site for three."""
    problems: list[str] = []
    found = {key: _figure(row, key, problems) for key in FIGURES}
    if problems:
        return None, None, problems
    stated, qty, norm = found["duration_days"], found["quantity"], found["norm"]
    if qty is None and norm is None:
        if stated is None:
            return None, None, ["it has no duration: give quantity, norm, crew and shift_hours, or duration_days"]
        return stated, None, []
    if stated is not None:
        return None, None, ["it has two durations: give duration_days, or quantity and norm, not both"]
    missing = [key for key in ("quantity", "norm", "crew", "shift_hours") if found[key] is None]
    if missing:
        return None, None, [f"a duration from quantity lacks {', '.join(missing)}"]
    unit, shift = row["norm"].get("unit"), found["shift_hours"]
    if unit not in NORM_UNITS:
        return None, None, [f"norm unit is {unit!r}; it is one of {', '.join(NORM_UNITS)}"]
    heads: Any = 1
    if unit == "output_per_crew_day":
        try:
            heads = exact(row["norm"].get("heads"))
        except ValueError:
            heads = 0
        if heads <= 0:
            return None, None, ["a norm for a crew's day needs heads, the people it was measured on"]
    per_unit = norm if unit == "mh_per_unit" else exact(heads) * exact(shift) / exact(Fraction(norm))
    man_hours = exact(Fraction(qty * per_unit))
    return max(1, math.ceil(Fraction(man_hours) / (found["crew"] * shift))), man_hours, []


def _predecessors(row: Mapping[str, Any], problems: list[str]) -> list[dict[str, Any]]:
    given = row.get("predecessors") or []
    if not isinstance(given, (list, tuple)):
        problems.append(f"predecessors is {given!r}; give a list")
        return []
    links = []
    for item in given:
        link = item if isinstance(item, Mapping) else {"id": item}
        try:
            only_known(link, {"id", "type", "lag", "lag_days"}, "a predecessor")
        except Refused as exc:
            problems.append(str(exc))
            continue
        before, kind = str(link.get("id") or "").strip(), str(link.get("type") or "FS").strip().upper()
        if not before:
            problems.append("a predecessor has no id")
        elif kind not in ("FS", "SS", "FF", "SF"):
            problems.append(f"the link to {before} is of type {link.get('type')!r}; FS, SS, FF and SF are known")
        else:
            try:
                links.append({"id": before, "type": kind, "lag": exact(link.get("lag_days") or link.get("lag") or 0)})
            except ValueError:
                problems.append(f"the lag on predecessor {before} is not a number of days")
    return links


def build_from_rows(rows: Any) -> dict[str, Any]:
    """The activities that can be built, the rows that cannot and why, and how many figures rest on what."""
    if not isinstance(rows, (list, tuple)) or not rows:
        raise Refused("rows is empty: give a list of rows, each with an id, a name and its figures with their basis")
    refused: dict[str, list[str]] = {}
    built: dict[str, dict[str, Any]] = {}
    ids = [str(row.get("id") or "").strip() if isinstance(row, Mapping) else "" for row in rows]
    times = Counter(ids)
    for n, (row, code) in enumerate(zip(rows, ids), start=1):
        if not code or not isinstance(row.get("name"), str) or not row["name"].strip():
            refused[code or f"row {n}"] = ["a row needs an id and a name"]
            continue
        if times[code] > 1:
            refused[code] = ["the id stands on more than one row"]
            continue
        try:
            only_known(row, _ROW, "the row")
        except Refused as exc:
            refused[code] = [str(exc)]
            continue
        days, man_hours, problems = row_duration(row)
        links = _predecessors(row, problems)
        if problems:
            refused[code] = problems
            continue
        crew = row["crew"]["value"] if isinstance(row.get("crew"), Mapping) else None
        built[code] = {
            "id": code, "name": row["name"].strip(), "duration": plain(days), "man_hours": plain(man_hours),
            "wbs": " / ".join(str(part) for part in row["wbs"]) if isinstance(row.get("wbs"), (list, tuple)) else str(row.get("wbs") or ""),
            "predecessors": [{**link, "lag": plain(link["lag"])} for link in links],
            "resources": [{"trade": str(row.get("trade") or row["name"]).strip(), "count": plain(exact(crew))}] if crew is not None else [],
        }
    kept = {code: row for code, row in zip(ids, rows)}
    while True:  # a row that waits for one that was not built cannot be placed
        gone = {code: [link["id"] for link in a["predecessors"] if link["id"] not in built] for code, a in built.items()}
        gone = {code: names for code, names in gone.items() if names}
        if not gone:
            break
        for code, names in gone.items():
            refused[code] = [f"predecessor {', '.join(names)} is not a built row"]
            del built[code]
    counts: dict[str, int] = {}
    assumed: list[dict[str, Any]] = []
    for code in built:
        for key in FIGURES:
            basis: Mapping[str, Any] | None = (kept[code].get(key) or {}).get("basis")
            if not basis:
                continue
            label = "assumed" if basis.get("assumed") else str(basis["label"]).strip()
            counts[label] = counts.get(label, 0) + 1
            if basis.get("assumed"):
                assumed.append({"row": code, "figure": key, "reason": str(basis["reason"]).strip()})
    return {"activities": list(built.values()), "refused": refused, "figures_by_basis": counts, "assumed_figures": assumed}
