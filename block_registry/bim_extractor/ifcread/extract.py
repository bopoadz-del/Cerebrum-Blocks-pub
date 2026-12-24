"""What an IFC model holds: its elements with their properties, the totals of its own quantities, and a box clash check.

Every figure comes from the model: an element counts once, whatever its subtypes; a quantity is the one its own quantity
set holds, in the unit the model declares. What was not read is named.
"""

from __future__ import annotations

import contextlib
import logging
import os
import tempfile
from collections import Counter
from collections.abc import Callable
from typing import Any

from .model import (
    IFC_CATEGORY_MAP,
    PLACES,
    ModelError,
    boxes,
    category_of,
    global_id,
    made_for,
    number,
    of_types,
    opened_model,
    refusal,
    units_of,
)
from .onecall import NotOneCall, one_call

logger = logging.getLogger(__name__)

#: Quantities as a model's quantity sets name them, and what kind of unit each has.
QUANTITIES: dict[str, str] = {
    "NetVolume": "volume", "GrossVolume": "volume", "NetSideArea": "area", "GrossSideArea": "area",
    "NetFootprintArea": "area", "GrossFootprintArea": "area", "NetArea": "area", "GrossArea": "area",
    "NetFloorArea": "area", "GrossFloorArea": "area", "Length": "length", "Width": "length",
    "Height": "length", "Depth": "length", "Thickness": "length",
}
#: A total of these means something; a sum of thicknesses does not.
_TOTALLED = tuple(q for q in QUANTITIES if q not in ("Width", "Height", "Depth", "Thickness"))

_CATEGORY_ITEM_CAP = 200
_SPACE_CAP = 50

_CLASH_DISCLAIMER = (
    "basic (bounding-box — not geometric intersection. Verify critical "
    "clashes in Navisworks Clash Detective or Solibri)"
)
#: Each setting and what it is when it is not given.
SETTINGS: dict[str, Any] = {
    "extract_properties": True,
    "run_clash_detection": True,
    "clash_tolerance_mm": 10.0,
    "max_elements": 10000,
    "clash_timeout_s": 60.0,
    "max_rows": 500,
}


#: What only the program can say. The bytes of a model are no place, and can be given.
ONLY_BESIDE = {"file_path": ""}
#: The model goes by several names: a Store that is handed a bare text puts it under ``text``.
MODELS = ("file_path", "file", "bytes", "path", "text", "input", "url")
TAKES = ("file_path", *SETTINGS, "element_types", "location")


def gather(inside: Any, beside: Any) -> tuple[Any, dict[str, Any]]:
    """``(model, settings)`` of a call. ``inside`` is the input, a path, the bytes or an object, and may be what a request sent;
    ``beside`` is what the product says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, dict):
        inside = {"file_path": inside}
    try:
        given = one_call(inside, beside, TAKES, (MODELS,), ONLY_BESIDE)
    except NotOneCall as exc:
        raise ModelError(f"{exc}.") from None
    return given.pop("file_path", None), given


def extract(source: Any, *, element_types: Any = None, location: Any = None, plain: Callable[[str], Any] = contextlib.nullcontext,
            **settings: Any) -> dict[str, Any]:
    """The elements, quantities and clashes of a model, given by its path or its bytes. A refusal has ``status`` "error"."""
    path, temporary = source, False
    try:
        if unknown := sorted(set(settings) - set(SETTINGS)):
            raise ModelError(f"There is no setting {', '.join(unknown)}. There are {', '.join((*SETTINGS, 'element_types', 'location'))}.")
        wanted = {k: v if settings.get(k) is None else settings[k] for k, v in SETTINGS.items()}
        for flag in ("extract_properties", "run_clash_detection"):
            if not isinstance(wanted[flag], bool):
                raise ModelError(f"{flag} must be true or false, not {wanted[flag]!r}.")
        most = int(number(wanted["max_elements"], "max_elements", least=1))
        rows = int(number(wanted["max_rows"], "max_rows", least=1))
        tolerance = number(wanted["clash_tolerance_mm"], "clash_tolerance_mm")
        seconds = number(wanted["clash_timeout_s"], "clash_timeout_s", least=0.001)
        if isinstance(source, (bytes, bytearray)) and source:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".ifc") as f:
                f.write(source)
            path, temporary = f.name, True
        numbering: dict[str, int] = {}
        with opened_model(path, plain, numbering) as model:
            read = _extract(model, most, wanted["extract_properties"], wanted["run_clash_detection"], tolerance, seconds, element_types, location, rows)
        return {**read, "file_numbering": numbering}
    except ModelError as exc:
        return refusal(exc)
    finally:
        if temporary:
            os.unlink(path)


def _extract(model: Any, most: int, with_properties: bool, with_clashes: bool, tolerance: float, seconds: float,
             types: Any, location: Any, most_rows: int) -> dict[str, Any]:
    chosen, without = _elements(model, types)
    if location is not None:
        chosen, without = _standing_in(model, chosen, location), _standing_in(model, without, location)
    other = dict(sorted(Counter(element.is_a() for element, _ in without).items()))
    notes = []
    built = sum(1 for _, category in chosen if category not in PLACES)
    if types is None and location is None and not built and not other:
        held = Counter(category for _, category in chosen)
        only = " and ".join(f"{n} {places if n > 1 else places[:-1]}" for places, n in held.items())
        if not held["spaces"]:  # a storey is a level, not a thing that is built
            raise ModelError("The model holds no building element" + (f": only {only}." if only else "."), places=dict(held))
        notes.append(f"The model holds no building element: only {only}.")
    elif not chosen:
        notes.append("No element of the model is of " + (f"{', '.join(map(str, types))}" if types is not None else "a type this block has a category for")
                     + (f" and in {location}" if location is not None else "") + ".")
    kept = chosen[:most]
    failed: list[dict[str, str]] = []
    rows = [_row(element, category, with_properties, failed) for element, category in kept]
    spaces = _places(model, "IfcSpace", ("LongName",))
    clash_report: dict[str, Any] = {}
    if with_clashes:
        clash_report = _clashes(model, kept, tolerance, seconds)
    units = units_of(model)
    quantities = _quantities(rows, units, Counter(category for _, category in chosen))
    cut = [c for c, q in quantities.items() if q.get("truncated")]
    return {
        "status": "success",
        "ifc_schema": model.schema,
        "units": units,
        "element_count": len(chosen),
        # without rooms and storeys, which are places and are counted in element_count too
        "building_element_count": built + sum(other.values()),
        "notes": notes,
        "element_count_returned": min(len(rows), most_rows),
        "building_elements": rows[:most_rows],
        "quantities": quantities,
        # elements of a type this block has no category for: counted by type, so that none is missing in silence
        "other_elements": other,
        "clash_report": clash_report,
        "project_info": _project(model),
        "storeys": _places(model, "IfcBuildingStorey", ("Elevation",)),
        "spaces": spaces[:_SPACE_CAP],
        "psets_failed": failed,
        "quantities_truncated": cut,
        "building_elements_truncated": len(rows) > most_rows,
        "spaces_truncated": len(spaces) > _SPACE_CAP,
        # past max_elements an element is counted, and its quantities and clashes are not read
        "elements_not_read": len(chosen) - len(kept),
        "truncated": bool(cut) or len(chosen) > min(most, most_rows) or len(spaces) > _SPACE_CAP
        or bool(clash_report.get("pair_cap_reached") or clash_report.get("timed_out")),
        "truncation_caps": {"category_item_cap": _CATEGORY_ITEM_CAP, "building_elements_cap": most_rows, "spaces_cap": _SPACE_CAP,
                            "max_elements": most},
    }


def _elements(model: Any, types: Any) -> tuple[list[tuple[Any, str]], list[tuple[Any, str]]]:
    """``(elements with their category, elements of types without one)``, each element once."""
    if types is not None:
        return [(e, category_of(e) or "other") for e in of_types(model, types)], []
    everything: dict[int, Any] = {}
    for name in ("IfcElement", "IfcSpace", "IfcZone", "IfcBuildingStorey"):
        for element in model.by_type(name):
            everything.setdefault(element.id(), element)
    order = {c: i for i, c in enumerate(dict.fromkeys(IFC_CATEGORY_MAP.values()))}
    found, without = [], []
    for element in everything.values():
        if element.is_a("IfcFeatureElement"):
            continue  # an opening is not a thing that is built
        category = category_of(element)
        if category is None:
            without.append((element, ""))
        else:
            found.append((element, category))
    found.sort(key=lambda pair: order[pair[1]])
    return found, without


def _standing_in(model: Any, chosen: list[tuple[Any, str]], location: Any) -> list[tuple[Any, str]]:
    """The elements in the storey or space of that name."""
    import ifcopenshell.util.element as util

    if not isinstance(location, str) or not location.strip():
        raise ModelError(f"location must be the name of a storey or a space, not {location!r}.")
    places = [p for kind in ("IfcBuildingStorey", "IfcSpace") for p in model.by_type(kind)]
    named = {p.id() for p in places
             if location.strip().lower() in (str(getattr(p, k, None) or "").strip().lower() for k in ("Name", "LongName"))}
    if not named:
        raise ModelError(f"The model has no storey or space named {location.strip()!r}. It has "
                         + (", ".join(sorted({str(p.Name) for p in places if p.Name})[:40]) or "none with a name") + ".")

    def inside(element: Any) -> bool:
        place = util.get_container(element)
        while place is not None:
            if place.id() in named:
                return True
            place = util.get_aggregate(place)
        return False
    return [(e, c) for e, c in chosen if inside(e)]


def _row(element: Any, category: str, with_properties: bool, failed: list[dict[str, str]]) -> dict[str, Any]:
    import ifcopenshell.util.element as util

    row: dict[str, Any] = {"id": global_id(element), "ifc_type": element.is_a(), "category": category}
    for key, attribute in (("name", "Name"), ("description", "Description"), ("object_type", "ObjectType")):
        row[key] = getattr(element, attribute, "") or ""
    try:
        sets = util.get_psets(element)
        materials = util.get_materials(element)
    except Exception as exc:  # a broken property set: the element counts, and that its quantities are missing is told
        logger.warning("bim_extractor: properties of %s could not be read: %s", row["id"], exc)
        failed.append({"global_id": row["id"], "ifc_type": row["ifc_type"], "error": str(exc)})
        return row
    for values in sets.values():
        for name in QUANTITIES:
            value = values.get(name)
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                row.setdefault(name.lower(), value)
    if with_properties:
        flat = {f"{set_name}.{k}": v for set_name, values in sets.items() for k, v in values.items()
                if k != "id" and isinstance(v, (str, int, float, bool))}
        if flat:
            row["properties"] = flat
    names = [str(m.Name) for m in materials if getattr(m, "Name", None)]
    if names:
        row["materials"] = names
    return row


def _quantities(rows: list[dict[str, Any]], units: dict[str, str], counts: dict[str, int]) -> dict[str, Any]:
    """Each category's count, its elements, and the totals of the quantities its elements hold."""
    out: dict[str, Any] = {category: {"count": count, "items": [], "totals": {}} for category, count in counts.items()}
    for row in rows:
        entry = out[row["category"]]
        if len(entry["items"]) < _CATEGORY_ITEM_CAP:
            entry["items"].append(row)
        for name in _TOTALLED:
            if name.lower() in row:
                total = entry["totals"].setdefault(name.lower(), {"total": 0.0, "unit": units.get(QUANTITIES[name], "not declared"), "elements": 0})
                total["total"] = round(total["total"] + row[name.lower()], 6)
                total["elements"] += 1
    for entry in out.values():
        if entry["count"] > len(entry["items"]):
            entry["truncated"], entry["items_returned"] = True, len(entry["items"])
    return out


def _project(model: Any) -> dict[str, Any]:
    for project in model.by_type("IfcProject"):
        return {"name": project.Name or "", "description": project.Description or "", "global_id": project.GlobalId, "schema": model.schema}
    return {"schema": model.schema}


def _places(model: Any, kind: str, more: tuple[str, ...]) -> list[dict[str, Any]]:
    names = {"LongName": "long_name", "Elevation": "elevation"}
    return [{"name": p.Name or "", "description": p.Description or "", **{names[k]: getattr(p, k, None) for k in more}}
            for p in model.by_type(kind)]


def _clashes(model: Any, elements: list[tuple[Any, str]], tolerance_mm: float, seconds: float, most_pairs: int = 200) -> dict[str, Any]:
    """Elements of different categories whose boxes run into each other by more than the tolerance on every axis.

    A box is not the shape: a slanted pipe's box holds more than the pipe. So a pair here is one to look at, and a pair
    that is not here does not touch. A door in its own wall, a part in its whole and what stands in a room are no clash.
    """
    solid = [(e, c) for e, c in elements if c not in PLACES]
    category = {e.id(): c for e, c in solid}
    try:
        found, shapeless, timed_out = boxes(model, [e for e, _ in solid], seconds)
    except ModelError as exc:
        return {"status": "not checked", "reason": str(exc)}
    base = {"detection_method": "aabb_intersection", "detection_method_disclaimer": _CLASH_DISCLAIMER, "tolerance_mm": tolerance_mm,
            "elements_analyzed": len(found), "elements_without_geometry": shapeless, "timed_out": timed_out}
    if len(found) < 2:
        return {**base, "status": "not checked", "reason": "fewer than two elements of the model have a shape, so nothing could be compared"}
    least = tolerance_mm / 1000.0
    found.sort(key=lambda pair: pair[1][0])  # by where each box begins, so that a box is held only against those that reach it
    clashes, count, open_boxes = [], 0, []
    for element, box in found:
        open_boxes = [o for o in open_boxes if o[1][3] > box[0]]
        for other, held in open_boxes:
            if category[other.id()] == category[element.id()]:
                continue
            depth = min(min(box[i + 3], held[i + 3]) - max(box[i], held[i]) for i in range(3))
            if depth <= least or made_for(element, other):
                continue
            count += 1
            if len(clashes) < most_pairs:
                a, b = sorted((other, element), key=global_id)
                clashes.append({
                    "type": "aabb_overlap", "element_a": global_id(a), "element_b": global_id(b),
                    "category_a": category[a.id()], "category_b": category[b.id()], "ifc_type_a": a.is_a(), "ifc_type_b": b.is_a(),
                    "name_a": a.Name or "", "name_b": b.Name or "", "overlap_mm": round(depth * 1000.0, 1), "severity": "warning",
                })
        open_boxes.append((element, box))
    clashes.sort(key=lambda c: -c["overlap_mm"])
    return {**base, "status": "partly checked" if timed_out else "checked", "clash_count": count, "clashes": clashes,
            "pair_cap_reached": count > len(clashes),
            "note": "Boxes are compared, not shapes: each pair is one to look at. Elements of one category are not held against each other."}
