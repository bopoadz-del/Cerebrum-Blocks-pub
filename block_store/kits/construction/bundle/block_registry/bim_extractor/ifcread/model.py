"""An IFC model opened: its elements by type, their units and their boxes. A model that cannot be read is refused in plain words."""

from __future__ import annotations

import contextlib
import logging
import math
import os
import re
import time
from collections.abc import Callable, Iterator
from pathlib import Path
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
def opened_model(path: Any, plain: Callable[[str], Any] = contextlib.nullcontext, numbering: dict[str, int] | None = None) -> Iterator[Any]:
    """The IFC model of a path, refused in plain words when it is none. ``plain``: a context that gives the path of a plain copy,
    for a product that keeps its files encrypted. ``numbering``: is given how the file numbers its entities."""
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
        read = _whole(file_path)
        if numbering is not None:
            numbering.update(read.numbers())
        try:
            model = ifcopenshell.open(file_path)
            schema = model.schema
        except Exception as exc:
            raise ModelError(f"The file could not be read as an IFC model: {exc}") from exc
        if not schema:
            raise ModelError("The file names no IFC schema.")
        try:
            _Schema(model.schema_identifier).judge(read)
            _no_part_of_itself(model)
            yield model
        except (RuntimeError, TypeError) as exc:  # what the library raises where an entity points at one that is not there or is of a wrong kind
            logger.exception("a model could not be read to its end")
            raise ModelError(f"The model is damaged: a part of it could not be read ({str(exc)[:200]}). Export or copy it again.") from exc


def _whole(file_path: str) -> _Entities:
    """Refuse what is no IFC file, and one that is cut short or damaged, before the library opens it: the library leaves out
    what it cannot read and says so to nobody, and some damage ends the whole process, which no ``except`` holds."""
    data = Path(file_path).read_bytes()
    if b"ISO-10303-21" not in data[:4096]:
        raise ModelError("The file could not be read as an IFC model: it does not begin as one.")
    end = data.rfind(b"END-ISO-10303-21")
    if end < 0 or len(data) - end > 4096:  # every STEP file ends with this mark; one cut short has lost it, and elements with it
        raise ModelError("The model is cut short: its end is missing, so elements of it are missing too. Export or copy it again.")
    if strange := _NO_TEXT.search(data, 0, end):
        raise _damaged(f"byte {strange.start() + 1} is none that a text holds")
    return _Entities().read(data[:end])


def _damaged(what: str) -> ModelError:
    return ModelError(f"The model is damaged: {what}. Elements of it may be missing, so nothing is counted. Export or copy it again.")


#: What no text file holds, inside a name or outside it.
_NO_TEXT = re.compile(rb"[\x00-\x08\x0b\x0e-\x1f\x7f]")
_QUOTED = re.compile(rb"(?:'[^']*')+")  # 'It''s' is one text
_QUOTED_OR_COMMENT = re.compile(rb"((?:'[^']*')+)|/\*.*?\*/", re.DOTALL)
_NUMBERED = re.compile(rb"#(\d+)=(?=[A-Za-z])")
_NAMED = re.compile(rb"(?<=[(,])#(\d+)(?=[,)])")
_FIGURE = re.compile(rb"(?<=[(,])[-+]?(?:\d+\.?\d*|\.\d+)(?:[Ee][-+]?\d+)?(?=[,)])")
_ROW = re.compile(rb"(?<=[(,])\((0|'')(?:,\1)+\)")
#: The form of one entity as the format (ISO 10303-21) has it: a type, and values in brackets, parted by commas. Here "#"
#: stands for each entity it names, "0" for each figure and two quotes for each text. That the brackets close is counted.
_VALUE = rb"(?:\$|\*|#|0|''|\.\w+\.|\"[0-9A-Fa-f]*\"|\(\))"
_OPENS = rb"(?:(?:[A-Za-z]\w*)?\()*"
_FORM = re.compile(rb"[A-Za-z]\w*\((?:" + _OPENS + _VALUE + rb"\)*(?:," + _OPENS + _VALUE + rb"\)*)*)?\)")
_PART = re.compile(rb"[A-Za-z]\w*\(|[(),]|[^(),]+")
#: How many entities may stand one on another, as a placement does on that of its storey. A model has some twenty. The library
#: goes down them one inside the other, and past about a thousand it ends the process.
_DEEPEST = 500

#: A place for a value: (the type of the entity, which of its values, how many lists deep).
Place = tuple[bytes, int, int]


class _Entities:
    """The entities of a file, read once from its text: each is well written, there once, and names only entities that are
    there; and none stands on itself, whatever the way round. ``held`` is what stood in each place, for the schema to judge."""

    def __init__(self) -> None:
        self.kind: dict[int, bytes] = {}
        self.depth: dict[int, int] = {}  # entity -> how many stand below it
        self.waiting: dict[int, list[int]] = {}  # entity -> what it names, while one of that is further down in the file
        self.held: dict[tuple[Place, bytes], int] = {}  # (place, what stood there) -> the first entity that has it
        self.counts: dict[tuple[bytes, int], int] = {}  # (type, how many values) -> the first entity that has them
        self._later: list[tuple[Place, int, int]] = []
        self._forms: dict[bytes, tuple[Place, ...]] = {}

    def read(self, data: bytes) -> _Entities:
        # without its texts and comments: a sign inside them is no sign of the format
        data = _QUOTED_OR_COMMENT.sub(lambda m: b"''" if m[1] else b" ", data) if b"/*" in data else _QUOTED.sub(b"''", data)
        section, at = b"", 0
        while (to := data.find(b";", at)) >= 0:
            words = data[at:to].translate(None, b" \t\r\n\f")
            at = to + 1
            if section == b"DATA" and words != b"ENDSEC":
                self._entity(words)
            elif words == b"ENDSEC":
                section = b""
            elif not section:
                if words.endswith(b"ISO-10303-21"):
                    if self.kind:
                        raise _damaged("a second file begins inside it")
                    continue
                section = words.split(b"(")[0]
        if section or data[at:].strip():
            raise ModelError("The model is cut short: its last section has no end, so elements of it are missing too. Export or copy it again.")
        self._what_waits()
        for place, name, number in self._later:
            self.held.setdefault((place, b"#" + self.kind[name]), number)
        return self

    def numbers(self) -> dict[str, int]:
        """How the file numbers its entities. One that is lost whole, and that no other names, leaves no more trace than this."""
        first, last = min(self.kind, default=0), max(self.kind, default=0)
        return {"entities": len(self.kind), "first_number": first, "last_number": last,
                "numbers_not_there": last - first + 1 - len(self.kind) if self.kind else 0}

    def _entity(self, words: bytes) -> None:
        begins = _NUMBERED.match(words)
        if begins is None:
            raise _damaged("an entity is not written as the format has it")
        number, words = int(begins[1]), words[begins.end():]
        named = [int(name) for name in _NAMED.findall(words)]
        form = _ROW.sub(rb"(\1)", _FIGURE.sub(b"0", _NAMED.sub(b"#", words)))
        places = self._forms.get(form)
        if places is None:
            places = self._form(form, number)
        if number in self.kind:
            raise _damaged(f"entity #{number} is there twice")
        self.kind[number] = form[:form.index(b"(")].upper()
        below = []
        for name, place in zip(named, places):
            below.append(self.depth.get(name, -1))
            if name in self.kind:
                self.held.setdefault((place, b"#" + self.kind[name]), number)
            else:
                self._later.append((place, name, number))
        if -1 in below:
            self.waiting[number] = named
        else:
            self._stands(number, below)

    def _form(self, form: bytes, number: int) -> tuple[Place, ...]:
        """The place of each entity that a form names, in their order. Its other values are put under ``held``."""
        if not _FORM.fullmatch(form) or form.count(b"(") != form.count(b")"):
            raise _damaged(f"entity #{number} is not written as the format has it")
        places: list[Place] = []
        inside: list[tuple[bytes, int, int]] = []  # the entity, and the typed values around the one that is read
        kind, nth, deep = b"", 0, 0
        for part in _PART.findall(form):
            if part == b",":
                nth += not deep
            elif part == b"(":
                self.held.setdefault(((kind, nth, deep), part), number)
                deep += 1
            elif part == b")" and deep:
                deep -= 1
            elif part == b")":
                self.counts.setdefault((kind, 0 if form.endswith(kind + b"()") else nth + 1), number)
                kind, nth, deep = inside.pop()
            elif part.endswith(b"("):
                if kind:
                    self.held.setdefault(((kind, nth, deep), part.upper()), number)
                inside.append((kind, nth, deep))
                kind, nth, deep = part[:-1].upper(), 0, 0
            elif part == b"#":
                places.append((kind, nth, deep))
            else:
                self.held.setdefault(((kind, nth, deep), part), number)
        if len(form) < 500:
            self._forms[form] = tuple(places)
        return tuple(places)

    def _stands(self, number: int, below: list[int]) -> None:
        self.depth[number] = depth = max(below, default=-1) + 1
        if depth > _DEEPEST:
            raise _damaged(f"more than {_DEEPEST} entities stand one on another, up to #{number}")

    def _what_waits(self) -> None:
        for first in self.waiting:
            way, on_it = [first], {first}  # down to what stands on nothing that waits, and back
            while way:
                number = way[-1]
                if number in self.depth:
                    on_it.discard(way.pop())
                    continue
                further = next((name for name in self.waiting[number] if name not in self.depth), None)
                if further is None:
                    self._stands(number, [self.depth[name] for name in self.waiting[number]])
                elif further in on_it:
                    raise _damaged(f"entity #{further} stands on itself" + (f", by way of #{number}" if number != further else ""))
                elif further not in self.waiting:
                    raise _damaged(f"entity #{number} names #{further}, which is not there")
                else:
                    way.append(further)
                    on_it.add(further)


class _Schema:
    """What the model's own schema lets stand in a place. The library leaves out what does not fit, and says so to nobody."""

    def __init__(self, name: str) -> None:
        import ifcopenshell

        self._schema = ifcopenshell.ifcopenshell_wrapper.schema_by_name(name)

    def judge(self, read: _Entities) -> None:
        for (kind, count), number in read.counts.items():
            wanted = self._values_of(kind, number)
            if count != len(wanted):
                raise _damaged(f"#{number}, of type {kind.decode()}, has {count} values where its schema has {len(wanted)}")
        for ((kind, nth, deep), held), number in read.held.items():
            name, takes = self._values_of(kind, number)[nth]
            if held not in (b"$", b"*") and not self._fits(takes, deep, held):
                what = f"an entity of type {held[1:].decode()}" if held[:1] == b"#" else {b"0": "a figure", b"''": "a text", b"(": "a list"}.get(held, held.decode())
                raise _damaged(f"#{number}, of type {kind.decode()}, has {what} as its {name}, which its schema does not let stand there")

    def _declared(self, kind: bytes, number: int) -> Any:
        try:
            return self._schema.declaration_by_name(kind.decode())
        except RuntimeError:
            raise _damaged(f"#{number} is of type {kind.decode()[:60]}, which its schema does not have") from None

    def _values_of(self, kind: bytes, number: int) -> list[tuple[str, Any]]:
        declared = self._declared(kind, number)
        if entity := declared.as_entity():
            return [(value.name(), value.type_of_attribute()) for value in entity.all_attributes()]
        if typed := declared.as_type_declaration():
            return [("value", typed.declared_type())]
        raise _damaged(f"#{number} holds a {kind.decode()[:60]}, which is no type of a value")

    def _fits(self, takes: Any, deep: int, held: bytes) -> bool:
        if several := takes.as_aggregation_type():
            return held == b"(" if not deep else self._fits(several.type_of_element(), deep - 1, held)
        if named := takes.as_named_type():
            return self._is_one(named.declared_type(), deep, held)
        simple = str(takes.as_simple_type().declared_type())
        return not deep and {"string": held == b"''", "binary": held[:1] == b'"', "boolean": held in (b".T.", b".F."), "logical": held in (b".T.", b".F.", b".U.")}.get(
            simple, held == b"0")

    def _is_one(self, declared: Any, deep: int, held: bytes) -> bool:
        if choice := declared.as_select_type():
            return any(self._is_one(one, deep, held) for one in choice.select_list() if held[:1] == b"#" or held[-1:] == b"(" or one.as_select_type())
        if typed := declared.as_type_declaration():
            return not deep and held == typed.name_uc().encode() + b"(" or self._fits(typed.declared_type(), deep, held)
        if words := declared.as_enumeration_type():
            return not deep and held[:1] == b"." and held[1:-1].decode().upper() in words.enumeration_items()
        if deep or held[:1] != b"#":
            return False
        entity = self._schema.declaration_by_name(held[1:].decode()).as_entity()
        while entity and entity.name() != declared.name():
            entity = entity.supertype()
        return entity is not None


#: What makes one thing a part of another, or puts it there: (the relation, the part, the whole).
_PART_OF = (("IfcRelAggregates", "RelatedObjects", "RelatingObject"), ("IfcRelNests", "RelatedObjects", "RelatingObject"),
            ("IfcRelVoidsElement", "RelatedOpeningElement", "RelatingBuildingElement"),
            ("IfcRelProjectsElement", "RelatedFeatureElement", "RelatingElement"),
            ("IfcRelFillsElement", "RelatedBuildingElement", "RelatingOpeningElement"),
            ("IfcRelContainedInSpatialStructure", "RelatedElements", "RelatingStructure"))


def _no_part_of_itself(model: Any) -> None:
    """The library goes from a part to its whole until there is none: where one is a part of itself, it never ends."""
    wholes: dict[int, set[int]] = {}
    for relation, parts, whole in _PART_OF:
        for made in model.by_type(relation):
            held, of = getattr(made, parts), getattr(made, whole)
            if of is not None:
                for part in held if isinstance(held, tuple) else (held,):
                    if part is not None:
                        wholes.setdefault(part.id(), set()).add(of.id())
    done: set[int] = set()
    for first in wholes:
        way, on_it = [(first, iter(wholes[first]))], {first}
        while way:
            number, further = way[-1]
            up = next((w for w in further if w in wholes and w not in done), None)
            if up is None:
                done.add(number)
                on_it.discard(number)
                way.pop()
            elif up in on_it:
                raise _damaged(f"#{up} is a part of itself")
            else:
                way.append((up, iter(wholes[up])))
                on_it.add(up)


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
