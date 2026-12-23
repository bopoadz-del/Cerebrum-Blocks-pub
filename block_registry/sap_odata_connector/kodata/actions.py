"""The same readings asked by name, with plain values in and out."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from .errors import NotSetUp, ODataError, Refused
from .onecall import NotOneCall, one_call
from .sap import Sap

ASK = ("select", "where", "order", "top", "expand", "max_rows")
ACTIONS = {"status": (), "capabilities": (), "list_gl_accounts": ASK, "list_po_headers": ASK, "read": ("service", "entity", "version", *ASK)}


def gather(inside: Any, beside: Any) -> tuple[Any, dict[str, Any]]:
    """``(action, fields)`` of a call. ``inside`` is the input, which may be what a request sent; ``beside`` is what the product
    says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, dict):
        raise Refused("the input has to be an object with an action")
    try:
        given = one_call(inside, beside)
    except NotOneCall as exc:
        raise Refused(str(exc)) from None
    return given.pop("action", None), given


def act(sap: Sap, action: Any, given: Any) -> dict[str, Any]:
    """The answer has ``status``: ok, refused, unavailable when a setting is missing, or error. An exact number is a text."""
    try:
        if not isinstance(given, dict):
            raise Refused("the input has to be an object with an action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"unknown action: {action!r}. This block only reads, by {', '.join(ACTIONS)}")
        given = {k: v for k, v in given.items() if k != "action"}
        if other := sorted(str(k) for k in set(given) - set(ACTIONS[action])):
            raise Refused(f"{action} does not take {', '.join(other)}")
        return {"status": "ok", **_answer(sap, action, given)}
    except NotSetUp as error:
        return {"status": error.status, "reason": str(error), "missing": error.missing}
    except ODataError as error:
        return {"status": error.status, "reason": str(error)}


def _answer(sap: Sap, action: str, given: dict[str, Any]) -> dict[str, Any]:
    if action == "status":
        out: dict[str, Any] = {}
        for name, ready in (("", ""), ("gl_accounts_", "SAP_GL_ACCOUNTS"), ("po_headers_", "SAP_PO_HEADERS")):
            missing, wrong = sap.missing(ready), sap.wrong(ready)
            out |= {f"{name}configured": not missing and not wrong, f"{name}missing": missing, f"{name}wrong": wrong or None}
        return {**out, "note": "read from the settings alone: SAP was not asked, so whether it accepts the sign-in is not known"}
    if action == "capabilities":
        return {"supported_actions": list(ACTIONS), "implemented": ["list_gl_accounts", "list_po_headers", "read"], "writes": False}
    if action == "read":
        out = sap.read(given.pop("service", None), given.pop("entity", None), **given)
    else:
        out = (sap.gl_accounts if action == "list_gl_accounts" else sap.purchase_orders)(**given)
    return {"rows": _text(out.rows), "count": len(out.rows), "pages": out.pages, "may_be_more": out.may_be_more}


def _text(value: Any) -> Any:
    if isinstance(value, Decimal):
        return f"{value:f}"
    if isinstance(value, list):
        return [_text(v) for v in value]
    return {k: _text(v) for k, v in value.items()} if isinstance(value, dict) else value
