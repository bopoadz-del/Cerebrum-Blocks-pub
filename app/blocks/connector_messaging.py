"""Connector: messaging — provider-agnostic inbound/outbound messaging.

An INDEPENDENT, self-contained Store block. It does not import any other
block; everything it needs — egress classification, a consent hook, a
destination allowlist, a per-call trace event, the ``spans[]`` / ``no_span``
result convention, and a deny-path audit record — is defined in this module.

WHAT IT DOES
------------
``receive``  Turn a provider's inbound payload into a structured turn
    ``{message_id, sender, timestamp, body, attachments[]}``. An attachment is
    emitted as a *document-ingest reference only* — this block never parses an
    attachment's bytes; a downstream document block does that. When the number
    of attachments the provider states and the addresses it gives differ, the
    answer is ``partial`` and says so. ``timestamp`` is the provider's, or None;
    ``received_at`` beside the turn is when it came here.

``send``     Egress-classed outbound. Before anything leaves, the destination
    is checked against an allowlist and a consent hook is consulted. A denied
    send writes an audit record and returns ``DENIED`` — it never sends. An
    allowed send is handed to the provider transport; the provider's own
    message id is returned, and only when nothing in the provider's answer (an
    error, a status that is not known to mean "taken") speaks against it. This block never invents a message id and never
    reports a placeholder success.

``health``   Report which provider is configured and whether a transport is
    wired, without sending anything.

PROVIDER-AGNOSTIC
-----------------
The public turn/send shapes carry no provider-specific field. A provider is a
small adapter (parse inbound, shape outbound) selected by one setting,
``provider`` (default ``whatsapp`` — the first adapter). Adding a provider is a
new adapter, not a change to this block's contract.

WHO SAYS WHAT
-------------
The input may be what a request sent; what stands beside it is the product's.
A field said in both must be the same in both, or the call is refused. The
provider and the allowlist are the product's settings alone.

FAIL CLOSED
-----------
An unknown provider, a missing destination, a missing consent decision, or a
transport that is not wired is an explicit refusal naming what is missing —
never a quiet success. No secret (token, auth header, raw body) is ever placed
in code, in the trace event, or in the audit record.
"""

from __future__ import annotations

import logging
import re
import time
import unicodedata
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.block_result import BlockResult
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)

# --------------------------------------------------------------------------
# Egress classification (vendored — this block owns its own definition)
# --------------------------------------------------------------------------

#: Operations that cause data to leave the platform. The planner / audit read
#: this to know a call is egress before it runs. ``send`` is egress; ``receive``
#: and ``health`` are not.
EGRESS_CLASS = "messaging.outbound"

#: Actions this block answers, and whether each is egress-classed.
_ACTIONS_EGRESS: Dict[str, bool] = {
    "receive": False,
    "send": True,
    "health": False,
}


# --------------------------------------------------------------------------
# spans[] / no_span result convention (vendored)
# --------------------------------------------------------------------------


@dataclass
class Span:
    """A locator pointing at the part of the product state a result touched.

    ``kind`` names what the span locates (``message``, ``attachment``, ...);
    ``locator`` is a stable, reconstructable address, not an array index.
    """

    kind: str
    locator: str
    detail: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        out: Dict[str, Any] = {"kind": self.kind, "locator": self.locator}
        if self.detail is not None:
            out["detail"] = self.detail
        return out


def spans_payload(spans: List[Span]) -> Dict[str, Any]:
    """Every result carries ``spans[]`` OR an explicit ``no_span`` reason.

    A non-empty list yields ``{"spans": [...]}``; an empty list is not silently
    dropped — it yields ``{"spans": [], "no_span": <reason>}`` so a reader never
    has to guess whether a span was omitted or simply did not exist.
    """
    if spans:
        return {"spans": [s.to_dict() for s in spans]}
    return {"spans": [], "no_span": "no addressable product state was touched"}


# --------------------------------------------------------------------------
# Trace event (vendored) — one per call, secrets redacted
# --------------------------------------------------------------------------

_SECRET_HINT = re.compile(
    r"(token|secret|password|authorization|auth|api[-_]?key|bearer|cookie|credential)",
    re.IGNORECASE,
)


def _redact(value: Any) -> Any:
    """Replace anything that looks like a secret, and never echo a raw body."""
    if isinstance(value, dict):
        out: Dict[str, Any] = {}
        for key, val in value.items():
            if _SECRET_HINT.search(str(key)):
                out[key] = "[redacted]"
            elif key in ("body", "text", "message"):
                out[key] = _summarize_text(val)
            else:
                out[key] = _redact(val)
        return out
    if isinstance(value, list):
        return [_redact(v) for v in value]
    return value


def _summarize_text(value: Any) -> str:
    """A body never enters the trace verbatim; its length is enough to debug."""
    text = value if isinstance(value, str) else str(value)
    return "<%d chars>" % len(text)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TraceEvent:
    """One structured event per call: what was asked, what happened, how long,
    and (for egress) the consent decision. Carries no secret and no raw body."""

    call: str
    arguments: Dict[str, Any]
    result: str
    started_at: str
    duration_ms: int
    consent_decision: Optional[str] = None
    egress_class: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        event: Dict[str, Any] = {
            "call": self.call,
            "arguments": _redact(self.arguments),
            "result": self.result,
            "started_at": self.started_at,
            "duration_ms": self.duration_ms,
        }
        if self.egress_class is not None:
            event["egress_class"] = self.egress_class
        if self.consent_decision is not None:
            event["consent_decision"] = self.consent_decision
        return event


# --------------------------------------------------------------------------
# Deny-path audit record (vendored) — append-only, in-process
# --------------------------------------------------------------------------


@dataclass
class AuditRecord:
    """A row written when an egress op is denied. Append-only; no secrets."""

    action: str
    destination_fingerprint: str
    decision: str
    reason: str
    at: str

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action": self.action,
            "destination_fingerprint": self.destination_fingerprint,
            "decision": self.decision,
            "reason": self.reason,
            "at": self.at,
        }


def _fingerprint(destination: str) -> str:
    """A stable, non-reversible handle for a destination.

    The audit row must identify the destination for review without storing the
    raw address (a phone number / address is personal data). A short salted-free
    digest is enough to correlate repeated denials to the same destination.
    """
    import hashlib

    digest = hashlib.sha256(destination.encode("utf-8")).hexdigest()
    return "dest:" + digest[:16]


# --------------------------------------------------------------------------
# Consent + allowlist gates (vendored)
# --------------------------------------------------------------------------

#: A consent hook answers ``True`` (allowed), ``False`` (denied), or ``None``
#: (no decision on record). ``None`` and ``False`` both block the send; only a
#: positive decision lets it through — consent fails closed.
ConsentHook = Callable[[str, Dict[str, Any]], Optional[bool]]


#: What each action takes beside the product's settings. Anything else is refused by its name. A provider's own delivery may
#: be the whole input of ``receive``, and then its fields are the provider's.
_TAKES = {"send": ("to", "body", "context_message_id"), "receive": ("payload",), "health": ()}


def _strange(action: str, fields: Dict[str, Any], settings: Any) -> Optional[str]:
    """Why a field this action does not have is refused, or None."""
    if action == "receive" and "payload" not in fields:
        return None
    strange = sorted(str(k)[:60] for k in fields if k not in (*_TAKES[action], *settings, "action"))
    return "%s does not take %s; it takes %s" % (action, ", ".join(strange), ", ".join(_TAKES[action]) or "nothing") if strange else None


def _one_call(inside: Any, beside: Dict[str, Any], settings: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
    """The call's fields from both places, and why it is refused.

    ``beside`` is what the product says, ``inside`` (the input) may be what a request sent. A field in both must say
    the same in both. ``settings`` are the product's alone: a call may repeat one, never change it.
    """
    if inside is None:
        inside = {}
    if not isinstance(inside, dict):
        return dict(beside), "the input must be an object, not %s" % type(inside).__name__
    said = {k: v for k, v in beside.items() if not (k == "action" and v is None)}
    for name in sorted(set(inside) & set(said), key=str):
        if type(inside[name]) is not type(said[name]) or inside[name] != said[name]:
            return {**inside, **said}, "%r is said in the input and differently beside it; what the product says is not the input's to change" % name
    fields = {**inside, **said}
    for name, set_to in settings.items():
        if name in fields and fields[name] != set_to:
            return fields, "%r is a setting of the product; a call cannot change it" % name
    return fields, None


def _allowlist(value: Any, name: str) -> Tuple[List[str], Optional[str]]:
    """The entries, or what is wrong with them. A text is not taken apart into its letters, and ``*`` by itself, which
    a list split in the wrong place holds, is refused: ``re:.*`` is how a product says "everything"."""
    if value is None:
        return [], None
    if not isinstance(value, (list, tuple)):
        return [], "%s must be a list of texts, not %s" % (name, type(value).__name__)
    for entry in value:
        if not isinstance(entry, str) or not entry.strip():
            return [], "%s holds %r; every entry is a text" % (name, entry)
        if entry.strip() == "*":
            return [], "%s holds '*' alone, which would allow everything; write 're:.*' if that is meant" % name
        if entry.startswith("re:"):
            try:
                re.compile(entry[3:])
            except re.error as exc:
                return [], "%s holds %r, which is not a pattern: %s" % (name, entry, exc)
    return list(value), None


def _allowlist_match(destination: str, allowlist: List[str]) -> bool:
    """A destination is allowed only if it matches an allowlist entry.

    An entry is a glob-free prefix/exact rule or a ``re:`` regular expression.
    An empty allowlist allows nothing — egress fails closed, by design.
    """
    for entry in allowlist:
        if entry.startswith("re:"):
            if re.fullmatch(entry[3:], destination):
                return True
        elif entry.endswith("*"):
            if destination.startswith(entry[:-1]):
                return True
        elif entry == destination:
            return True
    return False


# --------------------------------------------------------------------------
# Provider adapters (vendored) — provider-agnostic turn/send shapes
# --------------------------------------------------------------------------


@dataclass
class InboundTurn:
    """The provider-neutral inbound shape."""

    message_id: str
    sender: str
    #: The provider's own time of the message; None when it gave none.
    timestamp: Optional[str]
    body: str
    attachments: List[Dict[str, Any]] = field(default_factory=list)
    #: The place that was sent: latitude and longitude as the provider wrote them, with its name and address when given.
    place: Dict[str, str] = field(default_factory=dict)
    #: The button or the row of a list that was chosen: its label, and the product's own id of it.
    choice: Dict[str, str] = field(default_factory=dict)
    #: The provider's other fields, by name: what they hold is not in this turn.
    not_read: List[str] = field(default_factory=list)
    #: What is said of the attachments and does not agree with those that are here.
    incomplete: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "sender": self.sender,
            "timestamp": self.timestamp,
            "body": self.body,
            "attachments": list(self.attachments),
            **({"place": dict(self.place)} if self.place else {}),
            **({"choice": dict(self.choice)} if self.choice else {}),
            **({"not_read": list(self.not_read)} if self.not_read else {}),
        }


class ProviderAdapter(ABC):
    """Base adapter. A provider implements inbound parsing and outbound shaping.

    No provider-specific field leaks past these two methods into the block's
    public contract.
    """

    name = "base"

    @abstractmethod
    def parse_inbound(self, payload: Dict[str, Any]) -> InboundTurn:
        """Turn a provider payload into the neutral :class:`InboundTurn`."""

    @abstractmethod
    def shape_outbound(
        self, destination: str, body: str, params: Dict[str, Any]
    ) -> Dict[str, Any]:
        """Shape a neutral send into the provider's outbound request."""


def _text(payload: Dict[str, Any], *names: str) -> str:
    """The first of these fields that holds something. ValueError when it is no text: a list or a record turned into
    text would pass for a sender or a message."""
    for name in names:
        value = payload.get(name)
        if value is None or value == "":
            continue
        if not isinstance(value, str):
            raise ValueError("%s must be text, not %s" % (name, type(value).__name__))
        return value
    return ""


#: Letters and symbols that show nothing: the Hangul fillers and the empty braille cell.
_EMPTY_SIGNS = frozenset("\u115f\u1160\u3164\uffa0\u2800")


def _shows_something(text: str) -> bool:
    """False for spaces, zero-width characters, marks without a letter and the like: the other side sees nothing."""
    return any(unicodedata.category(c)[0] in "LNPS" and c not in _EMPTY_SIGNS or unicodedata.category(c) == "Co" for c in text)


#: What a provider says of a message it has taken. Any other word is not known to mean that it was sent.
_TAKEN = frozenset({"accepted", "queued", "scheduled", "sending", "sent", "delivered", "read", "ok", "success", "succeeded", "created"})


def _why_not_taken(response: Dict[str, Any]) -> Optional[str]:
    """What in the provider's answer speaks against the sending, or None. An id alone is given to a failed message too."""
    against = ["%s %r" % (k, response[k]) for k in ("error", "errors", "error_code", "error_message", "errorCode", "errorMessage") if response.get(k)]
    against += ["%s %r" % (k, response[k]) for k in ("ok", "success", "sent", "delivered", "accepted") if k in response and response[k] is not True]
    for name in ("status", "message_status", "status_code"):
        said = response.get(name)
        if said is None:
            continue
        if isinstance(said, str) and said.strip().isdigit():
            said = int(said)
        fine = (200 <= said < 300) if isinstance(said, int) and not isinstance(said, bool) else (
            said is True or isinstance(said, str) and said.strip().lower() in _TAKEN)
        if not fine:
            against.append("%s %r" % (name, response[name]))
    return ", ".join(against)[:300] or None


def _provider_id(response: Any) -> str:
    """The id the provider gave: a text or a number, never something else written as a text."""
    for name in ("message_id", "sid"):
        value = response.get(name) if isinstance(response, dict) else None
        if isinstance(value, (str, int)) and not isinstance(value, bool) and str(value).strip():
            return str(value).strip()
    return ""


def _media_count(value: Any) -> Optional[int]:
    if value is None or value == "":
        return None
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise ValueError("NumMedia must be a whole number of attachments")


def _of(payload: Dict[str, Any], names: Dict[str, Tuple[str, ...]]) -> Dict[str, str]:
    """The fields that hold something, by this block's own names. A number is written as text: a place may come as one."""
    out = {}
    for ours, theirs in names.items():
        value = next((payload[n] for n in theirs if payload.get(n) not in (None, "")), None)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            value = str(value)
        if value is not None and not isinstance(value, str):
            raise ValueError("%s must be text, not %s" % (theirs[0], type(value).__name__))
        if value:
            out[ours] = value
    return out


class WhatsAppAdapter(ProviderAdapter):
    """First adapter. Parses a WhatsApp-style (Twilio-shaped) inbound webhook
    and shapes an outbound request. Reads only documented form fields; it does
    not parse attachment bytes — each media item becomes a document-ingest
    reference for a downstream document block."""

    name = "whatsapp"
    _PLACE = {"latitude": ("Latitude",), "longitude": ("Longitude",), "name": ("Label",), "address": ("Address",)}
    _CHOICE = {"text": ("ButtonText", "ListTitle"), "id": ("ButtonPayload", "ListId")}
    _READ = {"MessageSid", "SmsMessageSid", "From", "Body", "timestamp", "NumMedia", *(n for names in (_PLACE, _CHOICE) for each in names.values() for n in each)}
    #: Of the account and the delivery, and nothing the person sent.
    _OF_THE_DELIVERY = {"AccountSid", "ApiVersion", "SmsSid", "SmsStatus", "MessageStatus", "NumSegments", "To", "WaId", "MessagingServiceSid", "ProfileName", "ChannelMetadata", "MessageType"}

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundTurn:
        message_id = _text(payload, "MessageSid", "SmsMessageSid").strip()
        if not message_id:
            raise ValueError("inbound payload carries no provider message id")
        sender = _text(payload, "From").strip()
        if not sender:
            raise ValueError("inbound payload carries no sender")
        body = _text(payload, "Body")
        timestamp = _text(payload, "timestamp").strip() or None
        incomplete = None

        attachments: List[Dict[str, Any]] = []
        stated = _media_count(payload.get("NumMedia"))
        # The fields that are there, whatever number is stated.
        given = sorted({int(m[1]) for m in (re.fullmatch(r"MediaUrl([0-9]{1,6})", str(k)) for k in payload) if m})
        for i in given:
            url = _text(payload, "MediaUrl%d" % i).strip()
            if not url:
                continue
            attachments.append(
                {
                    "kind": "document_ingest_ref",
                    "ref": url,
                    "content_type": _text(payload, "MediaContentType%d" % i),
                    # Reference only: this block does not fetch or parse it.
                    "parse": "deferred_to_document_block",
                }
            )
        if stated is not None and stated != len(attachments):
            incomplete = "the provider states %d attachments and gives the address of %d" % (stated, len(attachments))
        elif stated is None and attachments:
            incomplete = "the provider does not say how many attachments there are; it gives the address of %d" % len(attachments)
        place, choice = _of(payload, self._PLACE), _of(payload, self._CHOICE)
        not_read = sorted(str(k)[:60] for k, v in payload.items() if v not in (None, "", [], {}) and k not in self._READ | self._OF_THE_DELIVERY
                          and not re.fullmatch(r"Media(Url|ContentType)[0-9]{1,6}", str(k)))
        if incomplete is None and not (body.strip() or attachments or place or choice):
            incomplete = "the message holds nothing that this block reads" + (": see not_read" if not_read else "")
        return InboundTurn(
            incomplete=incomplete,
            place=place,
            choice=choice,
            not_read=not_read,
            message_id=message_id,
            sender=sender,
            timestamp=timestamp,
            body=body,
            attachments=attachments,
        )

    def shape_outbound(
        self, destination: str, body: str, params: Dict[str, Any]
    ) -> Dict[str, Any]:
        request: Dict[str, Any] = {"to": destination, "body": body}
        context_id = params.get("context_message_id")
        if context_id:
            request["context_message_id"] = str(context_id)
        return request


_PROVIDERS: Dict[str, Callable[[], ProviderAdapter]] = {
    "whatsapp": WhatsAppAdapter,
}


# --------------------------------------------------------------------------
# Outbound transport
# --------------------------------------------------------------------------

#: A transport actually delivers a shaped request and returns the provider's
#: response, which MUST carry the provider-assigned message id. It is injected
#: (wired) for a live deployment and for tests; absent, send fails closed.
Transport = Callable[[str, Dict[str, Any]], Dict[str, Any]]


# --------------------------------------------------------------------------
# The block
# --------------------------------------------------------------------------


class ConnectorMessagingBlock(UniversalBlock):
    """Provider-agnostic messaging connector (inbound turns + egress send)."""

    name = "connector_messaging"
    version = "1.0.0"
    description = (
        "Provider-agnostic messaging connector: inbound provider payloads to "
        "structured turns, and egress-classed outbound send gated by a "
        "destination allowlist and a consent hook."
    )
    layer = 3
    tags = ["connector", "messaging", "egress"]
    requires: List[str] = []
    server_words = ()  # a word it does not know is refused, the server's too

    default_config: Dict[str, Any] = {
        # One provider setting selects the adapter.
        "provider": "whatsapp",
        # Destinations an outbound message may be sent to. Empty => deny all.
        "destination_allowlist": [],
    }

    ui_schema: Dict[str, Any] = {
        "input": {"type": "json", "placeholder": "{'action': 'receive', ...}"},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        # Wired collaborators (injected by the assembler or a test). None is a
        # valid, fail-closed state: send refuses rather than inventing a result.
        self._transport: Optional[Transport] = None
        self._consent_hook: Optional[ConsentHook] = None
        self._audit_log: List[AuditRecord] = []
        self._trace_log: List[TraceEvent] = []

    # -- wiring -------------------------------------------------------------

    def wire_transport(self, transport: Transport) -> None:
        self._transport = transport

    def wire_consent_hook(self, hook: ConsentHook) -> None:
        self._consent_hook = hook

    def audit_records(self) -> List[Dict[str, Any]]:
        return [record.to_dict() for record in self._audit_log]

    def trace_events(self) -> List[Dict[str, Any]]:
        return [event.to_dict() for event in self._trace_log]

    # -- dispatch -----------------------------------------------------------

    def not_one_call(self, refusal, params):
        """This block's word for what it will not do, and its reason."""
        return {**refusal, "status": "refused", "reason": refusal["error"]}

    async def process(self, input_data: Any, params: Dict[str, Any] = None) -> Dict:
        payload, refusal = _one_call(input_data, params or {}, {k: self.config.get(k) for k in self.default_config})
        said = (params or {}).get("action") or payload.get("action")
        action = said.strip() if isinstance(said, str) else ""

        if action not in _ACTIONS_EGRESS:
            return BlockResult.failed(
                "unknown action %r (supported: %s)"
                % (action, ", ".join(sorted(_ACTIONS_EGRESS))),
                data=spans_payload([]),
            ).to_dict()

        refusal = refusal or _strange(action, payload, self.default_config)
        if refusal is not None:
            if _ACTIONS_EGRESS[action]:
                to = (params or {}).get("to", payload.get("to"))
                return self._deny(action, to if isinstance(to, str) else "", refusal, _utc_now_iso(), time.time(), consent_decision="not_reached")
            return BlockResult.refused(refusal, data=spans_payload([])).to_dict()
        if action == "receive":
            return self._receive(payload)
        if action == "send":
            return self._send(payload)
        return self._health()

    # -- receive ------------------------------------------------------------

    def _receive(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        adapter, err = self._adapter()
        if err is not None:
            self._emit_trace("receive", {"action": "receive"}, "failed", started_at, started)
            return BlockResult.failed(err, data=spans_payload([])).to_dict()

        provider_payload = payload.get("payload") if "payload" in payload else payload
        if not isinstance(provider_payload, dict) or not provider_payload:
            self._emit_trace("receive", {"action": "receive"}, "failed", started_at, started)
            return BlockResult.failed(
                "receive needs a non-empty provider payload under 'payload'",
                data=spans_payload([]),
            ).to_dict()

        try:
            turn = adapter.parse_inbound(provider_payload)
        except ValueError as exc:
            self._emit_trace("receive", {"action": "receive"}, "failed", started_at, started)
            return BlockResult.failed(
                "could not parse inbound payload: %s" % exc,
                data=spans_payload([]),
            ).to_dict()

        spans = [Span("message", "message_id:" + turn.message_id)]
        for att in turn.attachments:
            spans.append(Span("attachment", "ref:" + str(att.get("ref", "")), "document_ingest_ref"))
        # The time it came here is this block's own word and is kept apart from the provider's.
        data = {"turn": turn.to_dict(), "received_at": started_at, **spans_payload(spans)}
        self._emit_trace(
            "receive",
            {"action": "receive", "provider": adapter.name},
            "partial" if turn.incomplete else "ok",
            started_at,
            started,
        )
        provenance = [{"provider": adapter.name, "source": "inbound_webhook"}]
        if turn.incomplete:
            return BlockResult.partial(turn.incomplete, data=data, provenance=provenance).to_dict()
        return BlockResult.ok(data=data, provenance=provenance).to_dict()

    # -- send (egress) ------------------------------------------------------

    def _send(self, payload: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()

        adapter, err = self._adapter()
        if err is not None:
            self._emit_trace(
                "send", {"action": "send"}, "failed", started_at, started,
                consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(err, data=spans_payload([])).to_dict()

        destination = payload.get("to")
        destination = destination.strip() if isinstance(destination, str) else ""
        body = payload.get("body")
        if not destination:
            self._emit_trace(
                "send", {"action": "send"}, "config_error", started_at, started,
                consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(
                "send needs a destination ('to'), written as text",
                data=spans_payload([]),
            ).to_dict()
        if not isinstance(body, str) or not _shows_something(body):
            self._emit_trace(
                "send", {"action": "send", "to": destination}, "config_error",
                started_at, started, consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(
                "send needs a 'body' with text in it, not only spaces or characters that do not show",
                data=spans_payload([]),
            ).to_dict()

        # Gate 1: destination allowlist. Empty allowlist denies everything.
        allowlist, wrong = _allowlist(self.config.get("destination_allowlist"), "destination_allowlist")
        if wrong is not None or not _allowlist_match(destination, allowlist):
            return self._deny(
                "send", destination, wrong or "destination not in allowlist",
                started_at, started, consent_decision="not_reached",
            )

        # Gate 2: consent. No hook, or a non-positive decision, blocks the send.
        decision = self._consent_decision(destination, payload)
        if decision is not True:
            reason = (
                "no consent hook is wired; egress is refused"
                if self._consent_hook is None
                else "consent was not granted for this destination"
            )
            return self._deny(
                "send", destination, reason, started_at, started,
                consent_decision="denied" if self._consent_hook is not None else "no_hook",
            )

        # Gate 3: transport must be wired. No transport => fail closed; never
        # invent a message id, never report placeholder success.
        if self._transport is None:
            self._emit_trace(
                "send", {"action": "send", "to": destination}, "unsupported",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "no outbound transport is wired for provider %r; refusing to "
                "report a send that did not happen" % adapter.name,
                data=spans_payload([]),
            ).to_dict()

        request = adapter.shape_outbound(destination, body, payload)
        try:
            response = self._transport(adapter.name, request)
        except Exception as exc:  # transport failure is a real failure, not a send
            self._emit_trace(
                "send", {"action": "send", "to": destination}, "failed",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "transport failed to deliver: %s" % exc,
                data=spans_payload([]),
            ).to_dict()

        provider_message_id = _provider_id(response)
        against = _why_not_taken(response) if isinstance(response, dict) else None
        if against:
            self._emit_trace(
                "send", {"action": "send", "to": destination}, "failed",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "the provider did not confirm the sending (%s); look there before sending it again" % against,
                data={**({"message_id": provider_message_id} if provider_message_id else {}), **spans_payload([])},
            ).to_dict()
        if not provider_message_id:
            # The transport returned nothing identifying — we do NOT invent one.
            self._emit_trace(
                "send", {"action": "send", "to": destination}, "failed",
                started_at, started, consent_decision="granted", egress=True,
            )
            return BlockResult.failed(
                "transport returned no provider message id; refusing to invent one",
                data=spans_payload([]),
            ).to_dict()

        spans = [Span("message", "message_id:" + provider_message_id, "outbound")]
        self._emit_trace(
            "send", {"action": "send", "to": destination}, "ok",
            started_at, started, consent_decision="granted", egress=True,
        )
        return BlockResult.ok(
            data={"message_id": provider_message_id, **spans_payload(spans)},
            provenance=[{"provider": adapter.name, "transport": "wired"}],
        ).to_dict()

    # -- health -------------------------------------------------------------

    def _health(self) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        adapter, err = self._adapter()
        provider = self.config.get("provider")
        allowlist, wrong = _allowlist(self.config.get("destination_allowlist"), "destination_allowlist")
        err = err or wrong
        data = {
            "provider": provider,
            "provider_supported": adapter is not None,
            "transport_wired": self._transport is not None,
            "consent_hook_wired": self._consent_hook is not None,
            "allowlist_size": len(allowlist),
            **spans_payload([]),
        }
        self._emit_trace("health", {"action": "health"}, "ok", started_at, started)
        if err is not None:
            return BlockResult.partial(err, data=data).to_dict()
        return BlockResult.ok(data=data).to_dict()

    # -- helpers ------------------------------------------------------------

    def _adapter(self) -> Tuple[Optional[ProviderAdapter], Optional[str]]:
        provider = str(self.config.get("provider") or "").strip()
        if not provider:
            return None, "no provider is configured (setting 'provider')"
        factory = _PROVIDERS.get(provider)
        if factory is None:
            return None, "unsupported provider %r (supported: %s)" % (
                provider,
                ", ".join(sorted(_PROVIDERS)),
            )
        return factory(), None

    def _consent_decision(self, destination: str, payload: Dict[str, Any]) -> Optional[bool]:
        if self._consent_hook is None:
            return None
        try:
            return self._consent_hook(destination, payload)
        except Exception as exc:
            # A consent hook that errors is treated as "no decision" => deny.
            # The failure is logged, not swallowed silently.
            logger.warning("consent hook raised; treating as no decision: %s", exc)
            return None

    def _deny(
        self,
        action: str,
        destination: str,
        reason: str,
        started_at: str,
        started: float,
        *,
        consent_decision: str,
    ) -> Dict:
        record = AuditRecord(
            action=action,
            destination_fingerprint=_fingerprint(destination),
            decision="DENIED",
            reason=reason,
            at=_utc_now_iso(),
        )
        self._audit_log.append(record)
        self._emit_trace(
            action, {"action": action, "to": destination}, "DENIED",
            started_at, started, consent_decision=consent_decision, egress=True,
        )
        return BlockResult.refused(
            reason,
            data={"decision": "DENIED", "audit": record.to_dict(), **spans_payload([])},
        ).to_dict()

    def _emit_trace(
        self,
        call: str,
        arguments: Dict[str, Any],
        result: str,
        started_at: str,
        started: float,
        *,
        consent_decision: Optional[str] = None,
        egress: bool = False,
    ) -> None:
        event = TraceEvent(
            call=call,
            arguments=arguments,
            result=result,
            started_at=started_at,
            duration_ms=int((time.time() - started) * 1000),
            consent_decision=consent_decision,
            egress_class=EGRESS_CLASS if egress else None,
        )
        self._trace_log.append(event)
