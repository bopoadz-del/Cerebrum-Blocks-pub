"""Estate block: readiness_engine.

Readiness gate that CAN fail. Input: a checklist of items (``{id, required}``)
plus a state map of item id -> value. The gate passes (``status == "ok"``)
only when every required item is satisfied; otherwise it fails with
``status == "error"`` listing the unmet items.

The block reads only a plain yes and a plain no: true and 1, or one of a few
exact words (ok, yes, done, ...); false, 0, nothing, or an exact no-word. Any
other value ("awaiting signature", 3, an object) is not judged: the item is
listed under ``unclear`` with its value, and the gate does not pass. Whoever
knows says true or false, or the item names the values it accepts:
``{"id": "defects", "accept": [0]}``. ``required`` defaults to true. An empty
checklist is refused: it would pass whatever the state is.

The checklist is the product's: said beside the input, another one in the
input is refused.

The result envelope keeps the consumer contract:
``{"block_id": "readiness_engine", "status": "ok"|"error", "result": ...}``
with ``error``/``detail`` added on failure.
"""

from __future__ import annotations

from typing import Any, Dict, List

from app.core.one_call import alike
from app.core.own_answer import own_answer
from app.core.universal_base import UniversalBlock

BLOCK_ID = "readiness_engine"

_FALSE_WORDS = {
    "", "false", "no", "none", "null", "0", "off",
    "pending", "not_ready", "not-ready", "incomplete", "open",
    "fail", "failed", "missing", "unsatisfied", "n/a", "na",
    "unmet", "blocked", "overdue",
}
_TRUE_WORDS = {"true", "yes", "1", "on", "ok", "done", "pass", "passed", "complete", "completed", "ready", "satisfied", "met", "approved"}


def _satisfied(value: Any, accept: Any = None) -> bool | None:
    """True, False, or None where the value is no plain yes or no."""
    word = value.strip().lower() if isinstance(value, str) else value
    if accept is not None:
        return any(alike(word, a.strip().lower() if isinstance(a, str) else a) for a in accept)
    if value is None or value is False or (isinstance(value, (int, float)) and value == 0):
        return False
    if value is True or (isinstance(value, (int, float)) and value == 1):
        return True
    if isinstance(word, str):
        return False if word in _FALSE_WORDS else True if word in _TRUE_WORDS else None
    return None if value else False


def _envelope(
    status: str,
    result: Any = None,
    error: str = "",
    detail: Any = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "block_id": BLOCK_ID,
        "status": status,
        "result": result if result is not None else {},
    }
    if status == "error":
        out["error"] = error
        out["detail"] = detail if detail is not None else {}
    return out


def _evaluate(payload: Dict[str, Any]) -> Dict[str, Any]:
    checklist = payload.get("checklist")
    state = payload.get("state")
    if not isinstance(checklist, list):
        return _envelope(
            "error", error="checklist must be a list of {id, required} items",
            detail={"missing": "checklist"},
        )
    if not checklist:
        return _envelope("error", error="the checklist is empty: nothing would be checked", detail={"missing": "checklist"})
    if not isinstance(state, dict):
        return _envelope(
            "error", error="state must be a map of item id -> value",
            detail={"missing": "state"},
        )

    satisfied: List[str] = []
    unmet: List[Dict[str, Any]] = []
    unclear: List[Dict[str, Any]] = []
    optional: List[str] = []
    malformed: List[Dict[str, Any]] = []
    for index, item in enumerate(checklist):
        if (not isinstance(item, dict) or not item.get("id") or not isinstance(item.get("required", True), bool)
                or not isinstance(item.get("accept", []), list)):
            malformed.append({"index": index, "item": item})
            continue
        item_id = str(item["id"])
        met = _satisfied(state.get(item_id), item.get("accept"))
        if met:
            satisfied.append(item_id)
        elif not item.get("required", True):
            optional.append(item_id)
        elif met is None:
            unclear.append({"id": item_id, "value": state[item_id]})
        else:
            unmet.append({"id": item_id, "required": True})

    if malformed:
        return _envelope(
            "error",
            error=f"checklist item(s) with no id, or with a required that is not true or false, or an accept that is no list: {len(malformed)}",
            detail={"malformed_items": malformed},
        )

    result = {
        "ready": not unmet and not unclear,
        "checked": len(satisfied) + len(unmet) + len(unclear) + len(optional),
        "satisfied": satisfied,
        "unmet": [item["id"] for item in unmet],
        "unclear": unclear,
        "optional_not_met": optional,
    }
    if unmet or unclear:
        said = [f"unmet required items: {', '.join(i['id'] for i in unmet)}"] if unmet else []
        said += [f"no plain yes or no: {', '.join(i['id'] for i in unclear)}"] if unclear else []
        return _envelope(
            "error",
            error=f"readiness gate failed: {'; '.join(said)}",
            detail={"unmet_items": unmet, "unclear_items": unclear},
            result=result,
        )
    return _envelope("ok", result)


class ReadinessEngineBlock(UniversalBlock):
    """Readiness gate: evaluate a checklist against a state map, fail on unmet items."""

    name = "readiness_engine"
    version = "1.0.0"
    description = (
        "Readiness gate: evaluates a checklist ({id, required}) against a state "
        "map and passes only when every required item is satisfied, else fails "
        "listing unmet items. A value that is no plain yes or no is listed as unclear "
        "and does not pass; an item may name the values it accepts."
    )
    layer = 3
    tags = ["estate", "private_estate_operations", "steward"]
    requires = []

    default_config = {}
    one_call = True

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "evaluate", "checklist": [{"id": "plumbing", "required": true}], "state": {"plumbing": "ok"}}',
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
        "quick_actions": [
            {"icon": "🚦", "label": "Evaluate Readiness", "prompt": '{"action": "evaluate", "checklist": [], "state": {}}'},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute the readiness_engine block."""
        payload = {**(input_data if isinstance(input_data, dict) else {}), **{k: v for k, v in (params or {}).items() if v is not None}}
        action = str(payload.get("action", "evaluate")).lower()
        try:
            if action in ("evaluate", "check", "gate"):
                return _evaluate(payload)
            return _envelope(
                "error", error=f"unknown action: {action}",
                detail={"action": action, "known": ["evaluate"]},
            )
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """Return the standardized ``ok``/``error`` envelope unchanged.

        The estate blocks commit to the consumer contract directly
        (``{"block_id", "status": "ok"|"error", "result", "error", "detail"}``),
        so the base-class ``success``/``error`` remapping must not apply.
        """
        return await own_answer(self, input_data, params)
