"""A delivery of the service taken apart into plain records."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from .errors import Refused

LISTS = ("messages", "statuses", "errors")
MEDIA = ("audio", "document", "image", "sticker", "video")
NUMBER = re.compile(r"[1-9]\d{6,14}", re.ASCII)  # an international number (E.164): no leading 0, at most 15 digits
_BETWEEN = re.compile(r"[\s().-]")


@dataclass(frozen=True)
class Media:
    """What the sender attached. ``ref`` is what the content is fetched by."""

    ref: str
    mime_type: str
    name: str = ""


@dataclass(frozen=True)
class Message:
    message_id: str
    sender: str  # +614...
    sender_name: str  # as the sender wrote it in WhatsApp; "" when not given
    at: str  # ISO 8601, UTC
    kind: str  # the service's word: text, image, location, reaction ...
    text: str = ""  # what was typed, a caption, or the label of the button that was pressed
    media: Media | None = None
    choice: str = ""  # the product's own id of the button or list row that was chosen
    reply_to: str = ""  # the message this one answers
    other: dict[str, Any] = field(default_factory=dict)  # all that has no field of its own here, as the service gave it: a place, the
    # product of the catalogue that was asked about (context.referred_product), the advertisement (referral), forwarded ...


@dataclass(frozen=True)
class Status:
    """What became of a message the product sent."""

    message_id: str
    status: str  # the service's word: sent, delivered, read, failed
    at: str
    to: str
    errors: list[str] = field(default_factory=list)
    other: dict[str, Any] = field(default_factory=dict)  # what has no field of its own here, as the service gave it: pricing, conversation ...


@dataclass
class Delivery:
    messages: list[Message] = field(default_factory=list)
    statuses: list[Status] = field(default_factory=list)
    receipt: str = ""  # what ``saved`` is called with once the product has them; "" when they are marked, or there is nothing new
    repeated: int = 0  # records the product has saved before, and are not in the lists
    unread: list[dict[str, Any]] = field(default_factory=list)  # {"reason", "record"}: records that could not be taken apart
    other_changes: list[dict[str, Any]] = field(default_factory=list)  # {"field", "value"}: what the service told that is no message and
    # no status, as it gave it: a notice about the account, a template that was turned down, a call ...
    for_other_numbers: int = 0  # records of another number of the same account
    errors: list[str] = field(default_factory=list)  # what the service itself reports as wrong


def address(raw: object) -> str:
    """A phone number in its one written form, so that two spellings of it compare equal."""
    if not isinstance(raw, str) or not raw.strip():
        raise Refused("a phone number is needed, as text")
    if "(0)" in raw:
        raise Refused(f"{raw!r} holds a (0), which is not dialled from abroad: write the number without it")
    digits = _BETWEEN.sub("", raw).removeprefix("+").removeprefix("00")
    if not NUMBER.fullmatch(digits):
        raise Refused(f"{raw!r} is no phone number in international form, such as +614...")
    return "+" + digits


def moment(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, UTC).isoformat()


def problem(error: Any, hide: Callable[[str], str] = str) -> str:
    """The service's own error in one line: its code, then its longest wording. ``hide`` takes out what may not be shown,
    before the line is cut: a secret at the cut would show its first part."""
    if not isinstance(error, dict):
        return hide(str(error))[:300]
    data = error.get("error_data")
    details = data.get("details") if isinstance(data, dict) else None
    words = details or error.get("message") or error.get("title") or "no reason given"
    return hide(f"{error.get('code', 'no code')}: {words}")[:300]


def take_apart(body: bytes, number_id: str) -> Delivery:
    """Every record of a delivery for this number. One that cannot be read does not hold back the others."""
    try:
        data = json.loads(body)
        changes = [c for entry in data["entry"] for c in entry["changes"]]
        values = [c["value"] for c in changes if c.get("field") == "messages"]
        parts = [(v["metadata"]["phone_number_id"] == number_id, _names(v), _rest(v, "messaging_product", "metadata", "contacts", *LISTS),
                  *(list(v.get(k) or []) for k in LISTS)) for v in values]
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        raise Refused(f"the delivery is malformed ({type(exc).__name__}: {exc})") from None
    out = Delivery(other_changes=[{"field": c.get("field"), "value": c.get("value")} for c in changes if c.get("field") != "messages"])
    for ours, names, more, messages, statuses, errors in parts:
        if not ours:
            out.for_other_numbers += len(messages) + len(statuses) + bool(more)
            continue
        out.other_changes += [{"field": "messages", "value": more}] if more else []
        out.errors += [problem(e) for e in errors]
        for raw in messages:
            _keep(out.messages, out.unread, raw, lambda m, names=names: _message(m, names))
        for raw in statuses:
            _keep(out.statuses, out.unread, raw, _status)
    return out


def _names(value: dict[str, Any]) -> dict[str, str]:
    return {str(c.get("wa_id")): str((c.get("profile") or {}).get("name") or "") for c in value.get("contacts") or [] if isinstance(c, dict)}


def _keep(into: list[Any], unread: list[dict[str, Any]], raw: Any, read: Any) -> None:
    try:
        into.append(read(raw))
    except (Refused, ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError) as exc:
        unread.append({"reason": f"{type(exc).__name__}: {exc}", "record": raw})


def _id(value: Any) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError("it has no id")
    return value


def _message(m: dict[str, Any], names: dict[str, str]) -> Message:
    kind, text, choice, media, read = m["type"], "", "", None, ()
    part = m.get(kind)
    if kind == "text":
        text, read = part["body"], ("body",)
    elif kind in MEDIA:
        media = Media(_id(part["id"]), str(part["mime_type"]), str(part.get("filename") or ""))
        text, read = part.get("caption") or "", ("id", "mime_type", "filename", "caption", "sha256")
    elif kind == "button":
        text, choice, read = part["text"], part.get("payload") or "", ("text", "payload")
    elif kind == "interactive" and part.get("type") in ("button_reply", "list_reply"):
        chosen = part[part["type"]]
        text, choice = chosen["title"], chosen["id"]
        more = _rest(chosen, "title", "id")  # the second line of a list's row
        part = {**_rest(part, "type", part["type"]), **({part["type"]: more} if more else {})}
    other = _rest(m, "from", "id", "timestamp", "type", "context", kind)
    for name, held, taken in ((kind, part, read), ("context", m.get("context"), ("id", "from"))):
        left = _rest(held, *taken) if isinstance(held, dict) else held
        if left:
            other[name] = left
    return Message(_id(m["id"]), address(m["from"]), names.get(str(m["from"]), ""), moment(int(m["timestamp"])), str(kind),
                   str(text), media, str(choice), str((m.get("context") or {}).get("id") or ""), other)


def _rest(held: dict[str, Any], *read: str) -> dict[str, Any]:
    return {k: v for k, v in held.items() if k not in read}


def _status(s: dict[str, Any]) -> Status:
    return Status(_id(s["id"]), _id(s["status"]), moment(int(s["timestamp"])), address(s["recipient_id"]),
                  [problem(e) for e in s.get("errors") or []], _rest(s, "id", "status", "timestamp", "recipient_id", "errors"))
