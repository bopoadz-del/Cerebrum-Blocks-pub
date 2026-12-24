"""The same number asked by name, with plain values in and out."""

from __future__ import annotations

import base64
import sqlite3
from dataclasses import asdict
from inspect import signature
from typing import Any

from .errors import Refused, WhatsAppError
from .onecall import NotOneCall, one_call
from .whatsapp import LARGEST_ATTACHMENT, RECEIVES, SENDS, WhatsApp

_SAVE = ("Nothing of this is marked as seen yet. Save the messages and statuses, each under its message_id, then call the action saved with this "
         "receipt, and only then answer the service with 200. If saving fails, answer 500 and do not call saved: the service delivers again, and "
         "they are given again")
_NOTHING_NEW = "No message and no status here is new, so there is no receipt and nothing to mark. Answer the service with 200"
_OTHER = (". What stands in other_changes is no message and no status, such as a notice about the account or a template: it is never marked, "
          "so save what matters of it before you answer the service")


def _receive(w: WhatsApp, headers: Any = None, body: Any = None) -> dict[str, Any]:
    """The body is the request's raw text, not JSON that was read and written again: that would change the signature."""
    if not isinstance(body, str) or not isinstance(headers, dict):
        raise Refused("needs headers as an object and body as the raw text of the request")
    try:
        raw = body.encode("utf-8")
    except UnicodeEncodeError:
        raise Refused("the body is not the text of a request: it holds half a character") from None
    out = asdict(w.receive(headers, raw))
    unread = ". The records in unread could not be taken apart and are never marked: keep them if they matter" if out["unread"] else ""
    unread += _OTHER if out["other_changes"] else ""
    return {**out, "receipt": out["receipt"] or None, "marked_as_seen": False if out["receipt"] else None,
            "next": (_SAVE if out["receipt"] else _NOTHING_NEW) + unread}


def _media(w: WhatsApp, ref: Any = None, limit: Any = LARGEST_ATTACHMENT) -> dict[str, Any]:
    content, mime_type = w.media(ref, limit)
    return {"mime_type": mime_type, "size": len(content), "content_base64": base64.b64encode(content).decode()}


def _status(w: WhatsApp) -> dict[str, Any]:
    """From the settings alone, by the same check that every action makes. The service is not asked."""
    return {"can_receive": w.ready(*RECEIVES, "verify_token"), "can_send": w.ready(*SENDS), "missing": w.missing(), "wrong": w.wrong(),
            "note": "read from the settings alone: only the service knows whether the token and the number's id are good"}


ACTIONS = {
    "handshake": lambda w, query=None: {"challenge": w.handshake(query)},
    "receive": _receive,
    "saved": lambda w, receipt=None: {"marked": w.saved(receipt)},
    "send_text": lambda w, to=None, text=None, reply_to="": {"message_id": w.send_text(to, text, reply_to)},
    "send_template": lambda w, to=None, name=None, language=None, values=(), extra=(): {
        "message_id": w.send_template(to, name, language, values, extra)},
    "window": lambda w, to=None: w.window(to),
    "message_status": lambda w, message_id=None: {"statuses": w.message_status(message_id)},
    "media": _media,
    "status": _status,
}


def _strange(action: str, given: dict[Any, Any]) -> list[str]:
    """The fields the action does not have. What an action works on is its first parameter and no field, whatever it is called."""
    takes = list(signature(ACTIONS[action]).parameters)[1:]
    return [repr(str(name)[:60]) for name in given if name not in takes]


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


def act(whatsapp: Any, action: Any, given: Any) -> dict[str, Any]:
    """``whatsapp`` is one, or a function that opens it. The answer has ``status``: ok, refused, unavailable, error or
    unknown. ``sent`` is null when nobody can tell whether a message went out."""
    try:
        if not isinstance(given, dict):
            raise Refused("the input has to be an object with an action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"action has to be one of {', '.join(ACTIONS)}")
        given = {k: v for k, v in given.items() if k != "action"}
        number = whatsapp if isinstance(whatsapp, WhatsApp) else whatsapp()
        if strange := _strange(action, given):
            raise Refused(f"{action} does not take {', '.join(strange)}")
        return {"status": "ok", **ACTIONS[action](number, **given)}
    except WhatsAppError as error:
        return {"status": error.status, "reason": str(error), "sent": error.sent}
    except (sqlite3.Error, OSError) as error:  # asked before anything is sent; a client's own errors never come this far
        return {"status": "error", "reason": f"the file of what has come in cannot be used: {error}", "sent": False}
