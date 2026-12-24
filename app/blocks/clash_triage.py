"""clash_triage — turn a pile of findings into a queue an engineer will work.

A raw clash run on a real model produces thousands of rows, most of them the
same conflict counted several times or an artefact of how the model was
assembled. A report like that is not used. This block does the three things
that make it usable: remove the duplicates, drop the noise, and put what is
left in the order the work actually happens.

The resolution order lives in order.yaml, not here, because it is an
engineering argument rather than an implementation detail. An engineer who
disagrees with it should be able to read the rationale and change the file
without touching Python.

READS   findings from geometry_engine; element metadata from ifc_loader;
        optionally a programme CSV of (zone, planned_install_date).
WRITES  a prioritised queue.
NEVER   drops a finding silently. Noise is counted and reported, and so is what
        was clear or could not be judged; a dropped row that nobody can see is
        indistinguishable from a missed one.

Findings and elements are objects of the sister blocks or their JSON records.
"""
from __future__ import annotations

import csv
import logging
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

logger = logging.getLogger(__name__)

KIND_HARD = "hard"
KIND_CLEARANCE = "clearance"
KIND_SOFT = "soft"
KIND_WORKFLOW = "workflow"

# Loaded from order.yaml. Kept as a module fallback so the block still runs
# when PyYAML is unavailable -- but the file is the source of record and the
# two are checked against each other by a test.
_DEFAULT_ORDER: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("gravity", ("drainage_storm", "drainage_foul")),
    ("ducted", ("ventilation",)),
    ("containment", ("electrical", "cable_tray", "containment")),
    ("pressurised", ("fire", "chilled_water", "heating", "potable_water", "gas_main")),
)

_FITTING_HINT = ("fitting", "bend", "elbow", "tee", "junction", "coupler", "reducer")


def _of(thing: Any, name: str, default: Any = None) -> Any:
    """One field of a sister block's object, or of its JSON record."""
    return thing.get(name, default) if isinstance(thing, dict) else getattr(thing, name, default)


@dataclass
class QueueItem:
    clash_id: str
    element_a: str
    element_b: str
    kind: str
    system_a: str
    system_b: str
    zone_key: str
    level: str
    severity_mm: float | None  # None: contact is proven and its depth is not known
    resolution_rank: int
    congestion: float = 0.0
    programme_date: str | None = None
    rule_id: str | None = None
    note: str | None = None

    def as_dict(self) -> dict[str, Any]:
        return self.__dict__.copy()


@dataclass
class TriageResult:
    queue: list[QueueItem] = field(default_factory=list)
    dropped_workflow: int = 0
    deduped: int = 0
    zones: dict[str, float] = field(default_factory=dict)
    clear: int = 0
    unjudged: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "queue": [q.as_dict() for q in self.queue],
            "dropped_workflow": self.dropped_workflow,
            "deduped": self.deduped,
            "clear": self.clear,
            "unjudged": self.unjudged,
            "zones": self.zones,
            "queue_length": len(self.queue),
        }


def load_order(path: str | Path | None = None, strict: bool = False) -> list[tuple[str, tuple[str, ...]]]:
    """Read order.yaml if it and PyYAML are available, else the fallback.

    The fallback is not a shortcut: this block must not fail closed on a
    missing optional dependency, because that would make the whole queue
    unavailable over a formatting library. ``strict``: a file the caller
    named that cannot be read is an error, never another order in its place.
    """
    p = Path(path) if path else Path(__file__).with_name("order.yaml")
    try:
        import yaml  # noqa: PLC0415
    except Exception:  # noqa: BLE001
        if strict:
            raise ValueError("the order file cannot be read: PyYAML is not installed") from None
        logger.debug("PyYAML unavailable; using built-in resolution order")
        return list(_DEFAULT_ORDER)
    try:
        data = yaml.safe_load(p.read_text(encoding="utf-8"))
        rows = sorted(data["resolution_order"], key=lambda r: r["rank"])
        return [(r["system_class"], tuple(r["systems"])) for r in rows]
    except Exception:  # noqa: BLE001
        if strict:
            raise ValueError("the order file holds no resolution_order of {rank, system_class, systems}") from None
        logger.warning("order.yaml unreadable at %s; using built-in order", p)
        return list(_DEFAULT_ORDER)


def resolution_rank(system: str, order: Sequence[tuple[str, tuple[str, ...]]] | None = None) -> int:
    """Rank 1 is resolved first. Unknown systems sort LAST but are still
    ranked, never dropped -- an unclassified service is exactly the one an
    engineer needs to look at, not the one to hide."""
    order = order or load_order()
    for i, (_cls, systems) in enumerate(order, start=1):
        if system in systems:
            return i
    return len(order) + 1


def pair_key(a: str, b: str) -> tuple[str, str]:
    """A clash between A and B is the same clash as between B and A."""
    return (a, b) if a <= b else (b, a)


def clash_id_for(a: str, b: str) -> str:
    """The ONE canonical clash identifier, shared with version_diff.

    Two blocks deriving "the same" id independently is how an integration
    silently reports nothing: triage produced "A__B", version_diff produced
    "A::B", every unit test passed, and the proposal score sat at 0.0 because
    no key ever matched. One definition, imported by both.
    """
    x, y = pair_key(a, b)
    return f"{x}::{y}"


def _is_workflow_noise(system_a: str, system_b: str, name_a: str, name_b: str) -> bool:
    """A fitting overlapping its own segment, in the same system, is assembly
    -- not a conflict. Both conditions are required: two DIFFERENT systems
    touching is a real clash even when one of them is a fitting."""
    if system_a != system_b:
        return False
    blob = f"{name_a} {name_b}".lower()
    return any(h in blob for h in _FITTING_HINT)


def _severity_mm(finding: Any) -> float | None:
    """One comparable number per row. Penetration and shortfall are different
    physical quantities, so mixing them silently would rank nonsense; both are
    expressed as 'millimetres of problem' and the kind stays on the row so a
    reader can tell which they are looking at. An overlap is the edge of the
    cube of its volume: 0.001 m3 is 100 mm."""
    pen = _of(finding, "penetration_volume_m3", None)
    dist = _of(finding, "distance_m", None)
    req = _of(finding, "required_clearance_m", None)
    if _of(finding, "kind", "") == "clash":
        if pen:
            return round(float(pen) ** (1 / 3) * 1000.0, 6)
        return None  # contact proven, depth unknown: it sorts before every known one of its place
    if req is not None and dist is not None:
        return max(0.0, (float(req) - float(dist)) * 1000.0)
    return 0.0


def zone_congestion(elements: Iterable[Any], cell_m: float = 6.0, void_m: float = 3.0) -> dict[str, float]:
    """Services volume over zone volume, per zone.

    Ranks WHERE to look, not what to fix. A dense zone is where the next
    clash appears once this one is resolved. The zone is a cell of ``cell_m``
    square and ``void_m`` high; give the storey's own void for a true density.
    """
    from collections import defaultdict

    svc: dict[str, float] = defaultdict(float)
    cells: dict[str, float] = {}
    for el in elements:
        zk = _of(el, "zone_key", None) or _zone_of(el, cell_m)
        bbox = _of(el, "bbox", None)
        if not bbox or len(bbox) < 6:
            continue
        vol = max(0.0, (bbox[3] - bbox[0])) * max(0.0, (bbox[4] - bbox[1])) * max(0.0, (bbox[5] - bbox[2]))
        if _of(el, "discipline", "") == "mep":
            svc[zk] += vol
        cells.setdefault(zk, cell_m * cell_m * void_m)
    return {z: (svc.get(z, 0.0) / v if v else 0.0) for z, v in cells.items()}


def _zone_of(el: Any, cell_m: float) -> str:
    bbox = _of(el, "bbox", None) or (0, 0, 0, 0, 0, 0)
    cx = (bbox[0] + bbox[3]) / 2.0
    cy = (bbox[1] + bbox[4]) / 2.0
    return f"{_of(el, 'level', 'unassigned')}|{int(cx // cell_m)}_{int(cy // cell_m)}"


def _day(zone: str, said: Any) -> str:
    """A planned date as YYYY-MM-DD, the one form that sorts as time runs. 05/02/2027 is two
    days, one for each way of reading it, so it is refused and not guessed."""
    try:
        return datetime.fromisoformat(str(said).strip()).date().isoformat()
    except ValueError:
        raise ValueError(f"the planned date of zone {zone} must be written as YYYY-MM-DD, not {str(said)[:40]!r}") from None


def load_programme(csv_path: str | Path) -> dict[str, str]:
    """(zone, planned_install_date) from CSV. Absent file -> empty mapping and
    congestion alone drives ranking, which the order allows explicitly."""
    out: dict[str, str] = {}
    p = Path(csv_path)
    if not p.exists():
        return out
    with p.open(encoding="utf-8-sig", newline="") as fh:  # with the byte mark Excel sets, or without
        rows = csv.DictReader(fh)
        missing = [c for c in ("zone", "planned_install_date") if c not in (rows.fieldnames or [])]
        if missing:
            raise ValueError(f"the programme has no column {' and no column '.join(missing)}; it has {rows.fieldnames or 'none'}")
        for row in rows:
            z = (row.get("zone") or "").strip()
            d = (row.get("planned_install_date") or "").strip()
            if z and d:
                out[z] = _day(z, d)
    return out


def triage(
    findings: Iterable[Any],
    elements_by_id: dict[str, Any] | None = None,
    programme: dict[str, str] | None = None,
    order: Sequence[tuple[str, tuple[str, ...]]] | None = None,
    cell_m: float = 6.0,
    void_m: float = 3.0,
) -> TriageResult:
    """Dedupe, classify, rank. The single entry point of this block."""
    elements_by_id = elements_by_id or {}
    programme = {zone: _day(zone, said) for zone, said in (programme or {}).items() if said not in (None, "")}
    order = order or load_order()

    congestion = zone_congestion(elements_by_id.values(), cell_m, void_m) if elements_by_id else {}

    seen: set[tuple] = set()
    result = TriageResult(zones=congestion)

    for number, f in enumerate(findings, start=1):
        kind = _of(f, "kind", "")
        a, b = _of(f, "element_a", ""), _of(f, "element_b", "")
        if not (kind and a and b):
            raise ValueError(f"finding {number} must say its kind, element_a and element_b")
        if kind == "clear":
            result.clear += 1
            continue
        if kind == "unjudged":
            result.unjudged.append(clash_id_for(a, b))
            continue

        ea, eb = elements_by_id.get(a), elements_by_id.get(b)
        sys_a = _of(ea, "system", None) or _of(f, "category_a", None) or "unknown"
        sys_b = _of(eb, "system", None) or _of(f, "category_b", None) or "unknown"
        name_a = _of(ea, "name", "") or ""
        name_b = _of(eb, "name", "") or ""
        level = _of(ea, "level", None) or _of(eb, "level", None) or "unassigned"
        zk = _of(ea, "zone_key", None) or (_zone_of(ea, cell_m) if ea else f"{level}|nocell")

        if _is_workflow_noise(sys_a, sys_b, name_a, name_b):
            result.dropped_workflow += 1
            continue

        # Dedupe on the triple the order names: unordered system pair,
        # unordered element pair, and zone.
        key = (pair_key(sys_a, sys_b), pair_key(a, b), zk)
        if key in seen:
            result.deduped += 1
            continue
        seen.add(key)

        severity = _severity_mm(f)
        rank_a = resolution_rank(sys_a, order)
        rank_b = resolution_rank(sys_b, order)

        result.queue.append(
            QueueItem(
                # Canonical form is "A::B" over the SORTED pair. version_diff
                # derives the same id independently, and the two must agree or
                # score_proposals silently reports 0% forever -- which is
                # exactly what happened before this was unified. Pinned by
                # test_clash_id_format_matches_version_diff.
                clash_id=clash_id_for(a, b),
                element_a=a, element_b=b,
                kind=KIND_HARD if kind == "clash" else KIND_CLEARANCE,
                system_a=sys_a, system_b=sys_b,
                zone_key=zk, level=level,
                severity_mm=severity,
                # The pair takes the rank of its MOST constrained member: a
                # duct-vs-tray clash is resolved at the duct's stage, because
                # the duct is the one with less freedom.
                resolution_rank=min(rank_a, rank_b),
                congestion=float(congestion.get(zk, 0.0)),
                programme_date=programme.get(zk),
                rule_id=_of(f, "rule_id", None),
                note="contact proven, depth not given" if severity is None else None,
            )
        )

    # Sort: resolution order first (it is a sequence, not a preference), then
    # programme urgency, then congestion, then severity.
    def _sort_key(q: QueueItem):
        prog = q.programme_date or "9999-12-31"
        return (q.resolution_rank, prog, -q.congestion, -(float("inf") if q.severity_mm is None else q.severity_mm))

    result.queue.sort(key=_sort_key)
    return result

from app.core.product_says import in_folder, product_source
from app.core.universal_base import UniversalBlock


# --------------------------------------------------------------------------
# Store block wrapper (generated by the mep_coordination port)
# --------------------------------------------------------------------------

_BLOCK_ID = "clash_triage"


def _envelope(status, result=None, error=None, detail=None):
    return {
        "block_id": _BLOCK_ID,
        "status": status,
        "result": result,
        "error": error,
        "detail": detail,
    }


class ClashTriageBlock(UniversalBlock):
    """Ranks clash findings into a build order: resolution rank, zone congestion, workflow-noise filtering, programme CSV loading."""

    name = "clash_triage"
    version = "1.0.0"
    description = "Ranks clash findings into a build order: resolution rank, zone congestion, workflow-noise filtering, programme CSV loading."
    layer = 3
    tags = ['mep', 'construction', 'coordination', 'workflow']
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

    _ACTIONS = {'triage': ('triage', ['findings', 'elements_by_id', 'programme', 'order', 'cell_m', 'void_m']), 'rank': ('resolution_rank', ['system', 'order']), 'congestion': ('zone_congestion', ['elements', 'cell_m', 'void_m']), 'order': ('load_order', ['path']), 'programme': ('load_programme', ['csv_path']), 'clash_id': ('clash_id_for', ['a', 'b'])}

    async def process(self, input_data, params=None):
        """Dispatch to the module function for the requested action."""
        params = params or {}
        inside = input_data if isinstance(input_data, dict) else {"findings": input_data} if isinstance(input_data, list) else {}
        payload = {**params, **inside}
        action = str(payload.get("action", "triage")).lower()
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
            for name in ("path", "csv_path"):
                if name in kwargs:
                    mine = product_source(inside, params, (name,))
                    kwargs[name] = mine[name] if mine else in_folder(kwargs[name], params, self.config)
                    if not Path(kwargs[name]).is_file():
                        raise ValueError(f"file not found: {kwargs[name]}")
            if action == "order" and "path" in kwargs:
                kwargs["strict"] = True
            if isinstance(kwargs.get("elements_by_id"), list):
                kwargs["elements_by_id"] = {_of(e, "global_id") or _of(e, "id"): e for e in kwargs["elements_by_id"]}
            result = fn(**kwargs)
            if isinstance(result, TriageResult):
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
        answer = (await super().execute(input_data, params))["result"]
        return answer if "block_id" in answer else _envelope("error", error=answer["error"])
