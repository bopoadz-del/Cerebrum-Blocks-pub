"""The trail asked with an action and an object, answered with an object: ``success``, or ``error`` with the reason."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from .call import CUSTOMER, PLACE, Act, the_action, the_fields
from .entry import NOW, NotSaved, Refused
from .trail import DAMAGE, EVIDENCE, LOG, Trail

#: Each filter of a question, and the name of the same thing in an entry.
FILTERS = {"action_name": "action", "category": "category", "principal_id": "principal_id", "resource_type": "resource_type",
           "resource_id": "resource_id", "project_id": "project_id"}
WHO, WHAT = ("principal_id", "user_id"), ("action_name", "event")


def _either(data: dict[str, Any], first: str, second: str) -> Any:
    given = [data[name] for name in (first, second) if data.get(name) is not None]
    if len(given) == 2 and given[0] != given[1]:
        raise Refused(f"{first} and {second} say different things")
    return given[0] if given else None


def _log(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    category, kind_of_record = data.get("category", "system"), data.get("resource_type")
    entry = trail.record(
        tenant_id, data.get("principal_id"), _either(data, *WHAT), data.get("when", NOW),
        resource_type=category if kind_of_record is None else kind_of_record, resource_id=data.get("resource_id"), project_id=data.get("project_id"),
        category=category, status=data.get("status", "ok"), details=data.get("details"),
    )
    return {"entry": entry, "evidence_id": entry["id"], "saved_in": entry["saved_in"]}


def _filters(data: dict[str, Any]) -> dict[str, Any]:
    asked = {**data, "principal_id": _either(data, *WHO), "action_name": _either(data, *WHAT)}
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
    # the whole chain, always: the links between one project's records run through the others'
    return trail.verify(tenant_id, data.get("known"))


def _stats(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    counts = trail.counts(tenant_id)
    return {"log_count": counts[LOG], "evidence_count": counts[EVIDENCE], "damage_count": counts[DAMAGE], "entry_count": sum(counts.values())}


_SAID = (*WHO, *WHAT, "category", "resource_type", "resource_id", "project_id")
_TIMES = ("since", "until")
VERIFY = Act(_verify, (CUSTOMER, "known"))
#: The first one is done when none is named.
ACTIONS: dict[str, Act] = {
    "log": Act(_log, (CUSTOMER, *_SAID, "when", "status", "details"), WHO),
    "query": Act(lambda trail, customer, data: _query(trail, customer, data, limit=data.get("limit", 100), before=data.get("before")),
                 (CUSTOMER, *_SAID, *_TIMES, "limit", "before")),
    "export": Act(_export, (CUSTOMER, *_SAID, *_TIMES)),
    "verify_chain": VERIFY,
    "tamper_check": VERIFY,
    "get_stats": Act(_stats, (CUSTOMER,)),
}


def answer(trail: Callable[[], Trail] | None, action: Any, data: Any, params: dict[str, Any] | None = None,
           actions: dict[str, Act] = ACTIONS) -> dict[str, Any]:
    """Do one action of ``actions``. ``data`` is the input, which may be what a request sent; ``action`` and ``params``
    are what the program says beside it. ``trail`` opens the trail and is called only for an action there is; with None
    the call itself says where: ``database_url``, ``folder``, ``secret``. Never raises for what a caller sent, for a
    database that does not answer, or for an entry that was not saved."""
    try:
        if not isinstance(data, dict):
            raise Refused(f"the input must be an object, not {type(data).__name__}")
        beside, inside = dict(params or {}), dict(data)
        action = the_action(action, beside, inside, next(iter(actions)))
        if not isinstance(action, str) or action not in actions:
            raise Refused(f"unknown action {action!r}; there are: {', '.join(actions)}")
        act = actions[action]
        said = the_fields(action, act, beside, inside, () if trail else PLACE)
        opened = trail() if trail else Trail(*(said.get(name) for name in PLACE))
        return {"status": "success", **act.do(opened, said.get(CUSTOMER), said)}
    except Refused as exc:
        return {"status": "error", "error": str(exc)}
    except NotSaved as exc:
        return {"status": "error", "error": f"the entry is NOT saved: {exc}", "saved_in": None}
    except SQLAlchemyError as exc:
        return {"status": "error", "error": f"the audit database could not be used ({type(exc).__name__})"}
