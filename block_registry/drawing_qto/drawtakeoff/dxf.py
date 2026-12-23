"""Quantities of a DXF drawing: lengths, closed areas, and how many times each block is placed.

What stands inside a placed block is measured where it was placed, with its scale and turn, as often as it was placed.
Nothing is left out in silence: what cannot be measured is listed with its count and the reason.
"""

from __future__ import annotations

import itertools
import math
from collections import Counter, defaultdict
from collections.abc import Iterator
from typing import Any

import ezdxf
import ezdxf.recover
import shapely
from shapely.geometry import Polygon
from shapely.strtree import STRtree

from .checks import Refused, ends_with
from .outline import Edge, Ring, bulged, chained, conic, filled, line, near, trace

#: Metres in one of each unit a drawing can declare ($INSUNITS) or a caller can name.
UNITS = {"in": 0.0254, "ft": 0.3048, "mi": 1609.344, "mm": 0.001, "cm": 0.01, "m": 1.0, "km": 1000.0, "yd": 0.9144,
         "dm": 0.1}
_DECLARED = {1: "in", 2: "ft", 3: "mi", 4: "mm", 5: "cm", 6: "m", 7: "km", 10: "yd", 14: "dm"}
#: More than this many entities, once blocks are opened, is refused: a part of the drawing would pass for the whole.
MOST_ENTITIES = 1_000_000
#: How many rows of each list an answer holds; its totals are always over all of them.
MOST_ROWS = 5000

_WORDS = {"TEXT", "MTEXT", "ATTRIB", "ATTDEF", "LEADER", "MULTILEADER", "MLEADER", "TOLERANCE", "POINT", "VIEWPORT",
          "ACAD_TABLE", "WIPEOUT"}
_WHY_NOT = {
    "IMAGE": "a picture has no lines to measure",
    "XLINE": "it has no end", "RAY": "it has no end",
    "3DSOLID": "a solid body is not measured", "BODY": "a solid body is not measured",
    "REGION": "a region is not measured; draw its outline", "SURFACE": "a surface is not measured",
    "MESH": "a mesh is not measured", "3DFACE": "a face of a 3D model is not measured",
}


def read(path: str) -> tuple[Any, int]:
    """``(document, faults mended)``. A damaged file is read as far as it can be mended."""
    try:
        return ezdxf.readfile(path), 0
    except OSError as exc:
        raise Refused("The file is not a DXF drawing." if "not a DXF" in str(exc) else f"The file could not be opened: {exc}") from exc
    except Exception:  # what a damaged file can raise is not one kind of error
        try:
            doc, audit = ezdxf.recover.readfile(path)
        except Exception as exc:
            if not ends_with(path, b"EOF"):
                raise Refused("The file is cut short: its end is missing, and what it draws with it. Export or copy it again.") from exc
            raise Refused(f"The file could not be read as a DXF drawing: {exc}") from exc
        if not len(doc.modelspace()) and not ends_with(path, b"EOF"):  # what it draws was lost with its end
            raise Refused("The file is cut short: its end is missing, and what it draws with it. Export or copy it again.") from None
        return doc, max(1, len(audit.errors) + len(audit.fixes))


class _Walk:
    """Every entity of the model space, or of another layout, with placed blocks opened."""

    def __init__(self, doc: Any, layout: Any = None) -> None:
        self.doc = doc
        self.layout = doc.modelspace() if layout is None else layout
        self.blocks: Counter = Counter()
        self.nested: Counter = Counter()
        self.left_out: Counter = Counter()
        self.words: Counter = Counter()
        self.seen = 0
        #: Which placed block the attributes now given belong to. One that stands inside another has no handle to tell it by.
        self.placing = 0
        self._names: dict[str, str] = {}

    def __iter__(self) -> Iterator[tuple[Any, str, str | None]]:
        for entity in self.layout:
            yield from self._open(entity, None, ())

    def _open(self, entity: Any, placed_on: str | None, inside: tuple[str, ...]) -> Iterator[tuple[Any, str, str | None]]:
        self.seen += 1
        if self.seen > MOST_ENTITIES:
            raise Refused(f"The drawing holds more than {MOST_ENTITIES:,} entities once its blocks are opened. "
                          "Export the part that is to be measured.")
        layer = entity.dxf.get("layer", "0")
        if layer == "0" and placed_on is not None:
            layer = placed_on  # what a block draws on layer 0 takes the layer it is placed on
        if entity.dxftype() != "INSERT":
            yield entity, layer, self.name_of(inside[-1]) if inside else None
            return
        key, mine = entity.dxf.get("name", ""), self.seen
        name = self.name_of(key)
        copies = list(entity.multi_insert()) if entity.mcount > 1 else [entity]
        self.blocks[name, layer] += len(copies)
        if inside:
            self.nested[name, layer] += len(copies)
        block = entity.block()
        if block is None:
            self.left_out["INSERT", layer, f"block {name!r} is not in the file"] += len(copies)
            return
        if block.block is not None and block.block.is_xref:
            self.left_out["INSERT", layer, f"{name!r} is another drawing, which is not in this file"] += len(copies)
            return
        if key.lower() in (n.lower() for n in inside):
            self.left_out["INSERT", layer, f"block {name!r} holds itself"] += len(copies)
            return
        for attribute in entity.attribs:  # the words a placed block was given: a door's number, a title block's fields
            self.placing = mine
            yield attribute, layer, name
        for copy in copies:
            try:
                parts = list(copy.virtual_entities(
                    skipped_entity_callback=lambda e, why: self.left_out.update({(e.dxftype(), layer, str(why)): 1})))
            except Exception as exc:  # a scale of zero, a broken matrix: named, not hidden
                self.left_out["INSERT", layer, f"block {name!r} could not be opened: {exc}"] += 1
                continue
            for part in parts:
                yield from self._open(part, layer, (*inside, key))

    def name_of(self, key: str) -> str:
        """A block's own name. A dynamic block that was stretched or flipped is kept under a made-up name (*U12) which
        points at the block the draughtsman placed."""
        if key not in self._names:
            name = key
            record = self.doc.block_records.get(key) if key.startswith("*") else None
            if record is not None and record.has_xdata("AcDbBlockRepBTag"):
                handles = [t.value for t in record.get_xdata("AcDbBlockRepBTag") if t.code == 1005]
                owner = self.doc.entitydb.get(handles[0]) if handles else None
                name = owner.dxf.get("name", key) if owner is not None else key
            self._names[key] = name
        return self._names[key]


class _Shape:
    """What one entity measures, in the drawing's own units."""

    def __init__(self, kind: str, length: float | None = None, ring: Ring | None = None, area: float | None = None,
                 trace_: list | None = None, no_area: str = "", loops: list | None = None, **facts: Any) -> None:
        self.kind, self.length, self.ring, self.area = kind, length, ring, area
        self.trace = trace_ or []
        self.loops = loops or [self.trace]  # where it stands: its outline, or a hatch's several
        self.no_area, self.facts = no_area, facts


def _polyline(entity: Any, corners: list[tuple[float, float, float]], shut: bool, place: Any) -> _Shape:
    """A flat polyline from its corners (x, y, bulge)."""
    if len(corners) < 2:
        raise ValueError("it has fewer than two corners")
    corners = [(float(x), float(y), float(b)) for x, y, b in corners]
    x0, y0 = corners[0][:2]
    at = [(x - x0, y - y0, b) for x, y, b in corners]
    size = max(max(abs(x), abs(y)) for x, y, _ in at) or 1.0
    edges = [bulged(a[:2], b[:2], a[2]) for a, b in itertools.pairwise(at)]
    drawn_shut = not shut and len(at) > 2 and near(at[0][:2], at[-1][:2], 1e-9 * size)
    if shut:
        edges.append(bulged(at[-1][:2], at[0][:2], at[-1][2]))
    length = sum(e.length for e in edges)
    ring = Ring(edges) if shut or drawn_shut else None
    points = [place(p[0] + x0, p[1] + y0) for e in edges for p in e.points]
    gap = math.dist(at[0][:2], at[-1][:2])
    no_area = ""
    if ring is None and len(at) > 2 and 0 < gap <= 0.01 * length:
        no_area = "its outline is not closed: a gap is left between its first and its last point"
    return _Shape("polyline", length, ring, trace_=points, no_area=no_area, closed=ring is not None,
                  vertex_count=len(corners), bulge_segments=sum(1 for e in edges if len(e.points) > 2))


def _measure(entity: Any) -> _Shape | None:
    """What an entity measures; None when it is not one that is measured."""
    kind = entity.dxftype()
    dxf = entity.dxf
    if kind == "LINE":
        return _Shape("line", math.dist(dxf.start.xyz, dxf.end.xyz), trace_=[dxf.start, dxf.end])
    if kind in ("CIRCLE", "ARC", "LWPOLYLINE", "POLYLINE", "HATCH", "MPOLYGON"):
        ocs = entity.ocs()
        z = dxf.center.z if kind in ("CIRCLE", "ARC") else dxf.get("elevation", 0.0)
        z = getattr(z, "z", z)

        def place(x: float, y: float) -> Any:
            return ocs.to_wcs((x, y, z))
    if kind in ("CIRCLE", "ARC"):
        r = dxf.radius
        if not r > 0:
            raise ValueError("its radius is not more than zero")
        first, turn = 0.0, 2 * math.pi
        if kind == "ARC":
            first = math.radians(dxf.start_angle)
            turn = math.radians((dxf.end_angle - dxf.start_angle) % 360.0) or 2 * math.pi
        edge = conic((0.0, 0.0), (r, 0.0), (0.0, r), first, first + turn)
        points = [place(dxf.center.x + x, dxf.center.y + y) for x, y in edge.points]
        return _Shape(kind.lower(), edge.length, Ring([edge]) if kind == "CIRCLE" else None, trace_=points, radius=r)
    if kind == "ELLIPSE":
        a, b = dxf.major_axis.magnitude, entity.minor_axis.magnitude
        turn = (dxf.end_param - dxf.start_param) % (2 * math.pi)
        whole = turn < 1e-9 or 2 * math.pi - turn < 1e-9
        turn = 2 * math.pi if whole else turn
        edge = conic((0.0, 0.0), (a, 0.0), (0.0, b), dxf.start_param, dxf.start_param + turn)
        return _Shape("ellipse", edge.length, Ring([edge]) if whole else None,
                      trace_=list(entity.vertices(entity.params(65))))
    if kind in ("SPLINE", "HELIX"):
        curve = entity.construction_tool()
        frame = list(curve.control_points)
        size = max((p - frame[0]).magnitude for p in frame) or 1.0
        points = list(curve.flattening(size / 20000.0, segments=8))
        length = sum(a.distance(b) for a, b in itertools.pairwise(points))
        shut = points[0].distance(points[-1]) <= 1e-9 * size
        level = max(p.z for p in points) - min(p.z for p in points) <= 1e-9 * size
        ring = None
        if shut and level:
            flat = [(p.x - frame[0].x, p.y - frame[0].y) for p in points]
            flat[-1] = flat[0]
            ring = Ring([trace(flat)])
        return _Shape("spline", length, ring, trace_=points, traced=True,
                      no_area="it closes but does not lie flat" if shut and not level else "")
    if kind == "LWPOLYLINE":
        return _polyline(entity, list(entity.get_points("xyb")), bool(entity.closed), place)
    if kind == "POLYLINE":
        if entity.is_2d_polyline:
            # the frame of a smoothed line is not part of the line
            corners = [(v.dxf.location.x, v.dxf.location.y, v.dxf.get("bulge", 0.0))
                       for v in entity.vertices if not v.dxf.get("flags", 0) & 16]
            return _polyline(entity, corners, bool(entity.is_closed), place)
        if not entity.is_3d_polyline:
            return None
        points = [v.dxf.location for v in entity.vertices if not v.dxf.get("flags", 0) & 16]
        if len(points) < 2:
            raise ValueError("it has fewer than two corners")
        shut = bool(entity.is_closed)
        loop = [*points, points[0]] if shut else points
        length = sum(a.distance(b) for a, b in itertools.pairwise(loop))
        ring, why = None, ""
        if shut:
            if max(p.z for p in points) - min(p.z for p in points) <= 1e-9 * max(length, 1e-300):
                o = points[0]
                ring = Ring([line((a.x - o.x, a.y - o.y), (b.x - o.x, b.y - o.y)) for a, b in itertools.pairwise(loop)])
            else:
                why = "it closes but does not lie flat"
        return _Shape("polyline_3d", length, ring, trace_=loop, no_area=why, closed=shut, vertex_count=len(points), is_3d=True)
    if kind == "MLINE":
        points = [v.location for v in entity.vertices]
        if len(points) < 2:
            raise ValueError("it has fewer than two corners")
        loop = [*points, points[0]] if entity.is_closed else points
        return _Shape("mline", sum(a.distance(b) for a, b in itertools.pairwise(loop)), trace_=loop, closed=bool(entity.is_closed),
                      no_area="it is several lines side by side; its outline is not one line" if entity.is_closed else "")
    if kind in ("SOLID", "TRACE"):
        # the third and fourth corners of a filled four-sided shape are given crossed
        corners = [entity.dxf.get(n) for n in ("vtx0", "vtx1", "vtx3", "vtx2")]
        corners = [(c.x, c.y) for c in corners if c is not None]
        x0, y0 = corners[0]
        flat = [(x - x0, y - y0) for x, y in corners]
        ocs = entity.ocs()
        return _Shape("solid", None, Ring([line(a, b) for a, b in zip(flat, flat[1:] + flat[:1])]),
                      trace_=[ocs.to_wcs((x, y, 0)) for x, y in corners])
    if kind in ("HATCH", "MPOLYGON"):
        return _hatch(entity, place)
    if kind == "DIMENSION":
        value = entity.get_measurement()
        text = dxf.get("text", "")
        if entity.dimtype in (2, 5):
            return _Shape("angle", None, angle_deg=round(float(value), 4), text=text)
        if not isinstance(value, (int, float)):
            return None  # it gives a place, not a size
        return _Shape("dimension", float(value), text=text)
    return None


def _hatch(entity: Any, place: Any) -> _Shape:
    """A filled area, from all its boundaries; one that cannot be read leaves the whole hatch out, not a part of it."""
    paths = list(entity.paths)
    if not paths:
        raise ValueError("it has no boundary")
    corners = []
    for path in paths:
        corners += [v[:2] for v in getattr(path, "vertices", ())]
        for edge in getattr(path, "edges", ()):
            corners += [tuple(p) for n in ("start", "end", "center") if (p := getattr(edge, n, None)) is not None]
            corners += [tuple(p)[:2] for p in getattr(edge, "control_points", ())]
            if (radius := getattr(edge, "radius", None)) is not None:
                corners.append((edge.center.x + radius, edge.center.y))
    if not corners:
        raise ValueError("its boundary is empty")
    x0, y0 = corners[0]
    size = max(max(abs(x - x0), abs(y - y0)) for x, y in corners) or 1.0
    rings, loops = [], []
    for path in paths:
        if hasattr(path, "vertices"):
            at = [(x - x0, y - y0, b) for x, y, b in path.vertices]
            if len(at) < 2:
                raise ValueError("one of its boundaries has fewer than two corners")
            edges: list[Edge] | None = [bulged(a[:2], b[:2], a[2]) for a, b in zip(at, at[1:] + at[:1])]
        else:
            edges = chained((_hatch_edge(e, x0, y0) for e in path.edges), 1e-4 * size)
            if edges is None:
                raise ValueError("the edges of one of its boundaries do not close")
        ring = Ring(edges)
        if ring.crosses:
            raise ValueError("one of its boundaries runs through itself")
        if not ring.flat:
            rings.append(ring)
            loops.append([place(x + x0, y + y0) for x, y in ring.points])
    if not rings:
        raise ValueError("its boundary holds no area")
    area, holes = filled(rings, {0: "every", 1: "first", 2: "none"}.get(entity.dxf.get("hatch_style", 0), "every"))
    return _Shape("hatch", None, None, area=area, trace_=[p for loop in loops for p in loop], loops=loops, holes=holes, path_count=len(paths),
                  traced=not all(r.exact for r in rings))


def _hatch_edge(edge: Any, x0: float, y0: float) -> Edge:
    kind = type(edge).__name__
    if kind == "LineEdge":
        return line((edge.start.x - x0, edge.start.y - y0), (edge.end.x - x0, edge.end.y - y0))
    if kind in ("ArcEdge", "EllipseEdge"):
        centre = (edge.center.x - x0, edge.center.y - y0)
        if kind == "ArcEdge":
            major, minor = (edge.radius, 0.0), (0.0, edge.radius)
            first, last = math.radians(edge.start_angle), math.radians(edge.end_angle)
        else:
            major = (edge.major_axis.x, edge.major_axis.y)
            minor = (-major[1] * edge.ratio, major[0] * edge.ratio)
            first, last = edge.start_param, edge.end_param
        turn = (last - first) % (2 * math.pi)
        if turn < 1e-9:
            turn = 2 * math.pi
        out = conic(centre, major, minor, first, first + turn)
        return out if edge.ccw else out.turned()
    if kind == "SplineEdge":
        curve = edge.construction_tool()
        frame = list(curve.control_points)
        size = max((p - frame[0]).magnitude for p in frame) or 1.0
        return trace([(p.x - x0, p.y - y0) for p in curve.flattening(size / 20000.0, segments=8)])
    raise ValueError(f"one of its edges is of an unknown kind ({kind})")


def _metres(doc: Any, named: str | None, scale: float, extents: Any) -> tuple[float, str, str]:
    """``(metres in one drawing unit, the unit, who said it)``. A drawing with no unit is not guessed at."""
    declared = _DECLARED.get(doc.units)
    if named is not None:
        return UNITS[named] * scale, named, "caller"
    if declared is None:
        width, height = extents
        raise Refused(
            ("The drawing declares no unit" if not doc.units else "The drawing declares a unit this reader does not know")
            + f", so its sizes cannot be told. What it draws is {width:g} by {height:g} of its own units. "
            f"Give drawing_unit: one of {', '.join(UNITS)}.",
            needs="drawing_unit", size_in_drawing_units=[width, height])
    return UNITS[declared] * scale, declared, "drawing"


def measure(path: str, *, drawing_unit: str | None = None, unit_scale: float = 1.0, area_layer_filter: list[str] = (),
            min_area_m2: float = 0.01, height_m: float | None = None, max_rows: int = MOST_ROWS, opened: tuple[Any, int] | None = None,
            with_words: bool = False) -> dict[str, Any]:
    """Lengths, areas and block counts of a DXF drawing's model space, in metres.

    ``opened``: the drawing, when the caller has read it. ``with_words``: the caller reads its texts as well, so one that holds
    only texts is not refused here."""
    doc, mended = opened or read(path)
    known = {layer.dxf.name.lower() for layer in doc.layers}
    walk = _Walk(doc)
    found: list[tuple[_Shape, str, str | None]] = []
    layers: set[str] = set()
    for entity, layer, block in walk:
        layers.add(layer)
        kind = entity.dxftype()
        try:
            shape = _measure(entity)
        except Exception as exc:  # one broken entity is named and the rest is read
            walk.left_out[kind, layer, f"it could not be measured: {exc}"] += 1
            continue
        if shape is not None:
            found.append((shape, layer, block))
        elif kind in _WORDS or kind == "DIMENSION":
            walk.words[kind] += 1
        else:
            walk.left_out[kind, layer, _WHY_NOT.get(kind, "this kind of entity is not measured")] += 1
    layers |= {layer for _, layer in walk.blocks}
    if not found and not walk.blocks and not (with_words and walk.words):
        what = ", ".join(f"{n} {k}" for k, n in sorted((walk.words + _by_kind(walk.left_out)).items()))
        paper = sum(len(sheet) for sheet in doc.layouts if sheet.name != "Model")
        raise Refused("The drawing has nothing to measure: its model space "
                      + (f"holds only {what}." if what else "is empty.")
                      + (" Its paper sheets hold entities, which are not measured." if paper else ""))
    wanted = {name.lower() for name in area_layer_filter}
    if missing := sorted(wanted - {n.lower() for n in layers} - known):
        raise Refused(f"The drawing has no layer {', '.join(missing)}. Its layers are {', '.join(sorted(layers)[:50])}.")

    points = [p for shape, _, _ in found for p in shape.trace]
    extents = ((round(max(p.x for p in points) - min(p.x for p in points), 4),
                round(max(p.y for p in points) - min(p.y for p in points), 4)) if points else (0.0, 0.0))
    try:
        # a count needs no unit
        metres, unit, said_by = (1.0, None, None) if not found else _metres(doc, drawing_unit, unit_scale, extents)
    except Refused as exc:
        exc.facts["blocks"] = _block_rows(walk)
        raise
    if not all(math.isfinite(v) for v in extents):
        raise Refused("The drawing holds points that are not numbers, so it cannot be measured.")

    lengths, areas, small = [], [], []
    by_layer: dict[str, dict[str, Any]] = defaultdict(lambda: {"lines": 0, "length_m": 0.0, "closed_shapes": 0, "area_m2": 0.0,
                                                              "blocks": 0})
    for shape, layer, block in found:
        about = {"layer": layer, **({"block": block} if block else {})}
        facts = {k: v for k, v in shape.facts.items() if k not in ("radius", "holes", "path_count")}
        if shape.kind == "angle":
            lengths.append({"type": "angle", **about, **facts})
        elif shape.length is not None:
            row = {"type": shape.kind, "length_m": round(shape.length * metres, 4), **about, **facts}
            if "radius" in shape.facts:
                row["radius_m"] = round(shape.facts["radius"] * metres, 4)
            if shape.kind == "line":
                row["start"], row["end"] = ([round(p.x * metres, 3), round(p.y * metres, 3)] for p in shape.trace)
            row["_length"] = shape.length * metres
            lengths.append(row)
            if shape.kind != "dimension":
                by_layer[layer]["lines"] += 1
                by_layer[layer]["length_m"] += shape.length * metres
        if wanted and layer.lower() not in wanted:
            continue
        ring = shape.ring
        if shape.no_area or (ring is not None and (ring.crosses or ring.flat)):
            walk.left_out[shape.kind.upper(), layer, "no area: " + (
                shape.no_area or ("its outline runs through itself" if ring.crosses else "its outline holds nothing"))] += 1
            continue
        area = ring.area if ring is not None else shape.area
        if area is None:
            continue
        row = {"type": {"polyline": "polyline_area", "polyline_3d": "polyline_area", "hatch": "hatch_area"}.get(shape.kind, shape.kind),
               "area_m2": round(area * metres * metres, 4), **about,
               **({"perimeter_m": round(ring.length * metres, 4)} if ring is not None else {}),
               **{k: v for k, v in shape.facts.items() if k in ("holes", "path_count", "traced", "vertex_count")},
               "bbox_m": [round(f(getattr(p, axis) for p in shape.trace) * metres, 3) for f, axis in
                          ((min, "x"), (min, "y"), (max, "x"), (max, "y"))],
               "_area": area * metres * metres, "_at": shape.loops}
        (areas if row["_area"] >= min_area_m2 else small).append(row)

    areas.sort(key=lambda a: -a["_area"])
    _stand(areas, metres)
    for row in areas:
        if row.get("repeats") is None or areas[row["repeats"]]["layer"] != row["layer"]:
            by_layer[row["layer"]]["closed_shapes"] += 1
            by_layer[row["layer"]]["area_m2"] += row["_area"]
    for (name, layer), count in walk.blocks.items():
        by_layer[layer]["blocks"] += count
    once = [a for a in areas if "repeats" not in a and "net_area_in" not in a]
    measured = [m for m in lengths if m["type"] not in ("dimension", "angle")]
    hidden = sorted(la.dxf.name for la in doc.layers if (la.is_off() or la.is_frozen()) and la.dxf.name in by_layer)
    left_out = [{"type": k, "layer": la, "count": n, "reason": why} for (k, la, why), n in sorted(walk.left_out.items())]
    out: dict[str, Any] = {
        "status": "success", "source_format": "dxf",
        "drawing_unit": unit, "unit_from": said_by, "to_metres_factor": metres,
        "measurements_count": len(lengths), "areas_count": len(areas),
        "total_length_m": round(sum(m["_length"] for m in measured), 3),
        "total_area_m2": round(sum(a["_area"] for a in once), 3),
        "outermost_area_m2": round(sum(a["_area"] for a in once if "inside" not in a), 3),
        "blocks": _block_rows(walk),
        "by_layer": [{"layer": la, **{k: round(v, 3) if isinstance(v, float) else v for k, v in row.items()}}
                     for la, row in sorted(by_layer.items())],
        "measurements": [{k: v for k, v in m.items() if not k.startswith("_")} for m in lengths[:max_rows]],
        "areas": [{k: v for k, v in a.items() if not k.startswith("_")} for a in areas[:max_rows]],
        "rows_cut_short": len(lengths) > max_rows or len(areas) > max_rows,
        "areas_below_min": {"count": len(small), "area_m2": round(sum(a["_area"] for a in small), 6)},
        "entity_count": walk.seen, "layers": sorted(layers), "layers_switched_off": hidden,
        "entities_skipped": sum(walk.left_out.values()), "not_measured": left_out, "texts_not_measured": sum(walk.words.values()),
        "notes": [
            "total_length_m adds every line, arc, curve and outline drawn. Dimensions are listed and not added.",
            ("total_area_m2 adds every closed shape once: one drawn again in the same place (a hatch in its own outline) has "
             "'repeats' and is not added, and an outline whose own hatch leaves holes has 'net_area_in', the hatch that is added in its "
             "place. One drawn inside another has 'inside' and is added; outermost_area_m2 leaves it out."),
            "Four separate lines round a room are four lines: only a closed outline or a hatch has an area.",
        ],
    }
    if mended:
        out["notes"].append(f"The file was damaged: {mended} fault{'s were' if mended > 1 else ' was'} mended while it was read.")
    if hidden:
        out["notes"].append("Layers that are switched off or frozen are measured too: " + ", ".join(hidden) + ".")
    if said_by == "caller" and _DECLARED.get(doc.units) not in (None, unit):
        out["notes"].append(f"The drawing itself declares {_DECLARED[doc.units]}; the caller's {unit} was used.")
    if height_m is not None:
        out["height_m"] = height_m
        # a shape in a shape is an opening in it or a part of it: either way its volume is not there a second time
        out["volumes"] = [{"type": a["type"], "layer": a["layer"], "area_m2": a["area_m2"], "height_m": height_m,
                           "volume_m3": round(a["_area"] * height_m, 4), "in_total": "inside" not in a} for a in once[:max_rows]]
        out["total_volume_m3"] = round(sum(a["_area"] for a in once if "inside" not in a) * height_m, 3)
        if within := sum("inside" in a for a in once):
            out["notes"].append(f"total_volume_m3 adds the outermost shapes only. {within} shape{'s stand' if within > 1 else ' stands'} inside another: "
                                "whether that is an opening to take off or another part cannot be told, so it is neither taken off nor added.")
    return out


def layouts(doc: Any) -> Iterator[tuple[str, Any]]:
    """The model space and each paper sheet that holds something, with their entities, placed blocks opened."""
    for layout in doc.layouts:
        if len(layout):
            yield layout.name, _Walk(doc, layout)


def _by_kind(left_out: Counter) -> Counter:
    kinds: Counter = Counter()
    for (kind, _, _), count in left_out.items():
        kinds[kind] += count
    return kinds


def _block_rows(walk: _Walk) -> list[dict[str, Any]]:
    """How many times each block is placed on each layer. ``inside_blocks``: how many of them stand in other blocks."""
    return [{"name": name, "layer": layer, "count": count, "inside_blocks": walk.nested[name, layer]}
            for (name, layer), count in sorted(walk.blocks.items())]


def _stand(areas: list[dict[str, Any]], metres: float) -> None:
    """Mark each area that is drawn again in the same place, or drawn inside another; ``areas`` are largest first. A hatch that
    fills an outline but for its holes is the net area of that outline, and stands in its place."""
    def same(a: float, b: float) -> bool:
        return abs(a - b) <= 1e-3 * b

    def one_place(row: dict[str, Any], other: dict[str, Any]) -> bool:
        box = max(row["bbox_m"][2] - row["bbox_m"][0], row["bbox_m"][3] - row["bbox_m"][1])
        return all(abs(a - b) <= 1e-3 * box + 2e-3 for a, b in zip(row["bbox_m"], other["bbox_m"]))

    shapes = []
    for row in areas:
        whole: Any = Polygon()
        for loop in row["_at"]:  # an outline in an outline is a hole
            part = Polygon([(p.x, p.y) for p in loop])
            whole = whole.symmetric_difference(part if part.is_valid else shapely.make_valid(part))
        shapes.append(whole)
    tree = STRtree(shapes)
    for i, row in enumerate(areas):
        for j in sorted(int(k) for k in tree.query(shapes[i])):
            if j >= i or not shapes[i].area:
                break
            other = areas[j]
            if same(other["_area"], row["_area"]) and one_place(row, other):
                row["repeats"] = other.get("repeats", j)
                row.pop("inside", None)
                break
            if "repeats" not in other and shapes[j].intersection(shapes[i]).area > 0.999 * shapes[i].area:
                row["inside"] = j  # the last one found is the smallest that holds it
    for i, row in enumerate(areas):
        j = row.get("inside")
        if j is None or not row.get("holes") or "holes" in areas[j] or "net_area_in" in areas[j]:
            continue
        outer = max(Polygon([(p.x, p.y) for p in loop]).area for loop in row["_at"]) * metres * metres
        if same(outer, areas[j]["_area"]) and one_place(row, areas[j]):
            areas[j]["net_area_in"] = i
            row.pop("inside")
            if "inside" in areas[j]:
                row["inside"] = areas[j]["inside"]
            for other in areas:
                if other is not row and other.get("inside") == j:
                    other["inside"] = i
