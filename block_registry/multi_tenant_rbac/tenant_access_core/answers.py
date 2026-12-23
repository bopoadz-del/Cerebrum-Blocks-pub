"""The same block asked with an action and an object, answered with an object. A ``status`` of ok means it is done, or
allowed; everything else is ``error`` with the reason, so a caller who reads only ``status`` lets nobody in."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from .access import MEMBER, WHOLE_CUSTOMER, Access
from .store import Refused


def _error(why: str, code: int, **more: Any) -> dict[str, Any]:
    return {"status": "error", "error": why, "code": code, **more}


def _one_of(data: dict[str, Any], first: str, second: str) -> Any:
    """A field that goes by two names; given twice, both must say the same."""
    given = [data[name] for name in (first, second) if name in data]
    if len(given) == 2 and given[0] != given[1]:
        raise Refused(f"{first} and {second} say different things")
    return given[0] if given else None


def _resource(data: dict[str, Any]) -> Any:
    return _one_of(data, "resource_id", "project_id")


def _by(data: dict[str, Any]) -> dict[str, Any]:
    return {"asked_by": data.get("asked_by")}


def _create_tenant(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    owner = _one_of(data, "owner_id", "asked_by")  # who asks for a customer is its first owner
    made = access.create_customer(data.get("tenant_id"), owner, data.get("name"),
                                  permissions=data.get("permissions"), roles=data.get("roles"))
    return {"tenant_id": made["customer"], "name": made["name"], "owner_id": made["owner"]}


def _create_project(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    owner = _one_of(data, "asked_by", "owner_id")  # who asks for a resource is its owner
    made = access.create_resource(data.get("tenant_id"), _resource(data), data.get("name"), asked_by=owner)
    return {"project_id": made["resource"], "resource_id": made["resource"], "name": made["name"], "owner_id": made["owner"]}


def _list_tenants(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    found = access.customers_of(data.get("user_id"))
    return {"tenants": [c["customer"] for c in found],
            "memberships": [{"tenant_id": c["customer"], "name": c["name"], "role": c["role"]} for c in found]}


def _list_projects(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    found = access.resources_of(data.get("tenant_id"), data.get("user_id"))
    return {"projects": [r["resource"] for r in found],
            "resources": [{"resource_id": r["resource"], "name": r["name"]} for r in found]}


def _list_members(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    found = access.members(data.get("tenant_id"), **_by(data))
    return {"members": [{"user_id": m["person"], "role": m["role"]} for m in found]}


def _member(access: Access, data: dict[str, Any], change: Callable[..., dict[str, str]], role: Any) -> dict[str, Any]:
    out = change(data.get("tenant_id"), data.get("user_id"), role, **_by(data))
    return {"user_id": out["person"], "role": out["role"]}


def _put_on(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    out = access.put_on(data.get("tenant_id"), _resource(data), data.get("user_id"), data.get("role"), **_by(data))
    return {"resource_id": out["resource"], "user_id": out["person"], "role": out["role"]}


def _check(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    named = "resource_id" in data or "project_id" in data
    said = access.check(data.get("tenant_id"), data.get("user_id"), data.get("permission"),
                          _resource(data) if named else WHOLE_CUSTOMER)
    if not said:
        return _error(f"permission denied: {said.reason}", 403, allowed=False, reason=said.reason)
    return {"allowed": True, "reason": said.reason}


def _done(result: None) -> dict[str, Any]:
    return {}


#: Each action, and what it answers beside ``status``.
ACTIONS: dict[str, Callable[[Access, dict[str, Any]], dict[str, Any]]] = {
    "create_tenant": _create_tenant,
    "list_tenants": _list_tenants,
    "add_permissions": lambda a, d: {"added": a.add_permissions(d.get("tenant_id"), d.get("permissions"), **_by(d))},
    "set_role": lambda a, d: a.set_role(d.get("tenant_id"), d.get("role"), d.get("permissions"), **_by(d)),
    "remove_role": lambda a, d: _done(a.remove_role(d.get("tenant_id"), d.get("role"), **_by(d))),
    "list_roles": lambda a, d: {"roles": a.roles(d.get("tenant_id"), **_by(d))},
    "add_member": lambda a, d: _member(a, d, a.add_member, d.get("role", MEMBER)),
    "change_member": lambda a, d: _member(a, d, a.change_member, d.get("role")),
    "remove_member": lambda a, d: _done(a.remove_member(d.get("tenant_id"), d.get("user_id"), **_by(d))),
    "list_members": _list_members,
    "create_project": _create_project,
    "remove_project": lambda a, d: _done(a.remove_resource(d.get("tenant_id"), _resource(d), **_by(d))),
    "put_on_project": _put_on,
    "take_off_project": lambda a, d: _done(a.take_off(d.get("tenant_id"), _resource(d), d.get("user_id"), **_by(d))),
    "list_projects": _list_projects,
    "check": _check,
}


def answer(access: Access | Callable[[], Access], action: Any, data: Any) -> dict[str, Any]:
    """Do one action. ``access`` may be a function that opens it: it is called only for an action there is. Never raises
    for what a caller sent, or for a database that does not answer."""
    if not isinstance(data, dict):
        return _error(f"the input must be an object, not {type(data).__name__}", 400)
    if not isinstance(action, str) or action not in ACTIONS:
        return _error(f"unknown action {action!r}; there are: {', '.join(ACTIONS)}", 400)
    try:
        return {"status": "ok", **ACTIONS[action](access if isinstance(access, Access) else access(), data)}
    except Refused as exc:
        return _error(str(exc), exc.code)
    except SQLAlchemyError as exc:
        return _error(f"the database could not be used ({type(exc).__name__}); nothing was changed", 503)
