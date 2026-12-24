"""Finance Planning — immutable budget versions, approval-gated lock, and
allocation remainder routing, ported from <private-repo>
``planning/service.py``.

SQLAlchemy is not ported. Ported exactly: a locked budget is immutable
(an update creates version N+1, never mutates the locked row), a lock
requires an approved governance request, and allocation distributes
total/count quantized to 0.0001 with the remainder routed to the first
member so the total stays exact. Budgets are kept in a file under DATA_DIR.
"""
from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any, Dict

from app.core.own_envelope import own_envelope
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "finance_planning", "status": status, "result": result, "error": error, "detail": detail}


class FinancePlanningBlock(UniversalBlock):
    """Budget lifecycle + allocation ported from <private-repo>."""

    name = "finance_planning"
    version = "1.0.0"
    description = (
        "Finance planning ported from <private-repo> planning/service.py: "
        "draft budgets lock behind an approved governance request; locked budgets "
        "are immutable (edits create version N+1); allocation splits total/count "
        "quantized to 0.0001 with the remainder routed to the first member so the "
        "total stays exact. Budgets are kept in a file under DATA_DIR, each tenant's "
        "apart. Whether a lock is approved is the program's to say, beside the input; "
        "a request that approves itself is refused."
    )
    layer = 3
    tags = ["finance", "planning", "budget", "allocation", "finance_ops"]
    requires = []

    default_config = {}
    keeps = ("_budgets",)

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "create_budget", "tenant_id": "t1", "amount": "1000.00", "period": "2026-01"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._budgets: Dict[str, Dict[str, Any]] = {}

    async def process(self, input_data, params=None):
        beside = {k: v for k, v in (params or {}).items() if k != "input" and v is not None}
        payload = {**(input_data if isinstance(input_data, dict) else {}), **beside}
        payload["approved"] = beside.get("approved") is True
        action = str(payload.get("action", "create_budget")).lower()
        try:
            if action == "create_budget":
                return self._create_budget(payload)
            if action == "lock_budget":
                return self._lock_budget(payload)
            if action == "update_budget":
                return self._update_budget(payload)
            if action == "run_allocation":
                return self._run_allocation(payload)
            if action == "list_budgets":
                if not payload.get("tenant_id"):
                    return _envelope("error", error="tenant_id is required")
                budgets = [b for b in self._budgets.values() if b["tenant_id"] == str(payload["tenant_id"])]
                return _envelope("ok", {"budgets": budgets, "count": len(budgets)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["create_budget", "lock_budget", "update_budget", "run_allocation", "list_budgets"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return own_envelope(await super().execute(input_data, params), "finance_planning")

    # -- internals ---------------------------------------------------------

    @staticmethod
    def _money(value: Any) -> str:
        try:
            if Decimal(str(value)).is_finite():
                return str(value)
        except InvalidOperation:
            pass
        raise ValueError("amount must be a decimal number")

    def _budget_of(self, payload: Dict[str, Any]) -> Any:
        """The tenant's own budget. Another tenant's is not found."""
        if not payload.get("tenant_id"):
            raise ValueError("tenant_id is required")
        budget = self._budgets.get(str(payload.get("budget_id", "")))
        return budget if budget and budget["tenant_id"] == str(payload["tenant_id"]) else None

    def _create_budget(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tenant_id = str(payload.get("tenant_id", ""))
        amount = str(payload.get("amount", ""))
        if not tenant_id or not amount:
            return _envelope("error", error="tenant_id and amount are required")
        amount = self._money(amount)
        if not payload.get("currency_code"):
            return _envelope("error", error="currency_code is required: an amount without its currency is no budget")
        budget_id = f"b-{len(self._budgets) + 1}"
        self._budgets[budget_id] = {
            "id": budget_id,
            "tenant_id": tenant_id,
            "amount": amount,
            "period": str(payload.get("period", "")),
            "currency_code": str(payload["currency_code"]).upper(),
            "status": "draft",
            "version": 1,
        }
        return _envelope("ok", {"budget": self._budgets[budget_id]})

    def _lock_budget(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        budget = self._budget_of(payload)
        if budget is None:
            return _envelope("error", error="budget not found")
        if budget["status"] != "draft":
            return _envelope("refused", error="only draft budgets can be locked")
        if not payload["approved"]:
            # The donor gates the lock behind require_approved_action; here the
            # program asks its governance gate and says so beside the input.
            return _envelope("refused", error="budget_lock requires an approved governance request: the program says approved=true beside the input, a request cannot", detail={"action_type": "budget_lock"})
        budget["status"] = "locked"
        return _envelope("ok", {"budget": budget})

    def _update_budget(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        budget = self._budget_of(payload)
        if budget is None:
            return _envelope("error", error="budget not found")
        if budget["status"] == "locked":
            # Immutable: a locked row is never mutated; a new version is born.
            new_id = f"b-{len(self._budgets) + 1}"
            replacement = {
                "id": new_id,
                "tenant_id": budget["tenant_id"],
                "amount": self._money(payload.get("amount", budget["amount"])),
                "period": str(payload.get("period", budget["period"])),
                "currency_code": str(payload.get("currency_code", budget["currency_code"])).upper(),
                "status": "draft",
                "version": budget["version"] + 1,
            }
            self._budgets[new_id] = replacement
            return _envelope("ok", {"budget": replacement, "note": "locked budget untouched; new version created"})
        if budget["status"] != "draft":
            return _envelope("refused", error="only draft budgets can be edited")
        if "amount" in payload:
            budget["amount"] = self._money(payload["amount"])
        if "currency_code" in payload:
            budget["currency_code"] = str(payload["currency_code"]).upper()
        if "period" in payload:
            budget["period"] = str(payload["period"])
        return _envelope("ok", {"budget": budget})

    def _run_allocation(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        total = Decimal(self._money(payload.get("total_amount", "")))
        members = payload.get("members") or []
        if not isinstance(members, list) or not members:
            return _envelope("refused", error="no active dimension members for driver dimension")
        count = Decimal(len(members))
        base = (total / count).quantize(Decimal("0.0001"))
        remainder = total - (base * count)
        results = []
        for idx, member in enumerate(members):
            allocated = base + (remainder if idx == 0 else Decimal("0"))
            results.append({"member": str(member), "allocated_amount": str(allocated)})
        return _envelope("ok", {"results": results, "remainder": str(remainder), "total": str(total),
                                "currency_code": str(payload["currency_code"]).upper() if payload.get("currency_code") else None})
