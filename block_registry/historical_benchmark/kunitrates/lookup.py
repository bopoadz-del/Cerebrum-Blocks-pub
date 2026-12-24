"""A unit rate for what it is a rate of, per its own unit, at a place whose factor names its published source.

    look_up("concrete", "Northtown", unit="m3", factors_path="factors.json")

An item that only shares a word with a rate ("concrete demolition") gets no figure: the rates it may mean are listed and
the caller chooses. Another unit than the rate's is refused. A kind of project changes no price: no factor for one is
held, because none with a source is known. Standard library only.
"""

from __future__ import annotations

import json
import math
import re
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from .onecall import NotOneCall, one_call
from .rates import RATES, Rate

SOURCE_NOTE = ("Indicative general-knowledge rates, from no publication and without a date \u2014 a day-one fallback. Replace with your "
               "project rates / supplier quotes for pricing.")
#: One spelling for the ways a unit is written.
_UNITS = {
    "m3": ("m3", "cum", "cbm", "cubicmetre", "cubicmeter", "cubicmetres", "cubicmeters"), "m2": ("m2", "sqm", "squaremetre", "squaremeter", "squaremetres", "squaremeters"),
    "kg": ("kg", "kgs", "kilogram", "kilograms", "kilogramme", "kilogrammes"),
}
_UNIT_OF = {way: unit for unit, ways in _UNITS.items() for way in ways}
#: Other units that a name can end in ("rebar_ton"); only to tell a unit from a word of the name.
_ENDINGS = {*_UNIT_OF, "m", "lm", "t", "ton", "tonne", "tonnes", "ea", "nr", "no", "ft", "ft2", "ft3", "sqft", "l"}
_NEUTRAL = {"work", "the", "of", "for", "and", "item"}
#: Words that many names carry and that tell nothing of what is priced.
_COMMON = {"supply", "bulk", "internal", "imported", "traditional", "floor", "wall", "machine", "unit", "finish", "section", "50", "mm", "bar", "ready", "mix"}


def unit_key(unit: str) -> str:
    key = re.sub(r"[\s.^]", "", unit.lower().replace("\u00b2", "2").replace("\u00b3", "3"))
    key = key.removeprefix("per").removeprefix("/")
    return _UNIT_OF.get(key, key)


def _words(name: str) -> tuple[frozenset[str], str]:
    """(the words of a name, a word in the plural as one; the unit it ends in: "concrete_m3" is concrete per m3)."""
    words = re.findall(r"[^\W_]+", name.lower().replace("\u00b2", "2").replace("\u00b3", "3"))
    unit = words.pop() if len(words) > 1 and words[-1] in _ENDINGS and re.search(r"[_/(]\s*\S+\)?\s*$|\bper\s+\S+$", name) else ""
    if unit and words[-1] == "per":
        words.pop()
    return frozenset(w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w for w in words) - _NEUTRAL, unit


def match(item: str) -> tuple[Rate | None, list[Rate], str]:
    """(the rate that goes by this name, or None; the rates that share a word with it; the unit written in the name)."""
    words, unit = _words(item)
    near = []
    for rate in RATES:
        names = [_words(name)[0] for name in (rate.item, *rate.names)]
        if words and words in names:
            return rate, [], unit
        if words & (frozenset().union(*names) - _COMMON):
            near.append(rate)
    return None, near, unit


def normalise_place(text: str) -> str:
    return re.sub(r"[\s/_\-]+", " ", (text or "").lower()).strip()


def _once(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    """A record of the file. A name that stands twice in it is refused: the reader would keep the last and say nothing."""
    record = dict(pairs)
    if len(record) != len(pairs):
        names = [name for name, _ in pairs]
        raise ValueError(f"{next(n for n in names if names.count(n) > 1)!r} stands more than once in one record of it: only one can count, so keep one")
    return record


def load_location_factors(path: Any) -> tuple[dict[str, tuple[float, dict[str, Any]]], dict[str, str], dict[str, Any]]:
    """(sourced rows {place: (factor, its source)}, {place: why its row is not used}, the table's own source)."""
    path = Path(path)
    doc = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_once)
    source = doc.get("source") if isinstance(doc, dict) else None
    if not isinstance(source, dict) or not source.get("origin"):
        raise ValueError(f"{path}: location factors carry no source record")
    table = doc.get("factors")
    if not isinstance(table, dict) or not table:
        raise ValueError(f"{path}: location factors table is missing or empty")
    sourced: dict[str, tuple[float, dict[str, Any]]] = {}
    unsourced: dict[str, str] = {}
    named: dict[str, str] = {}
    for place, row in table.items():
        key = normalise_place(place)
        if not key:
            raise ValueError(f"{path}: a row of the location factors names no place")
        if key in named:
            raise ValueError(f"{path}: {named[key]!r} and {place!r} are one place, and it has two rows: only one can count, so keep one")
        named[key] = place
        given = row.get("factor") if isinstance(row, dict) else row
        try:
            factor = math.nan if isinstance(given, bool) else float(given)
        except (TypeError, ValueError):
            raise ValueError(f"{path}: location factor for {place!r} is not a number: {given!r}") from None
        if not math.isfinite(factor) or factor <= 0:
            raise ValueError(f"{path}: location factor for {place!r} must be a finite positive number, got {given!r}")
        said = row.get("source") if isinstance(row, dict) else None
        if isinstance(said, dict) and str(said.get("publication") or "").strip():
            sourced[key] = (factor, said)
        else:
            unsourced[key] = "its row names no published source"
    return sourced, unsourced, {**source, "path": str(path)}


def _refused(message: str, **more: Any) -> dict[str, Any]:
    return {"status": "error", "action": "lookup", "error": message, **more}


TAKES = ("item", "location", "unit", "project_type", "action")
#: Names of one field: a Store that is handed a bare text puts it under ``text``.
SAME = (("item", "text", "input", "url"),)


def ask(inside: Any, beside: Any, factors_path: Any = None) -> dict[str, Any]:
    """``look_up`` for a call of two places: ``inside`` is the input, the item's name or a record, and may be what a request
    sent; ``beside`` is what the product says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, (str, dict)):
        return {"action": "lookup", **_refused(f"the input must be the item's name or a record, not {type(inside).__name__}")}
    try:
        given = one_call({"item": inside} if isinstance(inside, str) else inside, beside, TAKES, SAME)
    except NotOneCall as exc:
        return _refused(str(exc))
    if given.pop("action", "lookup") != "lookup":
        return _refused("this block looks rates up; a sample of a real price is kept by the learning_engine block")
    return look_up(given.pop("item", None), **given, factors_path=factors_path)


def look_up(item: Any, location: Any = None, unit: Any = None, project_type: Any = None, factors_path: Any = None) -> dict[str, Any]:
    """``status`` success with the rate; ``choose`` with the candidates; ``no_location_factor``, or error, with the reason."""
    for name, value in (("item", item), ("unit", unit), ("location", location), ("project_type", project_type)):
        if value is not None and not isinstance(value, str):
            return _refused(f"{name} must be text, not {type(value).__name__}")
    item, unit, location, project_type = ((v or "").strip() for v in (item, unit, location, project_type))
    if not item:
        return _refused("item is required: name what is to be priced")
    rate, near, own_unit = match(item)
    if rate is None and near:
        return {
            "status": "choose", "action": "lookup", "item": item, "candidates": [{"item": r.item, "unit": r.unit, **r.covers()} for r in near],
            "message": f"No rate is held for '{item}' itself. These share a word with it: {', '.join(r.item for r in near)}. "
                       "Ask for one of them by its name if that is what is meant; if not, take a supplier's quote.",
        }
    if rate is None:
        return _refused(f"No benchmark rate available for '{item}'. Provide a supplier quote or add a custom rate.", item=item)
    for asked in (unit, own_unit):
        if asked and unit_key(asked) != rate.unit:
            return _refused(f"The rate held for {rate.item} is per {rate.unit}, and none is held per {asked}: ask per {rate.unit}.",
                            item=item, matched_key=rate.item, unit_asked=asked, rate_is_per=rate.unit, **rate.covers())
    held = {"action": "lookup", "item": item, "matched_key": rate.item, **rate.covers(), "canonical_unit": rate.unit}
    if project_type:
        held["not_applied"] = {"project_type": project_type, "reason": "no factor with a published source is held for a kind of project: the price is the same for all"}

    def no_factor(reason: str, source: dict[str, Any] | None = None) -> dict[str, Any]:
        given = f"No location factor is known for {location!r}" if location else "No location was given, so no location factor is known"
        return {"status": "no_location_factor", **held, "location": location or None, "location_matched": False,
                "location_note": f"{given}: no rate is given. Take a supplier's quote, or supply a table of published location factors.",
                "location_factor_source": source, "reason": reason}

    if not factors_path:
        return no_factor("no location factor table is configured (config location_factors_path, or LOCATION_FACTORS_PATH)")
    try:
        sourced, unsourced, table = load_location_factors(factors_path)
    except (OSError, ValueError) as exc:
        return _refused(f"location factors unavailable: {type(exc).__name__}: {exc}", item=item)
    place = normalise_place(location)
    if place in unsourced:
        return no_factor(f"{location!r} is in {table['path']} but {unsourced[place]}", table)
    if place not in sourced:
        return no_factor(f"{location!r} is not listed in {table['path']} ({len(sourced)} sourced rows)", table)
    factor, source = sourced[place]
    adjusted = (Decimal(rate.usd) * Decimal(str(factor))).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    if not adjusted:
        return _refused(f"the location factor of {location!r} is {factor}: the rate would be less than a cent, so no figure is given", item=item)
    return {
        "status": "success", **held, "unit": rate.unit, "rate_is_per": rate.unit,
        "rates": {"base_usd": float(rate.usd), "adjusted_usd": float(adjusted), "currency": "USD"},
        "factors": {"location_factor": factor, "location_matched": True, "location_factor_source": {**table, **source}, "location": location},
        "source_note": SOURCE_NOTE, "confidence": "low",
    }
