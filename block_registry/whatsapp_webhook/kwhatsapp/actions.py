"""The same number asked by name, with plain values in and out."""

from __future__ import annotations

import base64
from dataclasses import asdict
from typing import Any

from .errors import Refused, WhatsAppError
from .whatsapp import WhatsApp


def _receive(w: WhatsApp, headers: Any = None, body: Any = None) -> dict[str, Any]:
    """The body is the request's raw text, not JSON that was read and written again: that would change the signature."""
    if not isinstance(body, str) or not isinstance(headers, dict):
        raise Refused("needs headers as an object and body as the raw text of the request")
    return asdict(w.receive(headers, body.encode("utf-8")))


def _media(w: WhatsApp, ref: Any = None, **more: Any) -> dict[str, Any]:
    content, mime_type = w.media(ref, **more)
    return {"mime_type": mime_type, "size": len(content), "content_base64": base64.b64encode(content).decode()}


def _status(w: WhatsApp) -> dict[str, Any]:
    return {"can_receive": not w.missing("app_secret", "phone_number_id", "verify_token"),
            "can_send": not w.missing("access_token", "phone_number_id", "api_version"), "missing": w.missing()}


ACTIONS = {
    "handshake": lambda w, query=None: {"challenge": w.handshake(query)},
    "receive": _receive,
    "send_text": lambda w, to=None, text=None, reply_to="": {"message_id": w.send_text(to, text, reply_to)},
    "send_template": lambda w, to=None, name=None, language=None, values=(), extra=(): {
        "message_id": w.send_template(to, name, language, values, extra)},
    "window": lambda w, to=None: w.window(to),
    "message_status": lambda w, message_id=None: {"statuses": w.message_status(message_id)},
    "media": _media,
    "status": _status,
}


def act(whatsapp: Any, action: Any, given: Any) -> dict[str, Any]:
    """``whatsapp`` is one, or a function that opens it. The answer has ``status``: ok, refused, unavailable, error or
    unknown. ``sent`` is null when nobody can tell whether a message went out."""
    try:
        if not isinstance(given, dict):
            raise Refused("the input has to be an object with an action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"action has to be one of {', '.join(ACTIONS)}")
        given = {k: v for k, v in given.items() if k != "action"}
        try:
            return {"status": "ok", **ACTIONS[action](whatsapp if isinstance(whatsapp, WhatsApp) else whatsapp(), **given)}
        except TypeError as exc:
            if "unexpected keyword argument" not in str(exc):
                raise
            raise Refused(f"{action} does not take {str(exc).rsplit(' ', 1)[-1]}") from None
    except WhatsAppError as error:
        return {"status": error.status, "reason": str(error), "sent": error.sent}
