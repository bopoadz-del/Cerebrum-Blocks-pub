"""An IFC model opened: its elements by type, their units and their boxes. A model that cannot be read is refused in plain words."""

from __future__ import annotations

import contextlib
import logging
import math
import os
import time
from collections.abc import Callable, Iterator
from typing import Any

logger = logging.getLogger(__name__)

# IFC type -> construction category. A type's subtypes are counted with it.
IFC_CATEGORY_MAP: dict[str, str] = {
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


def refusal(exc: ModelError) -> dict[str, Any]:
    return {"status": "error", "error": str(exc), **exc.facts}


def number(value: Any, name: str, least: float = 0.0) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < least:
        raise ModelError(f"{name} must be a number, {least:g} or more, not {value!r}.")
    return float(value)


@contextlib.contextmanager
def opened_model(path: Any, plain: Callable[[str], Any] = contextlib.nullcontext) -> Iterator[Any]:
    """The IFC model of a path, refused in plain words when it is none. ``plain``: a context that gives the path of a plain copy,
    for a product that keeps its files encrypted."""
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
    with plain(path) as file_path:
        _whole(file_path)
        try:
            model = ifcopenshell.open(file_path)
            schema = model.schema
        except Exception as exc:
            raise ModelError(f"The file could not be read as an IFC model: {exc}") from exc
        if not schema:
            raise ModelError("The file names no IFC schema.")
        try:
            yield model
        except (RuntimeError, TypeError) as exc:  # what the library raises where an entity points at one that is not there or is of a wrong kind
            logger.exception("a model could not be read to its end")
            raise ModelError(f"The model is damaged: a part of it could not be read ({str(exc)[:200]}). Export or copy it again.") from exc


def _whole(file_path: str) -> None:
    """Refuse what is no IFC file, and one that is cut short, before the library opens it: some of its versions end the whole
    process on such a file, and no ``except`` holds that."""
    with open(file_path, "rb") as file:
        if b"ISO-10303-21" not in file.read(4096):
            raise ModelError("The file could not be read as an IFC model: it does not begin as one.")
        file.seek(max(0, os.path.getsize(file_path) - 4096))
        if b"END-ISO-10303-21" not in file.read():  # every STEP file ends with this mark; one cut short has lost it, and elements with it
            raise ModelError("The model is cut short: its end is missing, so elements of it are missing too. Export or copy it again.")


def global_id(element: Any) -> str:
    return getattr(element, "GlobalId", None) or f"#{element.id()}"


def of_types(model: Any, types: list[str]) -> list[Any]:
    """Every element of the types and their subtypes, each once. A name that is no IFC type of the model's schema is refused."""
    if not isinstance(types, (list, tuple)) or not types or not all(isinstance(t, str) and t.strip() for t in types):
        raise ModelError(f"element_types must be a list of IFC types such as IfcWall, not {types!r}.")
    found: dict[int, Any] = {}
    for name in types:
        try:
            for element in model.by_type(name.strip()):
                found.setdefault(element.id(), element)
        except RuntimeError as exc:
            raise ModelError(f"{name!r} is not a type of {model.schema}, the schema of this model.") from exc
    return list(found.values())


def category_of(element: Any) -> str | None:
    """The category of the first listed type that the element is one of; None when it is of none."""
    for ifc_type, category in IFC_CATEGORY_MAP.items():
        try:
            if element.is_a(ifc_type):
                return category
        except RuntimeError:  # an older schema does not have the type
            continue
    return None


def units_of(model: Any) -> dict[str, str]:
    """The unit of lengths, areas and volumes, as the model declares them."""
    out: dict[str, str] = {}
    for assignment in model.by_type("IfcUnitAssignment"):
        for unit in assignment.Units:
            kind = getattr(unit, "UnitType", None)
            if kind in ("LENGTHUNIT", "AREAUNIT", "VOLUMEUNIT"):
                out.setdefault(kind[:-4].lower(), f"{getattr(unit, 'Prefix', None) or ''}{unit.Name}".lower().replace("_", " "))
    return out


def boxes(model: Any, elements: list[Any], seconds: float) -> tuple[list[tuple[Any, tuple[float, ...]]], int, bool]:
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


def made_for(a: Any, b: Any) -> bool:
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
