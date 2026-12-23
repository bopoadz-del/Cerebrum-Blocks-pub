"""BIM Extractor Block - elements, quantities and a box clash check from an IFC model.

Every figure comes from the model: an element counts once, whatever its subtypes; a quantity is the one its own quantity
set holds, in the unit the model declares. What was not read is named.
"""

import logging
import math
import os
import tempfile
import time
from collections import Counter
from contextlib import contextmanager
from typing import Any, Dict, Iterator, List, Optional, Tuple

from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)

# IFC type -> construction category. A type's subtypes are counted with it.
IFC_CATEGORY_MAP: Dict[str, str] = {
    "IfcWall": "walls",
    "IfcSlab": "slabs",
    "IfcBeam": "beams",
    "IfcColumn": "columns",
    "IfcStair": "stairs",
    "IfcRoof": "roofs",
    "IfcDoor": "doors",
    "IfcWindow": "windows",
    "IfcCurtainWall": "curtain_walls",
    "IfcRailing": "railings",
    "IfcPile": "piles",
    "IfcFooting": "footings",
    "IfcMember": "members",
    "IfcPlate": "plates",
    "IfcPipeSegment": "pipes",
    "IfcDuctSegment": "ducts",
    "IfcCableSegment": "cables",
    "IfcSpaceHeater": "hvac",
    "IfcLightFixture": "lighting",
    "IfcFlowTerminal": "terminals",
    "IfcSpace": "spaces",
    "IfcZone": "zones",
    "IfcBuildingStorey": "storeys",
}
#: Rooms and floors are places. What stands in a place does not clash with it.
PLACES = frozenset({"spaces", "zones", "storeys"})
#: Quantities as a model's quantity sets name them, and what kind of unit each has.
QUANTITIES: Dict[str, str] = {
    "NetVolume": "volume", "GrossVolume": "volume", "NetSideArea": "area", "GrossSideArea": "area",
    "NetFootprintArea": "area", "GrossFootprintArea": "area", "NetArea": "area", "GrossArea": "area",
    "NetFloorArea": "area", "GrossFloorArea": "area", "Length": "length", "Width": "length",
    "Height": "length", "Depth": "length", "Thickness": "length",
}
#: A total of these means something; a sum of thicknesses does not.
_TOTALLED = tuple(q for q in QUANTITIES if q not in ("Width", "Height", "Depth", "Thickness"))

_CATEGORY_ITEM_CAP = 200
_ELEMENT_CAP = 500
_SPACE_CAP = 50

_CLASH_DISCLAIMER = (
    "basic (bounding-box — not geometric intersection. Verify critical "
    "clashes in Navisworks Clash Detective or Solibri)"
)
# Formats of one maker, which only its own programs open: what to do about each.
_EXPORT_FIRST = {
    ".nwd": "Navisworks (.nwd) files are not read. In Navisworks use File > Export > IFC and give the .ifc file.",
    ".nwc": "Navisworks cache (.nwc) files are not read. Open it in Navisworks, export as IFC and give the .ifc file.",
    ".rvt": "Revit (.rvt) files are not read. In Revit use File > Export > IFC and give the .ifc file.",
    ".dwg": "DWG is not supported. Export an IFC model from your CAD software.",
}


class ModelError(ValueError):
    """The model or a setting cannot be used; the message is for the person who asked."""

    def __init__(self, reason: str, **facts: Any) -> None:
        super().__init__(reason)
        self.facts = facts


def refusal(exc: ModelError) -> Dict[str, Any]:
    return {"status": "error", "error": str(exc), **exc.facts}


def number(value: Any, name: str, least: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < least:
        raise ModelError(f"{name} must be a number, {least:g} or more, not {value!r}.")
    return float(value)


@contextmanager
def opened_model(path: Any) -> Iterator[Any]:
    """The IFC model of a path, refused in plain words when it is none."""
    if path is None or (isinstance(path, str) and not path.strip()):
        raise ModelError("No file_path provided. Give the path of an IFC model (.ifc).")
    if not isinstance(path, str):
        raise ModelError(f"file_path must be the path of an IFC model, not {path!r}.")
    path = path.strip()
    ext = os.path.splitext(path)[1].lower()
    if ext in _EXPORT_FIRST:
        raise ModelError(_EXPORT_FIRST[ext], format_extension=ext, required_format=".ifc")
    if "\0" in path or not os.path.isfile(path):
        raise ModelError(f"File not found: {path!r}")
    if ext != ".ifc":
        raise ModelError(f"File must be an .ifc IFC model (got {ext or 'no extension'!r}).", format_extension=ext, required_format=".ifc")
    try:
        import ifcopenshell
    except ImportError as exc:
        raise ModelError("ifcopenshell is not installed, so an IFC model cannot be read. Run: pip install ifcopenshell") from exc
    from app.core.file_crypto import open_plaintext

    with open_plaintext(path) as plain:
        try:
            model = ifcopenshell.open(plain)
            schema = model.schema
        except Exception as exc:
            raise ModelError(f"The file could not be read as an IFC model: {exc}") from exc
        if not schema:
            raise ModelError("The file names no IFC schema.")
        yield model


def global_id(element: Any) -> str:
    return getattr(element, "GlobalId", None) or f"#{element.id()}"


def of_types(model: Any, types: List[str]) -> List[Any]:
    """Every element of the types and their subtypes, each once. A name that is no IFC type of the model's schema is refused."""
    if not isinstance(types, (list, tuple)) or not types or not all(isinstance(t, str) and t.strip() for t in types):
        raise ModelError(f"element_types must be a list of IFC types such as IfcWall, not {types!r}.")
    found: Dict[int, Any] = {}
    for name in types:
        try:
            for element in model.by_type(name.strip()):
                found.setdefault(element.id(), element)
        except RuntimeError as exc:
            raise ModelError(f"{name!r} is not a type of {model.schema}, the schema of this model.") from exc
    return list(found.values())


def category_of(element: Any) -> Optional[str]:
    """The category of the first listed type that the element is one of; None when it is of none."""
    for ifc_type, category in IFC_CATEGORY_MAP.items():
        try:
            if element.is_a(ifc_type):
                return category
        except RuntimeError:  # an older schema does not have the type
            continue
    return None


def units_of(model: Any) -> Dict[str, str]:
    """The unit of lengths, areas and volumes, as the model declares them."""
    out: Dict[str, str] = {}
    for assignment in model.by_type("IfcUnitAssignment"):
        for unit in assignment.Units:
            kind = getattr(unit, "UnitType", None)
            if kind in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT"):
                out.setdefault(kind[:-4].lower(), f"{getattr(unit, 'Prefix', None) or ''}{unit.Name}".lower().replace("_", " "))
    return out


def boxes(model: Any, elements: List[Any], seconds: float) -> Tuple[List[Tuple[Any, Tuple[float, ...]]], int, bool]:
    """``(each element with its box in metres, how many have no shape, whether the time ran out)``."""
    try:
        import ifcopenshell.geom
    except ImportError as exc:
        raise ModelError("This ifcopenshell has no geometry part, so where elements stand cannot be told.") from exc
    settings = ifcopenshell.geom.settings()
    settings.set("use-world-coords", True)
    out, shapeless, end = [], 0, time.monotonic() + seconds
    for element in elements:
        if time.monotonic() > end:
            return out, shapeless, True
        if getattr(element, "Representation", None) is None:
            shapeless += 1
            continue
        try:
            # the shape is held by name while it is read: ifcopenshell 0.8 frees it, and its points with it, otherwise
            shape = ifcopenshell.geom.create_shape(settings, element)
            points = tuple(shape.geometry.verts)
        except RuntimeError as exc:
            logger.info("no shape for %s: %s", global_id(element), exc)
            points = ()
        if not points:
            shapeless += 1
            continue
        axes = (points[0::3], points[1::3], points[2::3])
        out.append((element, (*map(min, axes), *map(max, axes))))
    return out, shapeless, False


def _made_for(a: Any, b: Any) -> bool:
    """One stands in an opening of the other, as a door does in its wall, or is a part of it."""
    for one, other in ((a, b), (b, a)):
        for fills in getattr(one, "FillsVoids", None) or ():
            for voids in getattr(fills.RelatingOpeningElement, "VoidsElements", None) or ():
                if voids.RelatingBuildingElement == other:
                    return True
        for part in getattr(one, "Decomposes", None) or ():
            if getattr(part, "RelatingObject", None) == other:
                return True
    return False


class BIMExtractorBlock(UniversalBlock):
    auto_validate = False
    name = "bim_extractor"
    version = "1.2.0"
    description = "Extract building elements, quantities, and clash report from IFC BIM models"
    layer = 3
    tags = ["domain", "construction", "bim", "ifc", "quantities", "clash"]
    requires = []

    default_config = {
        "extract_properties": True,
        "run_clash_detection": True,
        "clash_tolerance_mm": 10.0,
        "max_elements": 10000,
        "clash_timeout_s": 60.0,
        "max_rows": _ELEMENT_CAP,
    }

    ui_schema = {
        "input": {
            "type": "file",
            "accept": [".ifc"],
            "placeholder": "Upload IFC BIM model (.rvt/.nwd: export to IFC first)...",
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "building_elements", "type": "list", "label": "Elements"},
                {"name": "quantities", "type": "json", "label": "Quantities"},
                {"name": "clash_report", "type": "json", "label": "Clashes"},
                {"name": "element_count", "type": "number", "label": "Total Elements"},
            ],
        },
        "quick_actions": [
            {"icon": "", "label": "Extract All", "prompt": "Extract all building elements and quantities"},
            {"icon": "", "label": "Clash Detection", "prompt": "Run clash detection on this BIM model"},
            {"icon": "", "label": "Quantities", "prompt": "Extract material quantities for cost estimation"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        path, temporary = self._path(input_data, params)
        try:
            wanted = {k: params.get(k, self.config.get(k, v)) for k, v in self.default_config.items()}
            for flag in ("extract_properties", "run_clash_detection"):
                if not isinstance(wanted[flag], bool):
                    raise ModelError(f"{flag} must be true or false, not {wanted[flag]!r}.")
            most = int(number(wanted["max_elements"], "max_elements", least=1))
            rows = int(number(wanted["max_rows"], "max_rows", least=1))
            tolerance = number(wanted["clash_tolerance_mm"], "clash_tolerance_mm")
            seconds = number(wanted["clash_timeout_s"], "clash_timeout_s", least=0.001)
            with opened_model(path) as model:
                return self._extract(model, most, wanted["extract_properties"], wanted["run_clash_detection"], tolerance, seconds,
                                     params.get("element_types"), params.get("location"), rows)
        except ModelError as exc:
            return refusal(exc)
        finally:
            if temporary:
                os.unlink(path)

    @staticmethod
    def _path(input_data: Any, params: Dict) -> Tuple[Any, bool]:
        """``(the model's path, whether it is a file written here)``. A caller may give the model's bytes."""
        body = input_data
        if isinstance(input_data, dict):
            body = next((input_data[k] for k in ("file", "bytes", "file_path", "path", "text", "input") if input_data.get(k) is not None), None)
        if body is None:
            body = params.get("file_path")
        if isinstance(body, (bytes, bytearray)) and body:
            with tempfile.NamedTemporaryFile(delete=False, suffix=".ifc") as f:
                f.write(body)
            return f.name, True
        return body, False

    def _extract(self, model: Any, most: int, with_properties: bool, with_clashes: bool, tolerance: float, seconds: float,
                 types: Any, location: Any, most_rows: int) -> Dict[str, Any]:
        chosen, other = self._elements(model, types)
        if location is not None:
            chosen = self._standing_in(model, chosen, location)
        if not chosen and not other:
            raise ModelError("The model holds no element.")
        kept = chosen[:most]
        failed: List[Dict[str, str]] = []
        rows = [self._row(element, category, with_properties, failed) for element, category in kept]
        spaces = self._places(model, "IfcSpace", ("LongName",))
        clash_report: Dict[str, Any] = {}
        if with_clashes:
            clash_report = self._clashes(model, kept, tolerance, seconds)
        units = units_of(model)
        quantities = self._quantities(rows, units, Counter(category for _, category in chosen))
        cut = [c for c, q in quantities.items() if q.get("truncated")]
        return {
            "status": "success",
            "ifc_schema": model.schema,
            "units": units,
            "element_count": len(chosen),
            "element_count_returned": min(len(rows), most_rows),
            "building_elements": rows[:most_rows],
            "quantities": quantities,
            # elements of a type this block has no category for: counted by type, so that none is missing in silence
            "other_elements": other,
            "clash_report": clash_report,
            "project_info": self._project(model),
            "storeys": self._places(model, "IfcBuildingStorey", ("Elevation",)),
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

    @staticmethod
    def _elements(model: Any, types: Any) -> Tuple[List[Tuple[Any, str]], Dict[str, int]]:
        """``(elements with their category, counts of the types without one)``, each element once."""
        if types is not None:
            return [(e, category_of(e) or "other") for e in of_types(model, types)], {}
        everything: Dict[int, Any] = {}
        for name in ("IfcElement", "IfcSpace", "IfcZone", "IfcBuildingStorey"):
            for element in model.by_type(name):
                everything.setdefault(element.id(), element)
        order = {c: i for i, c in enumerate(dict.fromkeys(IFC_CATEGORY_MAP.values()))}
        found, other = [], {}
        for element in everything.values():
            if element.is_a("IfcFeatureElement"):
                continue  # an opening is not a thing that is built
            category = category_of(element)
            if category is None:
                other[element.is_a()] = other.get(element.is_a(), 0) + 1
            else:
                found.append((element, category))
        found.sort(key=lambda pair: order[pair[1]])
        return found, dict(sorted(other.items()))

    @staticmethod
    def _standing_in(model: Any, chosen: List[Tuple[Any, str]], location: Any) -> List[Tuple[Any, str]]:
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

    @staticmethod
    def _row(element: Any, category: str, with_properties: bool, failed: List[Dict[str, str]]) -> Dict[str, Any]:
        import ifcopenshell.util.element as util

        row: Dict[str, Any] = {"id": global_id(element), "ifc_type": element.is_a(), "category": category}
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

    @staticmethod
    def _quantities(rows: List[Dict[str, Any]], units: Dict[str, str], counts: Dict[str, int]) -> Dict[str, Any]:
        """Each category's count, its elements, and the totals of the quantities its elements hold."""
        out: Dict[str, Any] = {category: {"count": count, "items": [], "totals": {}} for category, count in counts.items()}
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

    @staticmethod
    def _project(model: Any) -> Dict[str, Any]:
        for project in model.by_type("IfcProject"):
            return {"name": project.Name or "", "description": project.Description or "", "global_id": project.GlobalId, "schema": model.schema}
        return {"schema": model.schema}

    @staticmethod
    def _places(model: Any, kind: str, more: Tuple[str, ...]) -> List[Dict[str, Any]]:
        names = {"LongName": "long_name", "Elevation": "elevation"}
        return [{"name": p.Name or "", "description": p.Description or "", **{names[k]: getattr(p, k, None) for k in more}}
                for p in model.by_type(kind)]

    @staticmethod
    def _clashes(model: Any, elements: List[Tuple[Any, str]], tolerance_mm: float, seconds: float, most_pairs: int = 200) -> Dict[str, Any]:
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
                if depth <= least or _made_for(element, other):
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
