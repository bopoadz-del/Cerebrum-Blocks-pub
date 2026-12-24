"""Verified Outcome Learning — verified-only learning events with
per-module payload validation, ported from <client>
``retailops/learning/engine.py``.

SQLAlchemy is not ported. Ported exactly: a module registry with strict
payload validation, record_verified_outcome semantics — only
``verification_status == "verified"`` events may update learning
profiles; unverified events are stored but never applied — and
deterministic deduplication keys. Events and profiles are kept in a file under
DATA_DIR.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Dict

from app.core.own_envelope import own_envelope
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "verified_outcome_learning", "status": status, "result": result, "error": error, "detail": detail}


def _id(*parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return "rl_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _missing(module: str, given: Any) -> list:
    """The required fields that say nothing. 0 is a figure."""
    given = given or {}
    if not isinstance(given, dict):
        raise ValueError("payload is an object of fields")
    return [f for f in _MODULES[module]["required"] if given.get(f) is None or not str(given[f]).strip()]


_MODULES = {
    "demand_reorder": {"required": ["sku", "lead_time_days"]},
    "supplier_fulfilment": {"required": ["supplier_id", "order_id"]},
    "promotion_effectiveness": {"required": ["promotion_id"]},
    "store_exception": {"required": ["store_id", "exception_type"]},
}


class VerifiedOutcomeLearningBlock(UniversalBlock):
    """Verified-only outcome learning engine."""

    name = "verified_outcome_learning"
    version = "1.0.0"
    description = (
        "Verified outcome learning ported from <client> retailops/learning/"
        "engine.py: per-module payload validation, verified-only profile updates "
        "(unverified events are stored but never applied), deterministic "
        "deduplication keys, tenant scoping. Kept in a file under DATA_DIR. A profile "
        "is the list of a tenant's verified events by module: nothing is computed "
        "from them, and no model is trained."
    )
    layer = 3
    tags = ["learning", "verified-outcome", "retail", "<client>"]
    requires = []

    default_config = {}
    keeps = ("_events", "_profiles",)
    one_call = True

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "record", "tenant_id": "t1", "project_id": "p1", "module": "demand_reorder", "payload": {"sku": "s1", "lead_time_days": 3}, "verified_by": "u1", "deduplication_key": "k1", "verification_status": "verified"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._events: Dict[str, Dict[str, Any]] = {}
        self._profiles: Dict[str, Dict[str, Any]] = {}

    @only_what_is_said(keep=("payload",))
    async def process(self, input_data, params=None):
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(payload.get("action", "record")).lower()
        try:
            if action == "validate":
                module = str(payload.get("module", ""))
                if module not in _MODULES:
                    return _envelope("error", error=f"unknown_module:{module}")
                missing = _missing(module, payload.get("payload"))
                return _envelope("ok", {"valid": not missing, "missing": missing})
            if action == "record":
                return self._record(payload)
            if action == "profile":
                if not payload.get("tenant_id"):
                    return _envelope("error", error="tenant_id is mandatory")
                return _envelope("ok", {"profile": self._profiles.get(str(payload.get("tenant_id", "")), {})})
            if action == "modules":
                return _envelope("ok", {"modules": sorted(_MODULES)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["validate", "record", "profile", "modules"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return own_envelope(await super().execute(input_data, params), "verified_outcome_learning")

    def _record(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tenant_id = str(payload.get("tenant_id", ""))
        project_id = str(payload.get("project_id", ""))
        if not tenant_id or not project_id:
            return _envelope("error", error="tenant_id and project_id are mandatory")
        module = str(payload.get("module", ""))
        if module not in _MODULES:
            return _envelope("error", error=f"unknown_module:{module}")
        missing = _missing(module, payload.get("payload"))
        if missing:
            return _envelope("refused", error=f"payload missing required fields: {', '.join(missing)}")
        status = str(payload.get("verification_status") or "unverified")
        if status == "verified" and not payload.get("verified_by"):
            return _envelope("refused", error="a verified outcome names who verified it: verified_by")
        event = {
            "id": _id(tenant_id, project_id, module, payload.get("deduplication_key") or payload.get("payload")),
            "tenant_id": tenant_id,
            "project_id": project_id,
            "module": module,
            "payload": payload.get("payload") or {},
            "verified_by": str(payload.get("verified_by", "")),
            "deduplication_key": str(payload.get("deduplication_key", "")),
            "verification_status": status,
        }
        there = self._events.get(event["id"])
        if there and there["verification_status"] == "verified":
            return _envelope("ok", {"event": there, "applied": False, "already_applied": True})
        self._events[event["id"]] = event
        if status == "verified":
            # Verified only: profiles update.
            profile = self._profiles.setdefault(tenant_id, {"module_events": {}, "last_event_id": None})
            profile["module_events"].setdefault(module, []).append(event["id"])
            profile["last_event_id"] = event["id"]
            return _envelope("ok", {"event": event, "applied": True})
        # Unverified events are stored but must not update profiles.
        return _envelope("ok", {"event": event, "applied": False})
