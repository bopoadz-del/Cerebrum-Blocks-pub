"""Estate block: estate_maintenance.

Maintenance work orders, kept in one file under DATA_DIR:

- ``create`` (default action): create a work order from ``title`` (required)
  and ``due`` (optional; orders without a due date sort last).
- ``list``: all work orders sorted by due date (earliest first, None last).
- ``complete``: mark a work order completed; an unknown id fails with
  ``status == "error"``.

The result envelope keeps the consumer contract:
``{"block_id": "estate_maintenance", "status": "ok"|"error", "result": ...}``
with ``error``/``detail`` added on failure.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timezone
from typing import Any, Dict

from app.core.one_call import one_call
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

BLOCK_ID = "estate_maintenance"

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


def _create(_orders: Dict[str, Dict[str, Any]], payload: Dict[str, Any]) -> Dict[str, Any]:
    title = payload.get("title")
    if title is None or str(title).strip() == "":
        return _envelope(
            "error", error="title is required to create a work order",
            detail={"missing": "title"},
        )
    due = payload.get("due")
    if due is not None:
        try:
            due = (datetime if len(due.strip()) > 10 else date).fromisoformat(due.strip()).isoformat()
        except (AttributeError, ValueError):
            return _envelope("error", error="due must be a date as text, such as 2026-10-01", detail={"due": due})
    order_id = str(payload.get("id") or uuid.uuid4().hex[:12])
    if order_id in _orders:
        return _envelope(
            "error", error=f"work order already exists: {order_id}",
            detail={"id": order_id, "duplicate": True},
        )
    order = {
        "id": order_id,
        "title": str(title),
        "due": due,
        "status": "open",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    _orders[order_id] = order
    return _envelope("ok", order)


def _list(_orders: Dict[str, Dict[str, Any]]) -> Dict[str, Any]:
    orders = sorted(
        _orders.values(),
        key=lambda o: (
            not o.get("due"),
            o.get("due") or "",
            o.get("created_at") or "",
        ),
    )
    return _envelope("ok", {"orders": list(orders), "count": len(orders)})


def _complete(_orders: Dict[str, Dict[str, Any]], payload: Dict[str, Any]) -> Dict[str, Any]:
    order_id = str(payload.get("id") or "").strip()
    if not order_id:
        return _envelope(
            "error", error="work order id is required",
            detail={"missing": "id"},
        )
    order = _orders.get(order_id)
    if order is None:
        return _envelope(
            "error", error=f"unknown work order id: {order_id}",
            detail={"id": order_id, "unknown": True},
        )
    if order.get("status") != "completed":
        order["status"] = "completed"
        order["completed_at"] = datetime.now(timezone.utc).isoformat()
    return _envelope("ok", order)


class EstateMaintenanceBlock(UniversalBlock):
    """Maintenance work orders: create, list, complete."""

    name = "estate_maintenance"
    version = "1.0.0"
    description = (
        "Maintenance work orders: create(title, due), list sorted by due date, "
        "and complete(id); unknown work-order ids fail. The orders are kept in one "
        "file under DATA_DIR; without it the answer says that they are in memory only."
    )
    layer = 3
    tags = ["estate", "private_estate_operations", "steward"]
    requires = []

    default_config = {}
    keeps = ("orders",)

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.orders: Dict[str, Dict[str, Any]] = {}  # order id -> order

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "create", "title": "Roof", "due": "2026-10-01"}',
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
            {"icon": "🛠️", "label": "Create Work Order", "prompt": '{"action": "create", "title": "", "due": ""}'},
            {"icon": "📋", "label": "List Work Orders", "prompt": '{"action": "list"}'},
            {"icon": "✅", "label": "Complete Work Order", "prompt": '{"action": "complete", "id": ""}'},
        ],
    }

    @only_what_is_said(bare="title")
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute the estate_maintenance block. A bare text is the title of a new order."""
        payload = one_call(input_data, params)
        action = str(payload.get("action", "create")).lower()
        try:
            if action in ("create", "new"):
                return _create(self.orders, payload)
            if action in ("list", "all"):
                return _list(self.orders)
            if action in ("complete", "close", "finish"):
                return _complete(self.orders, payload)
            return _envelope(
                "error", error=f"unknown action: {action}",
                detail={"action": action, "known": ["create", "list", "complete"]},
            )
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        """This block's own envelope, with the shared base, and what it keeps, around the call."""
        answer = (await super().execute(input_data, params))["result"]
        if isinstance(answer, dict) and "block_id" in answer:
            note = answer.pop("kept", None)
            if note and isinstance(answer.get("result"), dict):
                answer["result"] = {**answer["result"], "kept": note}
            return answer
        why = answer if isinstance(answer, dict) else {}
        return _envelope("error", error=str(why.get("error") or "the call failed"), detail={"kind": why.get("error_kind")})
