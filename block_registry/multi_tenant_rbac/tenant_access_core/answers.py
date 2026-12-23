"""The same block asked with an action and an object, answered with an object. A ``status`` of ok means it is done, or
allowed; everything else is ``error`` with the reason, so a caller who reads only ``status`` lets nobody in."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import SQLAlchemyError

from .access import MEMBER, WHOLE_CUSTOMER, Access
from .call import CUSTOMER, SERVER, Act, the_action, the_fields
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


def _person(data: dict[str, Any]) -> Any:
    """The person an action is about. A server keeps ``user_id`` for who is signed in, so there it is ``member_id``."""
    return _one_of(data, "user_id", "member_id")


def _rights(data: dict[str, Any]) -> Any:
    """The permissions of a role or a customer. A server takes ``permissions`` out of a request, so there they are ``rights``."""
    return _one_of(data, "permissions", "rights")


def _by(data: dict[str, Any]) -> dict[str, Any]:
    return {"asked_by": data.get("asked_by")}


def _create_tenant(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    made = access.create_customer(data.get("tenant_id"), data.get("owner_id"), data.get("name"),
                                  permissions=_rights(data), roles=data.get("roles"))
    return {"tenant_id": made["customer"], "name": made["name"], "owner_id": made["owner"]}


def _create_project(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    made = access.create_resource(data.get("tenant_id"), _resource(data), data.get("name"), **_by(data))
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
    out = change(data.get("tenant_id"), _person(data), role, **_by(data))
    return {"user_id": out["person"], "role": out["role"]}


def _put_on(access: Access, data: dict[str, Any]) -> dict[str, Any]:
    out = access.put_on(data.get("tenant_id"), _resource(data), _person(data), data.get("role"), **_by(data))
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


def _signed_in(beside: dict[str, Any]) -> dict[str, Any]:
    """The words of a server that calls every block in one way, as this block says them: its ``user_id`` is the signed-in
    person, who is the one that asks. Nobody asks in another's name."""
    if SERVER not in beside:
        return beside
    person = beside.get("user_id")
    for name in ("asked_by", "owner_id"):
        if beside.get(name) is not None and beside[name] != person:
            raise Refused(f"{name} names another person than the one who is signed in; what is asked is asked by the person signed in", 403)
    return {**{field: value for field, value in beside.items() if field not in ("asked_by", "owner_id")}, "asked_by": person}


_BY, _RESOURCE = ("asked_by",), ("resource_id", "project_id")
#: The names a field goes by: the second one is for a server that keeps the first for itself.
_PERSON, _RIGHTS = ("user_id", "member_id"), ("permissions", "rights")
#: Who it is asked for and who asks are one person here: nobody asks what another one sees.
_SELF = ("user_id", "asked_by")
#: Each action: what it answers beside ``status``, the fields it takes, and those of them that say who asks.
ACTIONS: dict[str, Act] = {
    # who asks for a customer is its first owner
    "create_tenant": Act(_create_tenant, (CUSTOMER, "owner_id", "asked_by", "name", *_RIGHTS, "roles"), ("owner_id", "asked_by")),
    "list_tenants": Act(_list_tenants, _SELF, _SELF),
    "add_permissions": Act(lambda a, d: {"added": a.add_permissions(d.get("tenant_id"), _rights(d), **_by(d))},
                           (CUSTOMER, *_RIGHTS, *_BY), _BY),
    "set_role": Act(lambda a, d: a.set_role(d.get("tenant_id"), d.get("role"), _rights(d), **_by(d)),
                    (CUSTOMER, "role", *_RIGHTS, *_BY), _BY),
    "remove_role": Act(lambda a, d: _done(a.remove_role(d.get("tenant_id"), d.get("role"), **_by(d))), (CUSTOMER, "role", *_BY), _BY),
    "list_roles": Act(lambda a, d: {"roles": a.roles(d.get("tenant_id"), **_by(d))}, (CUSTOMER, *_BY), _BY),
    "add_member": Act(lambda a, d: _member(a, d, a.add_member, d.get("role", MEMBER)), (CUSTOMER, *_PERSON, "role", *_BY), _BY),
    "change_member": Act(lambda a, d: _member(a, d, a.change_member, d.get("role")), (CUSTOMER, *_PERSON, "role", *_BY), _BY),
    "remove_member": Act(lambda a, d: _done(a.remove_member(d.get("tenant_id"), _person(d), **_by(d))), (CUSTOMER, *_PERSON, *_BY), _BY),
    "list_members": Act(_list_members, (CUSTOMER, *_BY), _BY),
    # who asks for a resource is its owner
    "create_project": Act(_create_project, (CUSTOMER, *_RESOURCE, "name", "asked_by", "owner_id"), ("asked_by", "owner_id")),
    "remove_project": Act(lambda a, d: _done(a.remove_resource(d.get("tenant_id"), _resource(d), **_by(d))), (CUSTOMER, *_RESOURCE, *_BY), _BY),
    "put_on_project": Act(_put_on, (CUSTOMER, *_RESOURCE, *_PERSON, "role", *_BY), _BY),
    "take_off_project": Act(lambda a, d: _done(a.take_off(d.get("tenant_id"), _resource(d), _person(d), **_by(d))),
                            (CUSTOMER, *_RESOURCE, *_PERSON, *_BY), _BY),
    "list_projects": Act(_list_projects, (CUSTOMER, *_SELF), _SELF),
    "check": Act(_check, (CUSTOMER, *_SELF, "permission", *_RESOURCE), _SELF),
}


def answer(access: Access | Callable[[], Access] | None, action: Any, data: Any, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """Do one action. ``data`` is the input, which may be what a request sent; ``action`` and ``params`` are what the
    program says beside it. ``access`` may be a function that opens it: it is called only for an action there is; with
    None the call itself says where, in ``database_url``. Never raises for what a caller sent, or for a database that
    does not answer."""
    if not isinstance(data, dict):
        return _error(f"the input must be an object, not {type(data).__name__}", 400)
    beside, inside = dict(params or {}), dict(data)
    no: dict[str, Any] = {}
    try:
        action = the_action(action, beside, inside)
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"unknown action {action!r}; there are: {', '.join(ACTIONS)}")
        no = {"allowed": False} if action == "check" else {}
        said = the_fields(action, ACTIONS[action], _signed_in(beside), inside, () if access else ("database_url",), rights_checked=True)
        if access is None:
            access = Access(said.get("database_url"))
        return {"status": "ok", **ACTIONS[action].do(access if isinstance(access, Access) else access(), said)}
    except Refused as exc:
        return _error(str(exc), exc.code, **no, **({"reason": str(exc)} if no else {}))
    except SQLAlchemyError as exc:
        return _error(f"the database could not be used ({type(exc).__name__}); nothing was changed", 503, **no)
