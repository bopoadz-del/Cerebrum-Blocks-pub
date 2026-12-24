"""Estate block: portfolio_rollup.

Aggregates a list of property records (``{id, value, status}``) into:

- ``total_value``: sum of property values, when they are all in one currency,
- ``count``: number of records aggregated,
- ``by_status``: per-status ``{count, total_value}`` groupings,
- ``by_currency``: per currency ``{count, total_value, by_status}``.

Two currencies are never added: with more than one, ``total_value`` is None
and the totals stand under ``by_currency``. ``currency`` on a record is that
record's; ``currency`` of the call is that of the records that name none.
Records with no value are named in ``without_value`` and are in no total.

Empty input returns honest zeros (``total_value`` 0, ``count`` 0,
``by_status`` {}). Non-numeric values fail with ``status == "error"`` and
report the offending records in ``detail.invalid_records``. Records without
a status group under ``"unknown"``.

Input may be a bare list or ``{"properties": [...]}`` / ``{"records": [...]}``.

The result envelope keeps the consumer contract:
``{"block_id": "portfolio_rollup", "status": "ok"|"error", "result": ...}``
with ``error``/``detail`` added on failure.
"""

from __future__ import annotations

import logging
import math
from typing import Any, Dict, List

from app.core.universal_base import UniversalBlock

_log = logging.getLogger(__name__)

BLOCK_ID = "portfolio_rollup"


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


def _coerce_value(value: Any) -> Any:
    """Return a numeric value or None when not numeric."""
    if isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        try:
            found = float(value)
            return found if math.isfinite(found) else None
        except ValueError as exc:
            _log.debug("_coerce_value: not numeric %r: %s", value, exc)
            return None
    return None


def _properties_of(payload: Any) -> Any:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        for key in ("properties", "records", "items"):
            if key in payload:
                return payload[key]
    return None


def _aggregate(payload: Any) -> Dict[str, Any]:
    properties = _properties_of(payload)
    if properties is None:
        return _envelope(
            "error",
            error="properties must be a list of {id, value, status} records",
            detail={"missing": "properties"},
        )
    if not isinstance(properties, list):
        return _envelope(
            "error",
            error="properties must be a list of {id, value, status} records",
            detail={"received_type": type(properties).__name__},
        )

    default_currency = str(payload.get("currency") or "").strip().upper() if isinstance(payload, dict) else ""
    count = 0
    by_currency: Dict[str, Dict[str, Any]] = {}
    without_value: List[Any] = []
    invalid: List[Dict[str, Any]] = []

    for index, prop in enumerate(properties):
        if not isinstance(prop, dict):
            invalid.append({"index": index, "reason": "not an object"})
            continue
        if prop.get("value") is None or prop.get("value") == "":
            without_value.append(prop.get("id", f"record {index}"))
            continue
        value = _coerce_value(prop["value"])
        if value is None:
            invalid.append({
                "index": index,
                "id": prop.get("id"),
                "reason": "value is not numeric",
            })
            continue
        status = str(prop.get("status") or "unknown")
        currency = str(prop.get("currency") or default_currency or "not stated").strip()
        currency = currency if currency == "not stated" else currency.upper()
        group = by_currency.setdefault(currency, {"count": 0, "total_value": 0, "by_status": {}})
        for bucket in (group, group["by_status"].setdefault(status, {"count": 0, "total_value": 0})):
            bucket["count"] += 1
            bucket["total_value"] += value
        count += 1

    one = next(iter(by_currency.values())) if len(by_currency) == 1 else None
    result = {
        "total_value": one["total_value"] if one else None if by_currency else 0,
        "currency": next(iter(by_currency)) if one else None,
        "count": count,
        "records": len(properties),
        "by_status": one["by_status"] if one else {},
        "by_currency": by_currency,
        "without_value": without_value,
    }
    if len(by_currency) > 1:
        result["note"] = f"no single total: the values are in {', '.join(sorted(by_currency))}; see by_currency"
    if invalid:
        return _envelope(
            "error",
            error=f"portfolio rollup: {len(invalid)} invalid record(s)",
            detail={"invalid_records": invalid},
            result=result,
        )
    return _envelope("ok", result)


class PortfolioRollupBlock(UniversalBlock):
    """Aggregates property records into total value, count, and per-status groupings."""

    name = "portfolio_rollup"
    version = "1.0.0"
    description = (
        "Aggregates property records ({id, value, currency, status}) into "
        "totals per currency, count, and per-status groupings. Two currencies "
        "are never added; records without a value are named and are in no "
        "total; empty input yields honest zeros."
    )
    layer = 3
    tags = ["estate", "private_estate_operations", "steward"]
    requires = []

    default_config = {}

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "aggregate", "properties": [{"id": "a", "value": 100, "status": "active"}]}',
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
            {"icon": "📊", "label": "Aggregate Portfolio", "prompt": '{"action": "aggregate", "properties": []}'},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute the portfolio_rollup block."""
        params = params or {}
        payload = input_data if input_data is not None else params
        if isinstance(payload, list):
            payload = {**params, "properties": payload}
        action = "aggregate"
        if isinstance(payload, dict):
            action = str(payload.get("action", "aggregate")).lower()
        try:
            if action in ("aggregate", "rollup"):
                return _aggregate(payload)
            return _envelope(
                "error", error=f"unknown action: {action}",
                detail={"action": action, "known": ["aggregate"]},
            )
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    one_call = True

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """Return the standardized ``ok``/``error`` envelope unchanged.

        The estate blocks commit to the consumer contract directly
        (``{"block_id", "status": "ok"|"error", "result", "error", "detail"}``),
        so the base-class ``success``/``error`` remapping must not apply.
        """
        answer = (await super().execute(input_data, params))["result"]
        return answer if "block_id" in answer else _envelope("error", error=answer["error"])
