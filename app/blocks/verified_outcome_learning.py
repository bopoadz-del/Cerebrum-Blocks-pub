"""Verified outcomes: what really happened, who verified it, and the figures that follow from it.

An outcome (a delivery, the sales of a period, a promotion) is stored with who verified it and from which document. The
profile of an item - a supplier, an article, a promotion - in a project is worked out again from all its verified outcomes
each time it is asked for: nothing is carried forward, and an outcome nobody verified counts nowhere.

Each figure says from how many outcomes it comes. What an outcome does not say is not taken for nought: a delivery without a
date is neither late nor on time, an order without a quantity is in no rate, and both are named. No figure is graded and none
is turned into advice; that is for the person or the model that reads them.
"""
from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from datetime import date, datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple

from app.core.one_call import alike
from app.core.own_envelope import own_envelope
from app.core.product_says import number, terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

DATES = ("promised_date", "delivered_date")
QUANTITIES = ("ordered_quantity", "delivered_quantity", "rejected_quantity", "damaged_quantity", "forecast_quantity", "actual_quantity", "baseline_units", "promoted_units")
#: Other names of a field, as systems send them.
ALSO = {"delivered_date": "actual_delivery_date", "actual_quantity": "actual_sales_quantity"}

#: What is recorded where the product names no modules of its own: the fields that make one item, and those that must be said.
_MODULES: Dict[str, Dict[str, List[str]]] = {
    "demand_reorder": {"item": ["sku", "store", "region"], "required": ["sku"]},
    "supplier_fulfilment": {"item": ["supplier_id"], "required": ["supplier_id", "order_id"]},
    "promotion_effectiveness": {"item": ["promotion_id", "store", "region"], "required": ["promotion_id"]},
}

#: How each figure is worked out, for the reader of the answer.
HOW = {
    "delay_days": "mean of delivered less promised date; early ones count below nought",
    "on_time_share": "deliveries on or before the promised date, of those with both dates",
    "fill_rate": "mean of delivered / ordered, order by order",
    "fill_rate_of_totals": "all delivered / all ordered",
    "on_time_in_full_share": "deliveries on or before the promised date and of no less than was ordered, of those that say all four",
    "rejected_share": "all rejected / all delivered, of deliveries that say both",
    "damaged_share": "all damaged / all delivered, of deliveries that say both",
    "forecast_difference": "mean of actual less forecast",
    "forecast_difference_size": "mean of actual less forecast without its sign",
    "actual_to_forecast": "all actual / all forecast",
    "change_against_baseline": "mean of (promoted - baseline) / baseline",
}


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "verified_outcome_learning", "status": status, "result": result, "error": error, "detail": detail}


def _id(*parts: Any) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, default=str)
    return "rl_" + hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _modules(said: Dict[str, Any], config: Any) -> Dict[str, Dict[str, List[str]]]:
    """The product's modules, else this block's."""
    own = terms(said, None, config, ("modules",)).get("modules")
    if own is None:
        return _MODULES
    if not isinstance(own, Mapping) or not own:
        raise ValueError("modules is an object of modules, each with its item: the fields that make one item")
    out = {}
    for name, module in own.items():
        item, required = (module.get("item"), module.get("required", module.get("item"))) if isinstance(module, Mapping) else (None, None)
        for fields in (item, required):
            if not isinstance(fields, (list, tuple)) or not fields or not all(isinstance(f, str) and f.strip() for f in fields):
                raise ValueError(f"modules.{name} needs item: the names of the fields that make one item, and may have required")
        out[str(name)] = {"item": list(item), "required": list(required)}
    return out


def _nothing(value: Any) -> bool:
    return value is None or not str(value).strip()


def _missing(module: Dict[str, List[str]], given: Any) -> list:
    """The required fields that say nothing. 0 is a figure."""
    given = given or {}
    if not isinstance(given, dict):
        raise ValueError("payload is an object of fields")
    return [f for f in module["required"] if _nothing(given.get(f))]


def _of(payload: Mapping, field: str) -> Any:
    value = payload.get(field)
    return payload.get(ALSO.get(field, field)) if _nothing(value) else value


def _day(value: Any, name: str) -> date:
    """A date, or a datetime where a time is said."""
    text = str(value).strip().replace("Z", "+00:00")
    try:
        return date.fromisoformat(text) if len(text) == 10 else datetime.fromisoformat(text)
    except ValueError:
        raise ValueError(f"{name} must be a date like 2026-01-31, not {str(value)[:40]!r}") from None


def _delay(promised: date, delivered: date) -> float:
    """Days from promised to delivered. A date without a time is the whole day: what comes on it is not late."""
    if isinstance(promised, datetime) and isinstance(delivered, datetime):
        if (promised.tzinfo is None) != (delivered.tzinfo is None):
            raise ValueError("promised_date and delivered_date both need their time zone, or neither")
        return (delivered - promised).total_seconds() / 86400
    days = [d.date() if isinstance(d, datetime) else d for d in (promised, delivered)]
    return float((days[1] - days[0]).days)


def _read(payload: Mapping) -> Dict[str, Any]:
    """The dates and quantities an outcome says, each read whole. ValueError names the one that cannot be."""
    out: Dict[str, Any] = {name: _day(value, name) for name in DATES if not _nothing(value := _of(payload, name))}
    for name in QUANTITIES:
        if not _nothing(value := _of(payload, name)):
            out[name] = float(number(value, name))
            if out[name] < 0:
                raise ValueError(f"{name} must not be below nought")
    if len(out.keys() & set(DATES)) == 2:
        out["delay"] = _delay(out["promised_date"], out["delivered_date"])
    return out


def _figures(events: Iterable[Dict[str, Any]]) -> Tuple[Dict[str, Any], List[str]]:
    """Every figure the outcomes give, with how many it comes from; and what was not counted."""
    read, notes = [], []
    for event in events:
        try:
            read.append({**_read(event["payload"]), "unit": str(event["payload"].get("unit") or "").strip().casefold()})
        except ValueError as wrong:  # stored before its fields were looked at
            notes.append(f"{event['id']} is in no figure: {wrong}")

    def have(*names: str) -> List[Dict[str, Any]]:
        return [r for r in read if all(name in r for name in names)]

    out: Dict[str, Any] = {}

    def mean(name: str, values: List[float]) -> None:
        if values:
            out[name] = {"value": round(math.fsum(values) / len(values), 6), "cases": len(values)}

    def of_totals(name: str, part: str, whole: str) -> None:
        cases = have(part, whole)
        total = math.fsum(r[whole] for r in cases)
        if len({r["unit"] for r in cases}) > 1:
            notes.append(f"{name} is not given: the quantities are in different units")
        elif total:
            out[name] = {"value": round(math.fsum(r[part] for r in cases) / total, 6), "cases": len(cases)}

    dated, ordered = have("delay"), [r for r in have("ordered_quantity", "delivered_quantity") if r["ordered_quantity"]]
    mean("delay_days", [r["delay"] for r in dated])
    mean("on_time_share", [float(r["delay"] <= 0) for r in dated])
    mean("fill_rate", [r["delivered_quantity"] / r["ordered_quantity"] for r in ordered])
    of_totals("fill_rate_of_totals", "delivered_quantity", "ordered_quantity")
    mean("on_time_in_full_share", [float(r["delay"] <= 0 and r["delivered_quantity"] >= r["ordered_quantity"]) for r in ordered if "delay" in r])
    of_totals("rejected_share", "rejected_quantity", "delivered_quantity")
    of_totals("damaged_share", "damaged_quantity", "delivered_quantity")
    forecast = have("forecast_quantity", "actual_quantity")
    if len({r["unit"] for r in forecast}) > 1:
        notes.append("the forecast differences are not given: the quantities are in different units")
    else:
        mean("forecast_difference", [r["actual_quantity"] - r["forecast_quantity"] for r in forecast])
        mean("forecast_difference_size", [abs(r["actual_quantity"] - r["forecast_quantity"]) for r in forecast])
        of_totals("actual_to_forecast", "actual_quantity", "forecast_quantity")
    mean("change_against_baseline", [r["promoted_units"] / r["baseline_units"] - 1 for r in have("promoted_units", "baseline_units") if r["baseline_units"]])

    for missing, names in (("no promised or no delivered date: neither late nor on time", DATES), ("no ordered or no delivered quantity: in no fill rate", QUANTITIES[:2]),
                           ("no forecast or no actual quantity: in no forecast difference", QUANTITIES[4:6]), ("no baseline or no promoted units: in no change", QUANTITIES[6:8])):
        if half := sum(any(name in r for name in names) and not all(name in r for name in names) for r in read):
            notes.append(f"{half} with {missing}")
    for name, of in (("ordered_quantity", "fill rate"), ("baseline_units", "change")):
        if nought := sum(r.get(name) == 0 for r in read):
            notes.append(f"{nought} with {name} 0: in no {of} of its own")
    return out, notes


class VerifiedOutcomeLearningBlock(UniversalBlock):
    """Outcomes somebody verified, and the figures of each item from all of them."""

    name = "verified_outcome_learning"
    version = "1.1.0"
    description = (
        "Keeps outcomes with who verified them and from which document, and works out a profile for each project and item again from all "
        "verified ones: delay, on time, fill rate, on time in full, rejected, damaged, forecast difference, change against a baseline, each with "
        "the number of cases it comes from and what was not counted. An outcome nobody verified is stored and counts nowhere. No grades, no "
        "advice, no model is trained. Kept in a file under DATA_DIR, for each customer apart."
    )
    layer = 3
    tags = ["learning", "verified-outcome", "supplier", "forecast", "retail"]
    requires = []

    default_config = {}
    keeps = ("_events", "_profiles",)
    one_call = True
    ACTIONS = ("validate", "record", "profile", "modules")

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "record", "tenant_id": "t1", "project_id": "p1", "module": "supplier_fulfilment", "payload": {"supplier_id": "s1", "order_id": "o1", "promised_date": "2026-01-10", "delivered_date": "2026-01-13", "ordered_quantity": 100, "delivered_quantity": 50}, "verified_by": "u1", "source_document_id": "delivery note 7", "deduplication_key": "k1", "verification_status": "verified"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._events: Dict[str, Dict[str, Any]] = {}
        #: Which verified outcomes a customer has, by module, in the order they were applied.
        self._profiles: Dict[str, Dict[str, Any]] = {}

    @only_what_is_said(keep=("payload",))
    async def process(self, input_data, params=None):
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(payload.get("action", "record")).lower()
        try:
            modules = _modules(payload, self.config)
            if action == "validate":
                module = str(payload.get("module", ""))
                if module not in modules:
                    return _envelope("error", error=f"unknown_module:{module}")
                missing = _missing(modules[module], payload.get("payload"))
                try:
                    _read(payload.get("payload") or {})
                    wrong = None
                except ValueError as exc:
                    wrong = str(exc)
                return _envelope("ok", {"valid": not missing and not wrong, "missing": missing, "wrong": wrong})
            if action == "record":
                return self._record(payload, modules)
            if action == "profile":
                return self._profile(payload)
            if action == "modules":
                return _envelope("ok", {"modules": sorted(modules), "fields": modules, "figures": HOW})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": list(self.ACTIONS)})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        said = [words.get("modules") for words in (params, input_data) if isinstance(words, dict)]
        if len(said) == 2 and None not in said and not alike(*said):
            return _envelope("error", error="modules is said beside the input and differently in it; it is not the request's to change or to add to")
        return own_envelope(await super().execute(input_data, params), "verified_outcome_learning")

    def _record(self, payload: Dict[str, Any], modules: Dict[str, Dict[str, List[str]]]) -> Dict[str, Any]:
        tenant_id = str(payload.get("tenant_id", ""))
        project_id = str(payload.get("project_id", ""))
        if not tenant_id or not project_id:
            return _envelope("error", error="tenant_id and project_id are mandatory")
        module = str(payload.get("module", ""))
        if module not in modules:
            return _envelope("error", error=f"unknown_module:{module}")
        outcome = payload.get("payload") or {}
        missing = _missing(modules[module], outcome)
        if missing:
            return _envelope("refused", error=f"payload missing required fields: {', '.join(missing)}")
        try:
            _read(outcome)
        except ValueError as wrong:
            return _envelope("refused", error=f"payload: {wrong}")
        status = str(payload.get("verification_status") or "unverified")
        if status == "verified" and not payload.get("verified_by"):
            return _envelope("refused", error="a verified outcome names who verified it: verified_by")
        event = {
            "id": _id(tenant_id, project_id, module, payload.get("deduplication_key") or outcome),
            "tenant_id": tenant_id,
            "project_id": project_id,
            "module": module,
            "item": self._item(modules[module], outcome),
            "payload": outcome,
            "verified_by": str(payload.get("verified_by", "")),
            "source_document_id": payload.get("source_document_id"),
            "deduplication_key": str(payload.get("deduplication_key", "")),
            "verification_status": status,
            "recorded_at": _now(),
        }
        there = self._events.get(event["id"])
        if there and there["verification_status"] == "verified":
            if there["payload"] != outcome:
                return _envelope("refused", error="another outcome is verified under this deduplication_key; this one was not recorded", detail={"event": there})
            return _envelope("ok", {"event": there, "applied": False, "already_applied": True})
        self._events[event["id"]] = event
        if status == "verified":
            # Verified only: profiles update.
            profile = self._profiles.setdefault(tenant_id, {"module_events": {}, "last_event_id": None})
            profile["module_events"].setdefault(module, []).append(event["id"])
            profile["last_event_id"] = event["id"]
            return _envelope("ok", {"event": event, "applied": True, "item": self._worked_out(event, self._verified(tenant_id, project_id, module, event["item"]))})
        # Unverified events are stored but must not update profiles.
        return _envelope("ok", {"event": event, "applied": False})

    @staticmethod
    def _item(module: Dict[str, List[str]], outcome: Dict[str, Any]) -> Dict[str, str]:
        return {field: str(outcome[field]).strip() for field in module["item"] if not _nothing(outcome.get(field))}

    def _item_of(self, event: Dict[str, Any]) -> Dict[str, str]:
        """An event of before did not say its item: it is that of the block's own module."""
        return event["item"] if "item" in event else self._item(_MODULES.get(event["module"], {"item": []}), event["payload"])

    def _verified(self, tenant_id: str, project_id: Optional[str] = None, module: Optional[str] = None, item: Optional[Mapping] = None) -> List[Dict[str, Any]]:
        """The verified outcomes of one customer, in the order they were applied; of one project, module or item where it is named."""
        ids = [i for name, ids in self._profiles.get(tenant_id, {}).get("module_events", {}).items() if module in (None, name) for i in ids]
        found = [self._events[i] for i in ids if i in self._events]
        return [e for e in found if project_id in (None, e["project_id"]) and (item is None or all(self._item_of(e).get(k) == str(v).strip() for k, v in item.items()))]

    def _worked_out(self, event: Dict[str, Any], events: List[Dict[str, Any]]) -> Dict[str, Any]:
        item = self._item_of(event)
        events = [e for e in events if self._item_of(e) == item]
        figures, notes = _figures(events)
        return {"project_id": event["project_id"], "module": event["module"], "item": item, "outcomes": len(events), "figures": figures, "not_counted": notes,
                "event_ids": [e["id"] for e in events]}

    def _profile(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if not payload.get("tenant_id"):
            return _envelope("error", error="tenant_id is mandatory")
        tenant_id = str(payload["tenant_id"])
        project_id = str(payload["project_id"]) if payload.get("project_id") else None
        module, item = payload.get("module"), payload.get("item")
        if item is not None and not isinstance(item, Mapping):
            raise ValueError('item is an object of the fields that make it, like {"supplier_id": "s1"}')
        events = self._verified(tenant_id, project_id, module, item)
        groups: Dict[str, List[Dict[str, Any]]] = {}
        for event in events:
            groups.setdefault(json.dumps([event["project_id"], event["module"], self._item_of(event)], sort_keys=True, ensure_ascii=False), []).append(event)
        if not events:
            whole: Dict[str, Any] = {}
        else:
            by_module: Dict[str, List[str]] = {}
            for event in events:
                by_module.setdefault(event["module"], []).append(event["id"])
            last = self._profiles[tenant_id]["last_event_id"]
            ids = {event["id"] for event in events}
            newest = max(events, key=lambda e: e.get("recorded_at", ""))["id"]
            whole = {"module_events": by_module, "last_event_id": last if last in ids else newest}
        return _envelope("ok", {"profile": whole, "items": [self._worked_out(group[0], group) for group in groups.values()], "figures": HOW if groups else {}})
