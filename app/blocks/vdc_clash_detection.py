"""VDC clash detection: which boxes run into each other, or stand too close, by rule.

Each element is a box along the axes, given by two corners in metres. No model file is read and no clash is made up: what
no rule covers is counted, what is no box is named, and a call with nothing to compare is refused.
Persistence: none. Each call is pure.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from app.core.universal_base import UniversalBlock

Vec = Sequence[float]
#: A nanometre. Smaller than this is the rounding of the numbers, not a length.
_NIL = 1e-9


def _vec(value: Any) -> Optional[Tuple[float, float, float]]:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    for item in value:
        if isinstance(item, bool) or not isinstance(item, (int, float)) or not math.isfinite(item):
            return None
    return (float(value[0]), float(value[1]), float(value[2]))


def intersection(a_min: Vec, a_max: Vec, b_min: Vec, b_max: Vec):
    """``(volume, centre, depth)`` of what two boxes share; None when they do not overlap.

    The depth is the least of the three: how far one box would have to move to be clear of the other. A duct ten metres
    long through a wall of 0.2 m is 0.2 m deep in it, not ten."""
    lo = tuple(max(a_min[i], b_min[i]) for i in range(3))
    hi = tuple(min(a_max[i], b_max[i]) for i in range(3))
    dims = tuple(hi[i] - lo[i] for i in range(3))
    if min(dims) <= _NIL:
        return None
    volume = dims[0] * dims[1] * dims[2]
    center = tuple((lo[i] + hi[i]) / 2 for i in range(3))
    return volume, center, min(dims)


def gap(a_min: Vec, a_max: Vec, b_min: Vec, b_max: Vec) -> float:
    """The distance between two boxes; 0 when they touch or overlap."""
    return math.sqrt(sum(max(0.0, a_min[i] - b_max[i], b_min[i] - a_max[i]) ** 2 for i in range(3)))


DEFAULT_RULES = (
    {
        "name": "Structural-Architectural Hard Clash",
        "clash_type": "hard_clash",
        "types_a": ("IfcColumn", "IfcBeam"),
        "types_b": ("IfcWall", "IfcDoor", "IfcWindow"),
        "disciplines_a": ("structural",),
        "disciplines_b": ("architectural",),
        "severity": "critical",
        "clearance": 0.0,
    },
    {
        "name": "MEP Clearance",
        "clash_type": "clearance",
        "types_a": ("IfcDistributionElement",),
        "types_b": ("IfcWall", "IfcSlab"),
        "disciplines_a": (),
        "disciplines_b": (),
        "severity": "medium",
        "clearance": 0.05,
    },
)


def _rule_applies(rule: Dict, a: Dict, b: Dict) -> bool:
    def types_match(left, right) -> bool:
        return (
            left.get("element_type") in rule["types_a"]
            and right.get("element_type") in rule["types_b"]
        )
    if not (types_match(a, b) or types_match(b, a)):
        return False
    if rule["disciplines_a"] and a.get("discipline") not in rule["disciplines_a"]:
        if b.get("discipline") not in rule["disciplines_a"]:
            return False
    if rule["disciplines_b"] and b.get("discipline") not in rule["disciplines_b"]:
        if a.get("discipline") not in rule["disciplines_b"]:
            return False
    return True


def _error(message: str, **facts: Any) -> Dict[str, Any]:
    return {"status": "error", "error": message, **facts}


def _fault(element: Any, seen: set) -> Optional[str]:
    """Why an element cannot be compared; None when it can."""
    if not isinstance(element, dict):
        return f"is not an object ({element!r})"
    ident = element.get("id")
    if isinstance(ident, bool) or not isinstance(ident, (str, int)) or not str(ident).strip():
        return "has no id"
    if ident in seen:
        return "has the id of another element"
    lo, hi = _vec(element.get("min")), _vec(element.get("max"))
    if lo is None or hi is None:
        return "needs min and max, three numbers each"
    if any(low > high for low, high in zip(lo, hi)):
        return "has a min that is more than its max"
    return None


class VdcClashDetectionBlock(UniversalBlock):
    """Clash and clearance check of boxes. Does not read a model file and does not invent clashes."""

    name = "vdc_clash_detection"
    version = "1.1.0"
    classification = "verified_executable"
    requires: List[str] = []
    layer = 2
    tags = ["vdc", "bim", "clash"]
    default_config: Dict[str, Any] = {}
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [{"name": "action", "type": "select", "options": ["detect"], "default": "detect"}],
        "quick_actions": [],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        data, refused = self.input_object(input_data, 'give {"elements": [{"id", "element_type", "discipline", "min", "max"}, ...]}')
        if refused:
            return _error(refused)
        action = (params or {}).get("action") or data.get("action") or "detect"
        if action != "detect":
            return _error(f"Unknown action: {action!r}. The only one is detect.")
        return self.detect(data.get("elements"))

    def detect(self, elements: Any) -> Dict:
        if elements is None:
            return _error("elements is missing: give the boxes to compare, each with id, min and max.")
        if not isinstance(elements, (list, tuple)):
            return _error(f"elements must be a list of boxes, not {elements!r}.")
        if not elements:
            return _error("elements is an empty list: there is nothing to compare.")
        usable, skipped, reasons = [], [], []
        seen: set = set()
        for place, element in enumerate(elements):
            fault = _fault(element, seen)
            if fault:
                ident = element.get("id") if isinstance(element, dict) else None
                skipped.append(ident)
                reasons.append(f"element {ident if ident is not None else f'number {place + 1}'} {fault}")
                continue
            seen.add(element["id"])
            usable.append((element, _vec(element["min"]), _vec(element["max"])))
        if len(usable) < 2:
            return _error("Two boxes are needed to compare, and " + ("only one" if usable else "none") + " can be used"
                          + (": " + "; ".join(reasons[:10]) if reasons else "") + ".", skipped=skipped)
        clashes, no_rule = [], []
        for i, (a, a_min, a_max) in enumerate(usable):
            for b, b_min, b_max in usable[i + 1:]:
                hit = intersection(a_min, a_max, b_min, b_max)
                apart = gap(a_min, a_max, b_min, b_max)
                rule = next((r for r in DEFAULT_RULES if _rule_applies(r, a, b)), None)
                pair = tuple(sorted((str(a["id"]), str(b["id"]))))
                if rule is None:
                    if hit is not None:
                        no_rule.append(list(pair))
                    continue
                # a hard clash is an overlap; a clearance is broken by an overlap and by standing too near
                if hit is None and (rule["clash_type"] != "clearance" or apart >= rule["clearance"] - _NIL):
                    continue
                volume, center, depth = hit or (0.0, None, 0.0)
                clashes.append({
                    "id": f"{pair[0]}|{pair[1]}|{rule['clash_type']}",
                    "rule": rule["name"],
                    "clash_type": rule["clash_type"],
                    "severity": rule["severity"],
                    "element_a": a["id"],
                    "element_b": b["id"],
                    "intersection_volume": round(volume, 9),
                    # where they are nearest, when they do not overlap
                    "intersection_center": [round(c, 9) for c in center or (
                        (max(a_min[k], b_min[k]) + min(a_max[k], b_max[k])) / 2 for k in range(3))],
                    "penetration_depth": round(depth, 9),
                    "distance": round(apart, 9),
                    "clearance_required": rule["clearance"],
                })
        return {
            "status": "ok",
            "units": {"length": "m", "volume": "m3"},
            "total_elements_checked": len(usable),
            "skipped": skipped,
            "skipped_reasons": reasons,
            "clashes": clashes,
            # overlaps between types that no rule speaks of: not judged, and not hidden
            "overlaps_without_a_rule": no_rule,
        }
