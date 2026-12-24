"""geometry_engine — exact clash and clearance from one pass over IFC meshes.

WHY THIS EXISTS
The Fork's existing detector compares axis-aligned bounding boxes. Its own
output says so:

    "basic (bounding-box - not geometric intersection. Verify critical
     clashes in Navisworks Clash Detective or Solibri)"

An AABB is the smallest upright box containing a shape. For a diagonal pipe
or a sloped duct the box is mostly empty air, so two services whose boxes
overlap frequently do not touch. That is a false positive, and a coordination
report full of them is worse than none: the engineer stops reading it.

This block replaces the DECISION while keeping the AABB as a cheap pre-filter.
Boxes are used to discard pairs that provably cannot touch; every surviving
pair is then tested on real triangle meshes.

ONE ENGINE, TWO OUTPUTS -- the order's requirement, and it falls out of the
geometry rather than being bolted on:

    overlap volume > 0        -> CLASH        (solids interpenetrate)
    overlap volume == 0 and
      min distance < rule     -> CLEARANCE    (no touch, too close to build,
                                               maintain, or insulate)

Both come from the same mesh pair, so a clash and a clearance violation can
never disagree about where the elements are.

READS   IFC file path; element pairs; a clearance rule table (block 2).
WRITES  a findings list -- one record per pair, with the measurement that
        produced it and the rule that judged it.
NEVER   writes to the IFC model, or to any authoring tool. Read-only on
        geometry, always. The original file is opened and closed; nothing
        is saved back. Resolution belongs to model_clone (block 5).

HONEST LIMITS, stated because a clash engine that overstates itself is the
thing this replaces:
  * IfcOpenShell must produce a mesh. Elements with no geometry
    (annotations, spaces, some proxies) are reported as skipped, not as
    clean. Silence is not a pass.
  * Exact boolean intersection needs a watertight mesh and the manifold3d
    backend. Where either is missing the pair falls back to a surface
    intersection test, which detects touching but cannot measure penetration
    depth. The record says which method judged it -- never assume.
"""
from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field, asdict
from typing import Any, Iterable, Sequence

logger = logging.getLogger(__name__)

# Method labels. These travel in the output so a reader always knows how a
# finding was judged, and can discount it accordingly.
METHOD_EXACT = "exact_boolean"          # penetration volume measured
METHOD_SURFACE = "surface_intersection"  # touch proven, depth unknown
METHOD_DISTANCE = "min_distance"         # no touch; separation measured
METHOD_SKIPPED = "no_geometry"           # could not be judged at all

KIND_CLASH = "clash"
KIND_CLEARANCE = "clearance"
KIND_CLEAR = "clear"
KIND_UNJUDGED = "unjudged"


@dataclass
class Finding:
    """One judged pair. ``rule_id`` is None for a hard clash: solids that
    interpenetrate are a clash under any rule, so none is cited."""

    element_a: str
    element_b: str
    kind: str
    method: str
    distance_m: float | None = None
    penetration_volume_m3: float | None = None
    rule_id: str | None = None
    required_clearance_m: float | None = None
    category_a: str | None = None
    category_b: str | None = None
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class GeometryResult:
    findings: list[Finding] = field(default_factory=list)
    pairs_tested: int = 0
    pairs_prefiltered: int = 0
    elements_without_geometry: list[str] = field(default_factory=list)
    exact_backend_available: bool = False

    def as_dict(self) -> dict[str, Any]:
        return {
            "findings": [f.as_dict() for f in self.findings],
            "pairs_tested": self.pairs_tested,
            "pairs_prefiltered": self.pairs_prefiltered,
            "elements_without_geometry": self.elements_without_geometry,
            "exact_backend_available": self.exact_backend_available,
            "counts": {
                KIND_CLASH: sum(1 for f in self.findings if f.kind == KIND_CLASH),
                KIND_CLEARANCE: sum(1 for f in self.findings if f.kind == KIND_CLEARANCE),
                KIND_UNJUDGED: sum(1 for f in self.findings if f.kind == KIND_UNJUDGED),
            },
        }


def exact_backend_available() -> bool:
    """True when boolean intersection can measure penetration volume.

    Reported in every result. Without it findings degrade to surface
    intersection, which is still a real clash but carries no depth -- and a
    consumer ranking by severity must know the difference.
    """
    try:
        import manifold3d  # noqa: F401
    except Exception as exc:
        logging.getLogger(__name__).debug("manifold3d unavailable; exact backend degraded: %s", exc)
        return False
    try:
        import trimesh  # noqa: F401
    except Exception as exc:
        logging.getLogger(__name__).debug("trimesh unavailable; exact backend degraded: %s", exc)
        return False
    return True


def aabb_overlaps(box_a: Sequence[float], box_b: Sequence[float], pad: float = 0.0) -> bool:
    """Cheap pre-filter. Boxes are (minx,miny,minz,maxx,maxy,maxz).

    ``pad`` is the largest clearance rule in play: boxes no further apart than
    that along every axis still count as overlapping, so a pair that is far
    apart in box terms cannot hide a clearance violation. Without the pad this
    filter would discard exactly the near-miss pairs the clearance check exists
    to find -- the pre-filter would silently defeat half the engine. A corner or
    a pad that is no finite number is refused: compared, it would read "apart".
    """
    if not all(math.isfinite(n) for n in (*box_a, *box_b, pad)):
        raise ValueError("box_a, box_b and pad are finite numbers in metres")
    ax0, ay0, az0, ax1, ay1, az1 = box_a
    bx0, by0, bz0, bx1, by1, bz1 = box_b
    # bool() is not cosmetic: bounds arrive as numpy floats, so the comparison
    # chain yields numpy.bool_, which fails `is True` and does not JSON
    # serialise. Callers must get a real Python bool.
    return bool(
        ax0 - pad <= bx1 and bx0 - pad <= ax1
        and ay0 - pad <= by1 and by0 - pad <= ay1
        and az0 - pad <= bz1 and bz0 - pad <= az1
    )


def _mesh_pair_measure(mesh_a, mesh_b) -> tuple[str, float | None, float | None]:
    """Return (method, penetration_volume, min_distance) for two meshes.

    Tries the strongest available evidence first and says which it used.
    """
    # 1. Exact boolean: measures HOW MUCH two solids interpenetrate.
    if exact_backend_available():
        try:
            if mesh_a.is_watertight and mesh_b.is_watertight:
                inter = mesh_a.intersection(mesh_b)
                vol = float(getattr(inter, "volume", 0.0) or 0.0)
                if vol > 0:
                    return METHOD_EXACT, vol, 0.0
                # Watertight, no volume -> genuinely apart. Measure the gap.
                d = _min_distance(mesh_a, mesh_b)
                return METHOD_DISTANCE, 0.0, d
        except Exception:  # noqa: BLE001 -- fall through to a weaker method
            logger.debug("boolean intersection failed; falling back", exc_info=True)

    # 2. Surface intersection: proves contact without needing watertightness.
    try:
        if _surfaces_intersect(mesh_a, mesh_b):
            return METHOD_SURFACE, None, 0.0
    except Exception:  # noqa: BLE001
        logger.debug("surface intersection test failed", exc_info=True)

    # 3. Separation.
    try:
        return METHOD_DISTANCE, 0.0, _min_distance(mesh_a, mesh_b)
    except Exception:  # noqa: BLE001
        logger.debug("distance query failed", exc_info=True)
        return METHOD_SKIPPED, None, None


#: So many pairs are looked at in one step, to keep the memory small.
_PAIRS_AT_ONCE = 200_000


def _min_distance(mesh_a, mesh_b) -> float:
    """Shortest distance between two surfaces, in metres.

    Between two triangles it lies either between a corner of one and the face
    of the other, or between an edge of each. All of these are measured: from
    corner to corner alone, a post 50 mm above a wide slab is metres away.
    """
    import numpy as np

    (points_a, faces_a), (points_b, faces_b) = _arrays(mesh_a), _arrays(mesh_b)
    box_a, box_b = _box_of(points_a), _box_of(points_b)
    # No more than this, so only the parts that near the other box matter.
    near = points_a[np.argmin(_to_box(points_a[:, None], box_b))]
    most = float(np.min(np.linalg.norm(points_b - near, axis=1)))
    near_a, near_b = faces_a[_to_box(faces_a, box_b) <= most], faces_b[_to_box(faces_b, box_a) <= most]
    corners_a, corners_b = points_a[_to_box(points_a[:, None], box_b) <= most], points_b[_to_box(points_b[:, None], box_a) <= most]
    return min(
        most,
        _least(_corner_to_face, corners_a, near_b),
        _least(_corner_to_face, corners_b, near_a),
        _least(_edge_to_edge, _edges(near_a), _edges(near_b)),
    )


def _arrays(mesh):
    """The corners in use, and the triangles as their three corners."""
    import numpy as np

    points = np.asarray(mesh.vertices, dtype=float)
    faces = np.asarray(mesh.faces, dtype=int)
    if points.ndim != 2 or points.shape[1:] != (3,) or faces.ndim != 2 or faces.shape[1:] != (3,) or not len(faces) or not np.isfinite(points).all():
        raise ValueError("a mesh needs vertices [x, y, z] and faces of three vertex numbers")
    return points[np.unique(faces)], points[faces]


def _box_of(points):
    return points.min(axis=0), points.max(axis=0)


def _to_box(parts, box):
    """How far the box around each part lies from another box; never more than the parts' own distance."""
    import numpy as np

    low, high = parts.min(axis=1), parts.max(axis=1)
    return np.linalg.norm(np.maximum(0.0, np.maximum(box[0] - high, low - box[1])), axis=1)


def _edges(faces):
    import numpy as np

    return np.concatenate([faces[:, [0, 1]], faces[:, [1, 2]], faces[:, [2, 0]]])


def _least(measure, ones, others) -> float:
    if not len(ones) or not len(others):
        return math.inf
    step = max(1, _PAIRS_AT_ONCE // len(others))
    return min(float(measure(ones[i:i + step], others).min()) for i in range(0, len(ones), step))


def _dot(a, b):
    return (a * b).sum(axis=-1)


def _corner_to_face(points, faces):
    """Distance of every point to every triangle."""
    import numpy as np

    p, (a, b, c) = points[:, None], (faces[None, :, k] for k in range(3))
    normal = np.cross(b - a, c - a)
    size = _dot(normal, normal)
    over = size > 0
    for one, two in ((a, b), (b, c), (c, a)):
        over = over & (_dot(np.cross(two - one, p - one), normal) >= 0)
    out = np.minimum.reduce([_point_to_segment(p, one, two) for one, two in ((a, b), (b, c), (c, a))])
    height = np.abs(_dot(p - a, normal)) / np.sqrt(np.where(size > 0, size, 1.0))
    return np.where(over, np.minimum(height, out), out)


def _point_to_segment(p, a, b):
    import numpy as np

    along = b - a
    length = _dot(along, along)
    t = np.clip(_dot(p - a, along) / np.where(length > 0, length, 1.0), 0.0, 1.0)
    return np.linalg.norm(p - a - t[..., None] * along, axis=-1)


def _edge_to_edge(ones, others):
    """Distance of every edge to every edge: at an end of one of them, or where both lines are nearest."""
    import numpy as np

    a, b, c, d = ones[:, None, 0], ones[:, None, 1], others[None, :, 0], others[None, :, 1]
    out = np.minimum.reduce([_point_to_segment(a, c, d), _point_to_segment(b, c, d), _point_to_segment(c, a, b), _point_to_segment(d, a, b)])
    u, v, w = b - a, d - c, a - c
    uu, uv, vv, uw, vw = _dot(u, u), _dot(u, v), _dot(v, v), _dot(u, w), _dot(v, w)
    apart = uu * vv - uv * uv
    crossing = apart > 1e-12 * uu * vv  # not parallel
    safe = np.where(crossing, apart, 1.0)
    s, t = (uv * vw - vv * uw) / safe, (uu * vw - uv * uw) / safe
    inside = crossing & (s >= 0) & (s <= 1) & (t >= 0) & (t <= 1)
    return np.where(inside, np.minimum(out, np.linalg.norm(w + s[..., None] * u - t[..., None] * v, axis=-1)), out)


def _edge_through_face(edges, faces):
    """0 where an edge goes through a triangle, 1 where it does not."""
    import numpy as np

    start, along = edges[:, None, 0], (edges[:, 1] - edges[:, 0])[:, None]
    a, one, two = faces[None, :, 0], (faces[:, 1] - faces[:, 0])[None], (faces[:, 2] - faces[:, 0])[None]
    h = np.cross(along, two)
    det = _dot(one, h)
    meets = np.abs(det) > 1e-15
    safe = np.where(meets, det, 1.0)
    s = start - a
    q = np.cross(s, one)
    u, v, t = _dot(s, h) / safe, _dot(along, q) / safe, _dot(two, q) / safe
    return np.where(meets & (u >= 0) & (v >= 0) & (u + v <= 1) & (t >= 0) & (t <= 1), 0.0, 1.0)


def _is_inside(points, faces) -> bool:
    """Is any of the points enclosed by the triangles? By the solid angle they fill, which holds for a mesh with a small hole too."""
    import numpy as np

    step = max(1, _PAIRS_AT_ONCE // len(faces))
    for i in range(0, len(points), step):
        a, b, c = (faces[None, :, k] - points[i:i + step, None] for k in range(3))
        la, lb, lc = (np.linalg.norm(x, axis=-1) for x in (a, b, c))
        below = la * lb * lc + _dot(a, b) * lc + _dot(b, c) * la + _dot(c, a) * lb
        turns = np.arctan2(_dot(a, np.cross(b, c)), below).sum(axis=1) / (2 * np.pi)
        if bool((np.abs(turns) > 0.5).any()):
            return True
    return False


def _surfaces_intersect(mesh_a, mesh_b) -> bool:
    """Do the two surfaces cross, or does one element lie inside the other?"""
    (points_a, faces_a), (points_b, faces_b) = _arrays(mesh_a), _arrays(mesh_b)
    box_a, box_b = _box_of(points_a), _box_of(points_b)
    if not aabb_overlaps([*box_a[0], *box_a[1]], [*box_b[0], *box_b[1]]):
        return False
    near_a, near_b = faces_a[_to_box(faces_a, box_b) == 0], faces_b[_to_box(faces_b, box_a) == 0]
    if _least(_edge_through_face, _edges(near_a), near_b) == 0 or _least(_edge_through_face, _edges(near_b), near_a) == 0:
        return True
    return _is_inside(points_a, faces_b) or _is_inside(points_b, faces_a)


def judge_pair(
    element_a: str,
    element_b: str,
    mesh_a,
    mesh_b,
    required_clearance_m: float | None = None,
    rule_id: str | None = None,
    category_a: str | None = None,
    category_b: str | None = None,
) -> Finding:
    """Judge one element pair. The single decision point of this block.

    A clearance that is no number of metres is refused: against it every pair
    would be clear.

    Precedence is deliberate: interpenetration is a clash regardless of any
    clearance rule, so it is decided first and cites no rule. Only elements
    that do NOT touch are measured against a clearance requirement.
    """
    if required_clearance_m is not None and (isinstance(required_clearance_m, bool) or not isinstance(required_clearance_m, (int, float)) or not 0 <= required_clearance_m < math.inf):
        raise ValueError("required_clearance_m must be a number of metres, 0 or more")
    method, penetration, distance = _mesh_pair_measure(mesh_a, mesh_b)

    if method == METHOD_SKIPPED:
        return Finding(
            element_a, element_b, KIND_UNJUDGED, method,
            category_a=category_a, category_b=category_b,
            note="geometry unavailable for at least one element; not judged clean",
        )

    if method in (METHOD_EXACT, METHOD_SURFACE) and (penetration is None or penetration > 0):
        return Finding(
            element_a, element_b, KIND_CLASH, method,
            distance_m=0.0, penetration_volume_m3=penetration,
            category_a=category_a, category_b=category_b,
            note=None if method == METHOD_EXACT
            else "contact proven; penetration depth not measurable without a watertight mesh",
        )

    if required_clearance_m is not None and distance is not None and distance < required_clearance_m:
        return Finding(
            element_a, element_b, KIND_CLEARANCE, METHOD_DISTANCE,
            distance_m=distance, penetration_volume_m3=0.0,
            rule_id=rule_id, required_clearance_m=required_clearance_m,
            category_a=category_a, category_b=category_b,
        )

    return Finding(
        element_a, element_b, KIND_CLEAR, METHOD_DISTANCE,
        distance_m=distance, penetration_volume_m3=0.0,
        rule_id=rule_id, required_clearance_m=required_clearance_m,
        category_a=category_a, category_b=category_b,
    )

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock


# --------------------------------------------------------------------------
# Store block wrapper (generated by the mep_coordination port)
# --------------------------------------------------------------------------

_BLOCK_ID = "geometry_engine"


def _envelope(status, result=None, error=None, detail=None):
    return {
        "block_id": _BLOCK_ID,
        "status": status,
        "result": result,
        "error": error,
        "detail": detail,
    }


class _Mesh:
    """A mesh from a record where the geometry package is not installed: contact and distance are measured, depth is not."""

    is_watertight = False

    def __init__(self, vertices, faces):
        import numpy as np

        self.vertices, self.faces = np.asarray(vertices, dtype=float), np.asarray(faces, dtype=int)
        self.bounds = np.array([self.vertices.min(axis=0), self.vertices.max(axis=0)])


def _mesh_from(record: Any) -> Any:
    """A mesh as it comes through a request: {"vertices": [[x, y, z]], "faces": [[0, 1, 2]]}, in metres."""
    if not isinstance(record, dict):
        return record
    if not record.get("vertices") or not record.get("faces"):
        raise ValueError("a mesh is {vertices: [[x, y, z], ...], faces: [[0, 1, 2], ...]} in metres")
    count, faces = len(record["vertices"]), record["faces"]
    if any(len(face) != 3 or not all(isinstance(n, int) and 0 <= n < count for n in face) for face in faces):
        raise ValueError("each face of a mesh is three numbers of its vertices")
    try:
        import trimesh
    except ImportError:
        return _Mesh(record["vertices"], faces)
    return trimesh.Trimesh(vertices=record["vertices"], faces=faces)


class GeometryEngineBlock(UniversalBlock):
    """Exact clash and clearance measurement from one pass over IFC meshes: AABB pre-filter, then triangle-mesh judgement (CLASH vs CLEARANCE)."""

    name = "geometry_engine"
    version = "1.0.0"
    description = (
        "Judges one pair of element meshes: clash, clearance violation or clear, with the shortest distance between the two surfaces in metres and the way it was measured. "
        "How deep two solids run into each other is measured only for closed meshes where trimesh and manifold3d are installed. It reads no IFC file itself; meshes come "
        "as objects or as {vertices, faces} in metres."
    )
    layer = 3
    tags = ['mep', 'construction', 'coordination', 'geometry']
    requires = []

    default_config = {}

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": "{...}",
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "status", "type": "string", "label": "Status"},
                {"name": "result", "type": "json", "label": "Result"},
                {"name": "error", "type": "string", "label": "Error"},
                {"name": "detail", "type": "json", "label": "Detail"},
            ],
        },
    }

    _ACTIONS = {'judge': ('judge_pair', ['element_a', 'element_b', 'mesh_a', 'mesh_b', 'required_clearance_m', 'rule_id', 'category_a', 'category_b']), 'aabb_overlaps': ('aabb_overlaps', ['box_a', 'box_b', 'pad']), 'backend': ('exact_backend_available', [])}

    async def process(self, input_data, params=None):
        """Dispatch to the module function for the requested action."""
        payload = one_call(input_data, params)
        action = str(payload.get("action", "judge")).lower()
        spec = self._ACTIONS.get(action)
        if spec is None:
            return _envelope(
                "error",
                error="unknown action: {action}".format(action=action),
                detail={"known": sorted(self._ACTIONS)},
            )
        fn_name, arg_names = spec
        fn = globals()[fn_name]
        try:
            kwargs = {k: _mesh_from(payload[k]) if k in ("mesh_a", "mesh_b") else payload[k] for k in arg_names if k in payload}
            result = fn(**kwargs)
            if isinstance(result, Finding):
                result = result.as_dict()
        except TypeError as exc:
            return _envelope(
                "error",
                error="missing or invalid arguments: {exc}".format(exc=exc),
                detail={"required": list(arg_names)},
            )
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope(
                "error", error=str(exc), detail={"type": type(exc).__name__}
            )
        return _envelope("ok", result)

    async def execute(self, input_data, params=None):
        """This block's own envelope, with the shared base around the call."""
        answer = (await super().execute(input_data, params))["result"]
        if isinstance(answer, dict) and "block_id" in answer:
            return answer
        why = answer if isinstance(answer, dict) else {}
        return _envelope("error", error=str(why.get("error") or "the call failed"), detail={"kind": why.get("error_kind")})
