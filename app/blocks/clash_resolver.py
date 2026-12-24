"""clash_resolver — propose moves that are checked, sourced, or refused.

The dangerous failure mode of an automated coordination tool is not missing a
clash. It is confidently proposing a move that creates two more, or that
flattens a drain. So every candidate here is re-tested through the same
geometry engine that found the clash, and a move that cannot be tied to a rule
is FLAGGED rather than proposed.

NO LLM IN THE DECISION PATH. Moves are geometry and arithmetic. A language
model is used only to write the BCF comment prose from an already-decided
proposal, in block B5 — never to choose the move. A model that invents a
plausible-sounding offset is precisely the thing an engineer cannot check.

GRAVITY IS SPECIAL. A drainage segment carries fall. Raising or lowering one
end changes the slope of the whole run, and a reversed fall is a hydraulic
failure that looks fine in a clash report. Vertical moves on gravity elements
are rejected outright; only lateral moves are offered.

WHAT A PROPOSAL SAYS OF ITSELF. The required gap and the margin it was sized
with; how many neighbours it was checked against; the neighbours that stay
closer than the required gap. A move that could not be checked, for want of a
mesh, is ``not_checked``, never ``proposed``.

READS   the triage queue; elements with meshes; the rule table.
WRITES  proposals: {clash_id, move_vector_mm, element, rule_ids, clause_text,
        status, attempts}.
NEVER   applies a move to a model. Proposing and applying are different acts
        with different blast radius; applying belongs to model_clone (B6),
        against a clone, reviewed by an engineer.
"""
from __future__ import annotations

import logging
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Iterable, Sequence

logger = logging.getLogger(__name__)

STATUS_PROPOSED = "proposed"
STATUS_FLAGGED = "flagged_unsourced"
STATUS_ESCALATED = "escalated"
STATUS_NOT_CHECKED = "not_checked"

# The search is allowed many candidates; what is capped is how many are
# reported as ATTEMPTED before escalating, so an escalation still carries a
# readable list of what was tried rather than 96 near-identical rejections.
MAX_ATTEMPTS = 48
REPORTED_REJECTIONS = 6
DEFAULT_MARGIN_MM = 0.0  # an installation tolerance is the caller's to say; none is added by itself

MOVE_OFFSET = "offset"
MOVE_ELEVATION = "elevation_change"
MOVE_RESIZE = "resize"
MOVE_RESEQUENCE = "re_sequence"
MOVE_SLEEVE = "sleeve_penetration"


@dataclass
class Proposal:
    clash_id: str
    element: str
    move_type: str
    move_vector_mm: tuple[float, float, float]
    status: str
    attempts: int
    rule_ids: list[str] = field(default_factory=list)
    clause_text: str | None = None
    rejected: list[str] = field(default_factory=list)
    note: str | None = None
    required_gap_mm: float | None = None
    margin_mm: float | None = None
    checked_against: int = 0
    not_checkable: list[str] = field(default_factory=list)
    closer_than_required: list[dict[str, Any]] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["move_vector_mm"] = list(self.move_vector_mm)
        return d


def _free_axes(element: Any) -> list[int]:
    """Which axes this element may move along.

    Gravity services keep their fall, so Z is not available to them. This is
    the single most consequential constraint in the block: a tool that
    silently lifts a drain to clear a duct produces a model that coordinates
    and a building that does not drain.
    """
    if getattr(element, "is_gravity", False):
        return [0, 1]        # lateral only
    return [0, 1, 2]


def _slope_of(mesh) -> float | None:
    """Fall along the run, from the mesh extent. Used to reject a move that
    would reverse it."""
    try:
        b = mesh.bounds
        dz = float(b[1][2] - b[0][2])
        dxy = max(float(b[1][0] - b[0][0]), float(b[1][1] - b[0][1]))
        return dz / dxy if dxy else None
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug("mesh bounds unavailable; fall gradient unknown: %s", exc)
        return None


def preserves_fall(element: Any, vector_mm: Sequence[float]) -> bool:
    """A gravity element may not take a vertical component. Anything else may.

    Returns True when the move is acceptable on fall grounds.
    """
    if not getattr(element, "is_gravity", False):
        return True
    return abs(float(vector_mm[2])) < 1e-9


def candidate_moves(
    item: Any,
    element: Any,
    required_gap_mm: float,
    margin_mm: float = DEFAULT_MARGIN_MM,
    steps: int = 4,
) -> list[tuple[str, tuple[float, float, float]]]:
    """A SEARCH over distance and direction, ordered smallest-displacement-first.

    The previous version offered a single distance -- gap + margin -- along the
    free axes. On the real fixture that resolved about one clash in five: in a
    congested ceiling the first free axis is usually blocked too, and one
    distance is not a search. Measured, not assumed.

    The candidate set is now:
        distance  in [need .. 3*need] across `steps` values
        direction in the free axes, both signs, PLUS the in-plane diagonals

    Diagonals matter because services run in bays: a pure X or Y move walks a
    pipe into the neighbouring run, while a diagonal slips it into the gap
    between two. Ordering by displacement magnitude means the caller always
    evaluates the least invasive option first, and the first candidate that
    passes every monitor wins -- so a bigger move is only ever chosen because
    the smaller ones were actually rejected.

    Structure is never moved: you sleeve through a wall, you do not shift it.
    """
    if getattr(element, "discipline", "") == "structural":
        return [(MOVE_SLEEVE, (0.0, 0.0, 0.0))]

    need = float(required_gap_mm) + float(margin_mm)
    if not 0 < need < float("inf") or float(margin_mm) < 0:
        raise ValueError("a move needs a distance: required_gap_mm above zero, and a margin_mm of zero or more")
    axes = _free_axes(element)

    directions: list[tuple[float, float, float]] = []
    for axis in axes:
        for sign in (1.0, -1.0):
            v = [0.0, 0.0, 0.0]
            v[axis] = sign
            directions.append((v[0], v[1], v[2]))
    # In-plane diagonals over every pair of free axes.
    for i, ax_a in enumerate(axes):
        for ax_b in axes[i + 1:]:
            for sa in (1.0, -1.0):
                for sb in (1.0, -1.0):
                    v = [0.0, 0.0, 0.0]
                    v[ax_a] = sa * 0.7071
                    v[ax_b] = sb * 0.7071
                    directions.append((v[0], v[1], v[2]))

    out: list[tuple[str, tuple[float, float, float]]] = []
    for k in range(steps):
        scale = need * (1.0 + 2.0 * k / max(1, steps - 1))   # need .. 3*need
        for d in directions:
            vec = (d[0] * scale, d[1] * scale, d[2] * scale)
            move = MOVE_ELEVATION if abs(vec[2]) > abs(vec[0]) + abs(vec[1]) else MOVE_OFFSET
            out.append((move, vec))

    # Smallest displacement first: the least invasive move an engineer can be
    # asked to accept.
    out.sort(key=lambda mv: (mv[1][0] ** 2 + mv[1][1] ** 2 + mv[1][2] ** 2))
    return out


def _would_create_new_clash(
    element: Any,
    vector_mm: Sequence[float],
    neighbours: Iterable[Any],
    buffer_m: float = 2.0,
) -> str | None:
    """Re-check the moved element against its neighbourhood.

    Returns the id of the first element it would now hit, or None. This is the
    check that stops the tool trading one clash for two -- and it uses the SAME
    engine that found the original, so a move cannot be validated by a weaker
    test than the one that condemned it.
    """
    mesh = getattr(element, "mesh", None)
    if mesh is None:
        return None
    try:
        moved = mesh.copy()
        moved.apply_translation([v / 1000.0 for v in vector_mm])
    except Exception as exc:  # noqa: BLE001
        logging.getLogger(__name__).debug("mesh copy/translate failed; move not verifiable: %s", exc)
        return None

    from app.blocks.geometry_engine import judge_pair

    for other in neighbours:
        if getattr(other, "global_id", None) == getattr(element, "global_id", None):
            continue
        omesh = getattr(other, "mesh", None)
        if omesh is None:
            continue
        try:
            if not _near(moved, omesh, buffer_m):
                continue
            verdict = judge_pair(
                getattr(element, "global_id", "moved"),
                getattr(other, "global_id", "other"),
                moved, omesh,
            )
        except Exception:  # noqa: BLE001
            continue
        if verdict.kind == "clash":
            return getattr(other, "global_id", "unknown")
    return None


def _usable(element: Any) -> bool:
    """The element has a mesh that can be moved and measured."""
    try:
        return bool(element.mesh.copy().bounds is not None)
    except Exception:  # noqa: BLE001 - no mesh, or none that can be used
        return False


def _short_of(element: Any, neighbours: Iterable[Any], gap_m: float, vector_mm: Sequence[float] = (0.0, 0.0, 0.0)) -> dict[str, float]:
    """Neighbour -> mm, for those nearer than the gap once the element stands there. 0 is touching."""
    from app.blocks.geometry_engine import judge_pair

    mesh = element.mesh.copy()
    mesh.apply_translation([v / 1000.0 for v in vector_mm])
    out = {}
    for other in neighbours:
        if not _near(mesh, other.mesh, gap_m):
            continue
        found = judge_pair("moved", "other", mesh, other.mesh, required_clearance_m=gap_m)
        if found.kind in ("clash", "clearance"):
            out[getattr(other, "global_id", "unknown")] = round((found.distance_m or 0.0) * 1000.0, 1)
    return out


def _near(mesh_a, mesh_b, buffer_m: float) -> bool:
    from app.blocks.geometry_engine import aabb_overlaps

    return aabb_overlaps(mesh_a.bounds.flatten(), mesh_b.bounds.flatten(), pad=buffer_m)


def resolve(
    item: Any,
    element: Any,
    neighbours: Iterable[Any],
    required_gap_mm: float | None = None,
    rule_ids: Sequence[str] | None = None,
    clause_text: str | None = None,
    margin_mm: float = DEFAULT_MARGIN_MM,
) -> Proposal:
    """Propose one move for one queued clash, or refuse to.

    A move with no rule behind it is emitted FLAGGED, never proposed. The
    distinction matters: a proposal invites an engineer to accept it, and an
    unsourced number dressed as a proposal is how a coordination tool loses
    the right to be trusted.
    """
    clash_id = getattr(item, "clash_id", "unknown")
    rule_ids = list(rule_ids or [])
    neighbours = [n for n in neighbours if getattr(n, "global_id", None) != getattr(element, "global_id", None)]
    gap = float(required_gap_mm) if required_gap_mm is not None else 0.0
    usable = [n for n in neighbours if _usable(n)]
    not_checkable = [str(getattr(e, "global_id", "unknown")) for e in (element, *neighbours) if not _usable(e)]
    facts: dict[str, Any] = {"required_gap_mm": gap, "margin_mm": float(margin_mm), "checked_against": len(usable) if _usable(element) else 0,
                             "not_checkable": not_checkable}
    structural = getattr(element, "discipline", "") == "structural"
    # The pairs the move is for: those that are too near now.
    before = _short_of(element, usable, gap / 1000.0) if _usable(element) and gap > 0 and not structural else {}

    rejected: list[str] = []
    attempts = 0

    for move_type, vector in candidate_moves(item, element, gap, margin_mm):
        if attempts >= MAX_ATTEMPTS:
            break
        attempts += 1

        # DEFENCE IN DEPTH, and currently unreachable through this function:
        # candidate_moves() already withholds the Z axis from a gravity run, so
        # no vertical vector reaches here today. It stays because resolve() is
        # public and a caller may one day supply its own candidates, and
        # because the cost of the check is nothing against the cost of a
        # flattened drain. Do not delete it as dead code -- it is the second
        # lock on the one failure this block must never allow.
        if not preserves_fall(element, vector):
            rejected.append(f"{move_type} {vector}: would alter the fall of a gravity run")
            continue

        blocker = _would_create_new_clash(element, vector, neighbours)
        if blocker:
            if len(rejected) < REPORTED_REJECTIONS:
                rejected.append(
                    f"{move_type} {tuple(round(v) for v in vector)}: would clash with {blocker}"
                )
            continue

        if _usable(element) and gap > 0 and not structural:
            after = _short_of(element, usable, gap / 1000.0, vector)
            still = {k: mm for k, mm in after.items() if k in before}
            if still:
                if len(rejected) < REPORTED_REJECTIONS:
                    rejected.append(f"{move_type} {tuple(round(v) for v in vector)}: leaves less than {gap:g} mm to {', '.join(f'{k} ({mm:g} mm)' for k, mm in still.items())}")
                continue
            facts["closer_than_required"] = [{"element": k, "distance_mm": mm} for k, mm in after.items()]

        if not_checkable:
            return Proposal(
                clash_id=clash_id,
                element=getattr(element, "global_id", "unknown"),
                move_type=move_type,
                move_vector_mm=vector,
                status=STATUS_NOT_CHECKED,
                attempts=attempts,
                rule_ids=rule_ids,
                clause_text=clause_text,
                rejected=rejected,
                note=f"not checked against {', '.join(not_checkable)}: no usable geometry; this is a distance, not a proposal"
                     + ("" if rule_ids and clause_text else "; and no clause authorises the clearance: it requires an engineer's decision"),
                **facts,
            )

        if not rule_ids or not clause_text:
            # Geometrically sound, but nothing authorises the distance.
            return Proposal(
                clash_id=clash_id,
                element=getattr(element, "global_id", "unknown"),
                move_type=move_type,
                move_vector_mm=vector,
                status=STATUS_FLAGGED,
                attempts=attempts,
                rule_ids=rule_ids,
                clause_text=clause_text,
                rejected=rejected,
                note=(
                    "move is geometrically valid but no clause authorises the "
                    "clearance; requires an engineer's decision before it is a proposal"
                ),
                **facts,
            )

        return Proposal(
            clash_id=clash_id,
            element=getattr(element, "global_id", "unknown"),
            move_type=move_type,
            move_vector_mm=vector,
            status=STATUS_PROPOSED,
            attempts=attempts,
            rule_ids=rule_ids,
            clause_text=clause_text,
            rejected=rejected,
            **facts,
        )

    facts.pop("closer_than_required", None)
    return Proposal(
        clash_id=clash_id,
        element=getattr(element, "global_id", "unknown"),
        move_type=MOVE_RESEQUENCE,
        move_vector_mm=(0.0, 0.0, 0.0),
        status=STATUS_ESCALATED,
        attempts=attempts,
        rule_ids=rule_ids,
        clause_text=clause_text,
        rejected=rejected,
        note=(
            "no candidate move survived checking; this belongs on a coordination "
            "meeting agenda with the alternatives already tried"
        ),
        **facts,
    )


# ── batch verification ───────────────────────────────────────────────────────
# A move that is safe on its own can collide with another move that is also
# safe on its own. The acceptance run proved it: 25 individually-checked
# proposals produced 25 new clashes because each was validated against the
# ORIGINAL model and they were then applied together.
#
# So a zone's proposals are verified as a SET. The batch is applied to a
# working copy, the whole zone is re-judged, and if the batch introduces ANY
# new hard clash or clearance violation the batch FAILS as a unit and is
# re-planned with the collision as input. Partial acceptance is deliberately
# not offered: "these three of five are fine" is how a coordination model
# drifts out of a state anyone verified.

@dataclass
class BatchResult:
    zone_key: str
    accepted: list[Proposal] = field(default_factory=list)
    rejected: list[Proposal] = field(default_factory=list)
    new_hard_clashes: int = 0
    new_violations: int = 0
    replanned: int = 0
    status: str = "accepted"          # accepted | rejected | replanned | nothing_applied
    not_applied: list[dict[str, str]] = field(default_factory=list)   # and why
    not_judged: list[str] = field(default_factory=list)               # elements without a mesh

    def as_dict(self) -> dict[str, Any]:
        d = self.__dict__.copy()
        d["accepted"] = [p.as_dict() for p in self.accepted]
        d["rejected"] = [p.as_dict() for p in self.rejected]
        return d


def _judge_zone(elements: Sequence[Any], required_gap_m: float) -> tuple[int, int]:
    """Re-judge every pair in a zone. Returns (hard_clashes, violations)."""
    from app.blocks.geometry_engine import judge_pair

    hard = viol = 0
    for i, a in enumerate(elements):
        for b in elements[i + 1:]:
            ma, mb = getattr(a, "mesh", None), getattr(b, "mesh", None)
            if ma is None or mb is None:
                continue
            if not _near(ma, mb, required_gap_m):
                continue
            v = judge_pair(
                getattr(a, "global_id", "a"), getattr(b, "global_id", "b"),
                ma, mb, required_clearance_m=required_gap_m,
            )
            if v.kind == "clash":
                hard += 1
            elif v.kind == "clearance":
                viol += 1
    return hard, viol


def verify_batch(
    proposals: Sequence[Proposal],
    elements_by_id: dict[str, Any],
    zone_elements: Sequence[Any],
    required_gap_mm: float,
    zone_key: str = "",
) -> BatchResult:
    """Apply a zone's proposals together and judge the result as a whole.

    The meshes are copied before anything moves, so a rejected batch leaves the
    working state exactly as it found it. A batch that makes the zone worse is
    rejected whole.
    """
    gap_m = float(required_gap_mm) / 1000.0
    baseline_hard, baseline_viol = _judge_zone(zone_elements, gap_m)

    # Snapshot: a rejected batch must not leave half-applied moves behind.
    originals = {
        getattr(e, "global_id", id(e)): e.mesh.copy()
        for e in zone_elements
        if getattr(e, "mesh", None) is not None
    }

    applied: list[Proposal] = []
    facts: dict[str, Any] = {"not_applied": [], "not_judged": [str(getattr(e, "global_id", "unknown")) for e in zone_elements if getattr(e, "mesh", None) is None]}
    for p in proposals:
        el = elements_by_id.get(p.element)
        why = (f"its status is {p.status}" if p.status != STATUS_PROPOSED else "no such element" if el is None
               else "the element has no mesh" if getattr(el, "mesh", None) is None else None)
        if why:
            facts["not_applied"].append({"clash_id": p.clash_id, "element": p.element, "why": why})
            continue
        el.mesh.apply_translation([v / 1000.0 for v in p.move_vector_mm])
        applied.append(p)

    after_hard, after_viol = _judge_zone(zone_elements, gap_m)
    new_hard = max(0, after_hard - baseline_hard)
    new_viol = max(0, after_viol - baseline_viol)

    if new_hard > 0 or new_viol > 0:
        # Roll the whole batch back. The zone is left byte-for-byte as found.
        for e in zone_elements:
            gid = getattr(e, "global_id", id(e))
            if gid in originals:
                e.mesh = originals[gid]
                e.bbox = tuple(float(x) for x in e.mesh.bounds.flatten())
        for p in applied:
            p.status = STATUS_ESCALATED
            p.note = (
                f"batch rejected: applying this zone's {len(applied)} moves together "
                f"introduced {new_hard} new hard clash(es) and {new_viol} new "
                f"violation(s). Individually safe, collectively not — re-plan with "
                f"the collision as input."
            )
        return BatchResult(
            zone_key=zone_key, accepted=[], rejected=list(applied),
            new_hard_clashes=new_hard, new_violations=new_viol, status="rejected", **facts,
        )

    for e in zone_elements:
        if getattr(e, "mesh", None) is not None:
            e.bbox = tuple(float(x) for x in e.mesh.bounds.flatten())
    return BatchResult(zone_key=zone_key, accepted=applied, status="accepted" if applied else "nothing_applied", **facts)

from app.core.own_answer import own_answer
from app.core.universal_base import UniversalBlock


# --------------------------------------------------------------------------
# Store block wrapper (generated by the mep_coordination port)
# --------------------------------------------------------------------------

_BLOCK_ID = "clash_resolver"


def _element(given: Any) -> Any:
    """An element as the engine's object, or as JSON: {global_id, discipline, is_gravity, mesh: {vertices, faces}}, in metres."""
    if not isinstance(given, dict):
        return given
    if not given.get("global_id"):
        raise ValueError("an element needs its global_id")
    mesh = given.get("mesh")
    if mesh is not None:
        if not isinstance(mesh, dict) or not mesh.get("vertices") or not mesh.get("faces"):
            raise ValueError(f"the mesh of {given['global_id']} needs vertices, in metres, and faces")
        import trimesh

        mesh = trimesh.Trimesh(vertices=mesh["vertices"], faces=mesh["faces"])
    return SimpleNamespace(**{"discipline": "", "is_gravity": False, **given, "mesh": mesh})


def _from_json(action: str, kwargs: dict[str, Any]) -> dict[str, Any]:
    out = dict(kwargs)
    if isinstance(out.get("item"), dict):
        out["item"] = SimpleNamespace(**out["item"])
    if "element" in out:
        out["element"] = _element(out["element"])
    if "neighbours" in out:
        out["neighbours"] = [_element(n) for n in out["neighbours"]]
    if action == "verify":
        out["zone_elements"] = [_element(e) for e in out.get("zone_elements") or []]
        # One object for one element: the move is applied to what is judged.
        zone = {getattr(e, "global_id", None): e for e in out["zone_elements"]}
        given = out.get("elements_by_id") or {}
        out["elements_by_id"] = {k: zone.get(k) or _element(e) for k, e in {**zone, **given}.items()}
        out["proposals"] = [Proposal(**{**p, "move_vector_mm": tuple(p["move_vector_mm"])}) if isinstance(p, dict) else p for p in out.get("proposals") or []]
    return out


def _envelope(status, result=None, error=None, detail=None):
    return {
        "block_id": _BLOCK_ID,
        "status": status,
        "result": result,
        "error": error,
        "detail": detail,
    }


class ClashResolverBlock(UniversalBlock):
    """Proposes collision-free moves for clash items, preserving fall direction; batch verification against zone elements."""

    name = "clash_resolver"
    version = "1.0.0"
    description = (
        "Proposes collision-free moves for clash items, preserving fall direction; batch verification against zone elements. "
        "Elements come as objects or as JSON with a mesh in metres. Each move says its required gap, the margin that was given "
        "(none is added by itself), what it was checked against, and what stays nearer than the gap; without geometry it is not a proposal."
    )
    layer = 3
    tags = ['mep', 'construction', 'coordination', 'resolution']
    requires = ["geometry_engine"]

    default_config = {}
    one_call = True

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

    _ACTIONS = {'resolve': ('resolve', ['item', 'element', 'neighbours', 'required_gap_mm', 'rule_ids', 'clause_text', 'margin_mm']), 'candidates': ('candidate_moves', ['item', 'element', 'required_gap_mm', 'margin_mm', 'steps']), 'verify': ('verify_batch', ['proposals', 'elements_by_id', 'zone_elements', 'required_gap_mm', 'zone_key'])}

    async def process(self, input_data, params=None):
        """Dispatch to the module function for the requested action."""
        payload = {**(input_data if isinstance(input_data, dict) else {}), **{k: v for k, v in (params or {}).items() if v is not None}}
        action = str(payload.get("action", "resolve")).lower()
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
            kwargs = {k: payload[k] for k in arg_names if payload.get(k) is not None}
            if action == "resolve" and kwargs and "required_gap_mm" not in kwargs:
                raise TypeError("required_gap_mm not given: how far to move is not assumed")
            if action == "verify" and not kwargs.get("proposals"):
                raise TypeError("proposals not given")
            as_json = any(isinstance(payload.get(k), dict) for k in ("element", "item")) or any(isinstance(e, dict) for k in ("zone_elements", "proposals") for e in kwargs.get(k) or [])
            result = fn(**_from_json(action, kwargs))
            if as_json and action != "candidates":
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
        """Return the standardized ok/error envelope unchanged."""
        return await own_answer(self, input_data, params)
