"""The trail asked with an action and an object, answered with an object: ``success``, or ``error`` with the reason."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from .entry import NOW, NotSaved, Refused
from .trail import Trail

#: Each filter of a question, and the name of the same thing in an entry.
FILTERS = {"action_name": "action", "category": "category", "principal_id": "principal_id", "resource_type": "resource_type",
           "resource_id": "resource_id", "project_id": "project_id"}


def customer_of(data: dict[str, Any], params: dict[str, Any]) -> Any:
    """The customer, from the call's parameters or its input. Two different ones are refused, never chosen between."""
    given = [where["tenant_id"] for where in (params, data) if where.get("tenant_id") is not None]
    if len(given) == 2 and given[0] != given[1]:
        raise Refused("tenant_id says two different customers")
    return given[0] if given else None


def _either(data: dict[str, Any], first: str, second: str) -> Any:
    given = [data[name] for name in (first, second) if data.get(name) is not None]
    if len(given) == 2 and given[0] != given[1]:
        raise Refused(f"{first} and {second} say different things")
    return given[0] if given else None


def _log(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    category, kind_of_record = data.get("category", "system"), data.get("resource_type")
    entry = trail.record(
        tenant_id, _either(data, "principal_id", "user_id"), _either(data, "action_name", "event"), data.get("when", NOW),
        resource_type=category if kind_of_record is None else kind_of_record, resource_id=data.get("resource_id"), project_id=data.get("project_id"),
        category=category, status=data.get("status", "ok"), details=data.get("details"),
    )
    return {"entry": entry, "evidence_id": entry["id"], "saved_in": entry["saved_in"]}


def _filters(data: dict[str, Any]) -> dict[str, Any]:
    asked = {**data, "principal_id": _either(data, "principal_id", "user_id")}
    return {name: asked[name] for name in FILTERS if asked.get(name) is not None}


def _query(trail: Trail, tenant_id: Any, data: dict[str, Any], **page: Any) -> dict[str, Any]:
    filters = _filters(data)
    found = trail.read(tenant_id, since=data.get("since"), until=data.get("until"), **page,
                       **{FILTERS[name]: value for name, value in filters.items()})
    times = {name: data[name] for name in ("since", "until") if data.get(name) is not None}
    return {**found, "filters": {**filters, **times}}


def _export(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    return {"format": "json", **_query(trail, tenant_id, data, limit=None)}


def _verify(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    return trail.verify(tenant_id, data.get("known"))


def _stats(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    counts = trail.counts(tenant_id)
    return {"log_count": counts["log"], "evidence_count": sum(counts.values()), "by_kind": counts}


ACTIONS: dict[str, Callable[[Trail, Any, dict[str, Any]], dict[str, Any]]] = {
    "log": _log,
    "query": lambda trail, who, data: _query(trail, who, data, limit=data.get("limit", 100), before=data.get("before")),
    "export": _export,
    "verify_chain": _verify,
    "tamper_check": _verify,
    "get_stats": _stats,
}


def answer(trail: Callable[[], Trail], action: Any, data: Any, params: dict[str, Any] | None = None,
           actions: dict[str, Callable[..., dict[str, Any]]] = ACTIONS) -> dict[str, Any]:
    """Do one action of ``actions``. ``trail`` opens the trail and is called only for an action there is. Never raises
    for what a caller sent, for a database that does not answer, or for an entry that was not saved."""
    try:
        if not isinstance(data, dict):
            raise Refused(f"the input must be an object, not {type(data).__name__}")
        if not isinstance(action, str) or action not in actions:
            raise Refused(f"unknown action {action!r}; there are: {', '.join(actions)}")
        return {"status": "success", **actions[action](trail(), customer_of(data, params or {}), data)}
    except Refused as exc:
        return {"status": "error", "error": str(exc)}
    except NotSaved as exc:
        return {"status": "error", "error": f"the entry is NOT saved: {exc}", "saved_in": None}
    except SQLAlchemyError as exc:
        return {"status": "error", "error": f"the audit database could not be used ({type(exc).__name__})"}
