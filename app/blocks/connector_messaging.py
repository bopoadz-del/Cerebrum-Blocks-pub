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
    attachment's bytes; a downstream document block does that.

``send``     Egress-classed outbound. Before anything leaves, the destination
    is checked against an allowlist and a consent hook is consulted. A denied
    send writes an audit record and returns ``DENIED`` — it never sends. An
    allowed send is handed to the provider transport; the provider's own
    message id is returned. This block never invents a message id and never
    reports a placeholder success.

``health``   Report which provider is configured and whether a transport is
    wired, without sending anything.

PROVIDER-AGNOSTIC
-----------------
The public turn/send shapes carry no provider-specific field. A provider is a
small adapter (parse inbound, shape outbound) selected by one setting,
``provider`` (default ``whatsapp`` — the first adapter). Adding a provider is a
new adapter, not a change to this block's contract.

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


def _allowlist_match(destination: str, allowlist: List[str]) -> bool:
    """A destination is allowed only if it matches an allowlist entry.

    An entry is a glob-free prefix/exact rule or a ``re:`` regular expression.
    An empty allowlist allows nothing — egress fails closed, by design.
    """
    for entry in allowlist:
        if entry.startswith("re:"):
            try:
                if re.fullmatch(entry[3:], destination):
                    return True
            except re.error:
                continue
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
    timestamp: str
    body: str
    attachments: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "message_id": self.message_id,
            "sender": self.sender,
            "timestamp": self.timestamp,
            "body": self.body,
            "attachments": list(self.attachments),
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


def _media_count(value: Any) -> int:
    if value is None or value == "":
        return 0
    if isinstance(value, str) and re.fullmatch(r"[0-9]{1,6}", value.strip()):
        return int(value)
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise ValueError("NumMedia must be a whole number of attachments")


class WhatsAppAdapter(ProviderAdapter):
    """First adapter. Parses a WhatsApp-style (Twilio-shaped) inbound webhook
    and shapes an outbound request. Reads only documented form fields; it does
    not parse attachment bytes — each media item becomes a document-ingest
    reference for a downstream document block."""

    name = "whatsapp"

    def parse_inbound(self, payload: Dict[str, Any]) -> InboundTurn:
        message_id = _text(payload, "MessageSid", "SmsMessageSid").strip()
        if not message_id:
            raise ValueError("inbound payload carries no provider message id")
        sender = _text(payload, "From").strip()
        if not sender:
            raise ValueError("inbound payload carries no sender")
        body = _text(payload, "Body")
        timestamp = _text(payload, "timestamp").strip() or _utc_now_iso()

        attachments: List[Dict[str, Any]] = []
        # No payload holds more attachments than fields, whatever number it states.
        for i in range(min(_media_count(payload.get("NumMedia")), len(payload))):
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
        return InboundTurn(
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

    async def process(self, input_data: Any, params: Dict[str, Any] = None) -> Dict:
        params = params or {}
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(params.get("action") or payload.get("action") or "").strip()

        if action not in _ACTIONS_EGRESS:
            return BlockResult.failed(
                "unknown action %r (supported: %s)"
                % (action, ", ".join(sorted(_ACTIONS_EGRESS))),
                data=spans_payload([]),
            ).to_dict()

        if action == "receive":
            return self._receive(payload, params)
        if action == "send":
            return self._send(payload, params)
        return self._health(params)

    # -- receive ------------------------------------------------------------

    def _receive(self, payload: Dict[str, Any], params: Dict[str, Any]) -> Dict:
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
        data = {"turn": turn.to_dict(), **spans_payload(spans)}
        self._emit_trace(
            "receive",
            {"action": "receive", "provider": adapter.name},
            "ok",
            started_at,
            started,
        )
        return BlockResult.ok(
            data=data,
            provenance=[{"provider": adapter.name, "source": "inbound_webhook"}],
        ).to_dict()

    # -- send (egress) ------------------------------------------------------

    def _send(self, payload: Dict[str, Any], params: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()

        adapter, err = self._adapter()
        if err is not None:
            self._emit_trace(
                "send", {"action": "send"}, "failed", started_at, started,
                consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(err, data=spans_payload([])).to_dict()

        destination = payload.get("to") or params.get("to") or ""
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
        if not isinstance(body, str) or not body.strip():
            self._emit_trace(
                "send", {"action": "send", "to": destination}, "config_error",
                started_at, started, consent_decision="not_reached", egress=True,
            )
            return BlockResult.failed(
                "send needs a 'body' with text in it, not only spaces",
                data=spans_payload([]),
            ).to_dict()

        # Gate 1: destination allowlist. Empty allowlist denies everything.
        allowlist = self.config.get("destination_allowlist") or []
        if not _allowlist_match(destination, allowlist):
            return self._deny(
                "send", destination, "destination not in allowlist",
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

        request = adapter.shape_outbound(destination, body, params)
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

        provider_message_id = ""
        if isinstance(response, dict):
            provider_message_id = str(
                response.get("message_id") or response.get("sid") or ""
            ).strip()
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

    def _health(self, params: Dict[str, Any]) -> Dict:
        started = time.time()
        started_at = _utc_now_iso()
        adapter, err = self._adapter()
        provider = self.config.get("provider")
        data = {
            "provider": provider,
            "provider_supported": err is None,
            "transport_wired": self._transport is not None,
            "consent_hook_wired": self._consent_hook is not None,
            "allowlist_size": len(self.config.get("destination_allowlist") or []),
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
