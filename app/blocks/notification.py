"""Notification: messages by email, webhook, SMTP, Slack or WhatsApp, and each person's notices with what became of them.

``send`` hands one message to one channel, ``broadcast`` to several. ``notify`` raises a notice for a person: it is written
into the person's list first, then sent by the channels the person switched on for its kind (``set_preferences``), or by those
the program names for it. For each channel the record says sent, failed or sending, and why. A notice that a channel did not
take stays open and is never marked as sent; ``send_open`` tries it again. One whose program stopped while it was on its way
may be out: it is shown as unsure and not sent a second time until ``settle`` says which it was. ``mark_read`` notes when the
person read it. Nothing is switched on by itself: a kind nobody chose a channel for stands in the list and goes nowhere.

Delivery channels with a real outbound path and a delivery record:

``webhook``  POST JSON to ``NOTIFY_WEBHOOK_URL`` (operator env) or to a
             caller-supplied ``url``. The body is serialized ONCE to bytes,
             the HMAC-SHA256 (``NOTIFY_WEBHOOK_SECRET``) is computed over
             THOSE bytes, and THOSE bytes are what is sent -- a receiver can
             verify ``X-Cerebrum-Signature`` by recomputing over the body it
             received. ``X-Cerebrum-Timestamp`` is wall-clock UTC seconds.
             Delivered is a 2xx answer and nothing else: a redirect is not
             followed, so nobody took the message and it says so.
             Two retries on 5xx / transport errors, none on 3xx or 4xx.
``smtp``     stdlib ``smtplib`` behind ``SMTP_URL``
             (``smtp://[user:pass@]host[:port]``, ``smtps://`` for implicit
             TLS, ``smtp+starttls://`` to require STARTTLS). Same envelope
             as the webhook, same delivery record. Credentials are never
             sent on a connection that did not negotiate TLS.
``whatsapp`` through the block ``connector_messaging``, which holds the
             product's provider, consent and allowlist; sent only when that
             block has the provider's own message id.

When the env var for a channel is unset the notification goes to the OUTBOX
and the result says so (``status: "outbox"``, ``sent: false``,
``delivery.mode: "outbox"``). Nothing is claimed delivered that did not leave
the process, and nothing sends the outbox later: it is a list to read. It is
kept in a file under DATA_DIR (or ``store_path``), else in memory only, and
so are the notices and what people chose, apart per ``tenant_id``.

What the product says beside the input holds: the channel, the recipient, the
URL. ``mcp`` calls another block; which block, and with which params, is the
product's to say (beside the input, or in ``mcp_blocks`` / NOTIFY_MCP_BLOCKS),
never the request's alone.
"""

import hashlib
import hmac
import json
import logging
import os
import smtplib
import ssl
import time
import uuid
from datetime import date, datetime, timezone
from email.header import Header
from email.message import EmailMessage
from email.policy import EmailPolicy
from email.utils import format_datetime
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, quote, unquote, urlparse

from app.core.url_guard import UnsafeURLError, validate_outbound_url

logger = logging.getLogger(__name__)
from pydantic import BaseModel, Field

from app.core.kept import kept
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock, result_is_refusal
from app.core.typed_block import TypedBlock, Schema, ContentType


class NotificationEvent(BaseModel):
    """Event emitted by the notification hub."""
    event_type: str = Field(..., description="Event type: cost_threshold, swarm_complete, capture_done, etc.")
    source_block: str = Field(default="unknown")
    payload: Dict = Field(default_factory=dict)
    timestamp: float = Field(default_factory=time.time)


class NotificationHub:
    """Event bus for pub/sub notifications across all blocks."""

    def __init__(self):
        self._subscribers: Dict[str, List[Callable]] = {}

    def subscribe(self, event_type: str, callback: Callable):
        """Subscribe to an event type. Callback receives NotificationEvent."""
        if event_type not in self._subscribers:
            self._subscribers[event_type] = []
        self._subscribers[event_type].append(callback)

    def unsubscribe(self, event_type: str, callback: Callable):
        """Unsubscribe from an event type."""
        if event_type in self._subscribers:
            self._subscribers[event_type] = [cb for cb in self._subscribers[event_type] if cb != callback]

    async def emit(self, event: NotificationEvent):
        """Publish event to all subscribers."""
        subscribers = self._subscribers.get(event.event_type, [])
        for callback in subscribers:
            try:
                if asyncio.iscoroutinefunction(callback):
                    await callback(event)
                else:
                    callback(event)
            except Exception as exc:
                # Non-blocking: one subscriber must not break the others, but
                # the failure is named, not swallowed.
                logger.warning("notification subscriber for %s failed: %s", event.event_type, exc)

    async def send_and_emit(self, channel: str, message: str, result: Dict, source: str = "notification"):
        """Emit a delivery event after sending."""
        await self.emit(NotificationEvent(
            event_type=f"notification.{channel}",
            source_block=source,
            payload={"message": message, "result": result},
            timestamp=time.time()
        ))

    def get_subscriber_counts(self) -> Dict[str, int]:
        """Get count of subscribers per event type."""
        return {et: len(subs) for et, subs in self._subscribers.items()}


import asyncio
from app.core.http_errors import UNAVAILABLE

# Global instance for cross-block pub/sub
notification_hub = NotificationHub()


class _Outbox:
    """What was not sent. Its file is held only while it is read or written, never while a message is on its way."""

    name = "notification"
    keeps = ("entries",)

    def __init__(self, config: Any):
        self.config = config
        self.entries: List[Dict[str, Any]] = []


class _Notices:
    """The notices of each person, the channels they chose, and how many went out. Its file is held as the outbox's is."""

    name = "notification"
    keeps = ("notices", "people", "sent_counts")

    def __init__(self, config: Any):
        self.config = config
        self.notices: Dict[str, Dict[str, Any]] = {}
        self.people: Dict[str, Dict[str, Any]] = {}  # customer -> person -> {"channels": .., "addresses": ..}
        self.sent_counts: Dict[str, Dict[str, Any]] = {}  # customer -> day -> channel -> how many


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _text(value: Any, name: str) -> str:
    if value is None:
        raise ValueError(f"{name} is required, as text")
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not str(value).strip():
        raise ValueError(f"{name} must be a text")
    return str(value).strip()


def _header_text(value: Any) -> str:
    """A header's value in letters a header can carry: anything else percent-encoded, on one line."""
    text = " ".join(str(value).split())
    return text if text.isascii() and text.isprintable() else quote(text, safe=" !#$&'()*+,-./:;=?@[]_~")


class _MailPolicy(EmailPolicy):
    """The library's own policy, but a subject in another alphabet keeps every space where its line is folded."""

    def fold(self, name: str, value: Any) -> str:
        if name.lower() != "subject" or str(value).isascii():
            return super().fold(name, value)
        return f"{name}: {Header(str(value), 'utf-8', header_name=name).encode(linesep=self.linesep)}{self.linesep}"

    def fold_binary(self, name: str, value: Any) -> bytes:
        if name.lower() != "subject" or str(value).isascii():
            return super().fold_binary(name, value)
        return self.fold(name, value).encode("ascii")


#: The fields that hold what is sent.
_SAYS = ("message", "body", "text", "html", "subject", "event", "payload", "input", "blocks")
#: Names of one field. Said twice and differently, the call is refused.
_SAME = (("to", "email"), ("url", "webhook_url"), ("block", "tool"), ("message", "body"))


class NotificationBlock(TypedBlock):
    """Unified notification dispatcher."""

    name = "notification"
    version = "2.1.0"
    description = (
        "Sends a message by email, signed webhook, SMTP, Slack or WhatsApp (through connector_messaging), or to another "
        "block (mcp). notify raises a notice for a person: it stands in the person's list, goes out by the channels the "
        "person switched on for its kind, and its record says when it was raised, sent, failed and why, and read. One "
        "that a channel did not take stays open until send_open gets it out; one that may be out is shown as unsure and "
        "not sent twice. No channel is on until it is chosen. The block has no clock: the program calls send_open. A "
        "plain send by smtp or webhook with no server or address set goes to an outbox to read; nothing sends that "
        "later. Kept in a file under DATA_DIR, notices apart per tenant_id. The channel and the recipient said beside "
        "the input hold; which block mcp calls is the product's to say, beside the input or in NOTIFY_MCP_BLOCKS."
    )
    layer = 2
    tags = ["notification", "messaging", "integration", "core"]
    requires = []

    input_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=[],  # what each action needs it asks for itself, by name
        optional_fields=["channel", "message", "to", "subject", "html", "url", "headers", "payload", "blocks", "event", "source",
                         "tenant_id", "person_id", "person_ids", "everyone", "kind", "channels", "preferences", "addresses",
                         "notice_id", "notice_ids", "all", "only", "was_sent", "start", "end", "limit"],
        format_hints={}
    )

    # "status" is the one field every action answers with; "channel" is
    # carried by every send, but broadcast / health / outbox answer without
    # a single channel.
    output_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["status"],
        optional_fields=[
            "channel", "sent", "message_id", "http_status", "response_preview",
            "delivery", "note", "error", "block", "result", "results",
            "available_channels", "count", "shown", "entries", "outbox_kept",
            "notices", "unsure", "preferences", "addresses", "read", "not_found", "sent_by_channel", "days",
        ],
        format_hints={}
    )

    ACTIONS = ("send", "broadcast", "health", "outbox", "notify", "notices", "mark_read", "send_open", "settle",
               "preferences", "set_preferences", "usage")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('health', 'outbox')
    CHANNELS = ("mcp", "email", "webhook", "smtp", "slack", "whatsapp")
    #: The channels that reach a person. (``mcp`` calls another block.)
    TO_A_PERSON = ("email", "smtp", "webhook", "slack", "whatsapp")

    accepted_input_types = ["JSON", "NotificationRequest"]
    produced_output_types = ["JSON", "NotificationResult"]


    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # Offline outbox: envelopes that had no configured live channel.
        self._box = _Outbox(self.config)
        self._book = _Notices(self.config)

    @property
    def _outbox(self) -> List[Dict[str, Any]]:
        return self._box.entries

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if isinstance(input_data, str):
            input_data = {"message": input_data}
        return await super().execute(input_data, params)

    default_config = {
        "sendgrid_api_key": os.getenv("SENDGRID_API_KEY", ""),
        "smtp_host": os.getenv("SMTP_HOST", ""),
        "smtp_port": None,  # read at use: an empty SMTP_PORT never breaks the import
        "smtp_user": os.getenv("SMTP_USER", ""),
        "smtp_pass": os.getenv("SMTP_PASS", ""),
        "slack_webhook_url": os.getenv("SLACK_WEBHOOK_URL", ""),
        "default_from_email": os.getenv("DEFAULT_FROM_EMAIL", "cerebrum@localhost"),
    }

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"channel": "email", "to": "ops@example.com", "message": "Hello"}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "channel", "type": "text", "label": "Channel"},
                {"name": "sent", "type": "boolean", "label": "Sent"},
                {"name": "message_id", "type": "text", "label": "Message ID"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": list(ACTIONS),
                "default": "send",
            },
        ],
        "input_fields": [
            {"name": "channel", "type": "string", "label": "For send and settle; one of mcp, email, webhook, smtp, slack, whatsapp", "required_for": ["send", "settle"]},
            {"name": "message", "type": "string", "label": "What is said", "required_for": ["send", "notify"]},
            {"name": "to", "type": "string",
             "label": "An address: for email, smtp and whatsapp the person's, for webhook a URL. With notify only for one person_id and one channel"},
            {"name": "subject", "type": "string", "label": "The subject of an email", "actions": ["send", "broadcast", "notify"]},
            {"name": "html", "type": "string", "label": "The same as a page, for an email", "actions": ["send", "broadcast", "notify"]},
            {"name": "url", "type": "string", "label": "The address of a webhook, where it is not the product's own", "actions": ["send", "broadcast"]},
            {"name": "headers", "type": "json", "label": "More headers for a webhook", "actions": ["send", "broadcast"]},
            {"name": "payload", "type": "json", "label": "Figures and fields that go with the message"},
            {"name": "blocks", "type": "array", "label": "Slack's own blocks", "actions": ["send", "broadcast"]},
            {"name": "event", "type": "string", "label": "The name of what happened, in the envelope of a send", "actions": ["send", "broadcast"]},
            {"name": "source", "type": "string", "label": "Who sends, in the envelope of a send", "actions": ["send", "broadcast"]},
            {"name": "tenant_id", "type": "string", "label": "The customer; notices and choices of one are never shown to another"},
            {"name": "person_id", "type": "string",
             "label": "Whose notice, list or choice it is; the program says it from its sign-in", "required_for": ["mark_read", "preferences", "set_preferences"]},
            {"name": "person_ids", "type": "array", "label": "Several persons a notice is for", "actions": ["notify"]},
            {"name": "everyone", "type": "boolean",
             "label": "true: a notice for all who switched its kind on; with notices, the list of the whole customer", "actions": ["notify", "notices"]},
            {"name": "kind", "type": "string", "label": "The kind of a notice, in the product's own words; people switch channels on by it", "required_for": ["notify"]},
            {"name": "channels", "type": "array", "label": "For broadcast, and for a notice the program sends whatever the person chose", "required_for": ["broadcast"]},
            {"name": "preferences", "type": "json",
             "label": "By channel true, false or an object of kinds, each true or false; '*' is every kind not named; null takes a choice away", "actions": ["set_preferences"]},
            {"name": "addresses", "type": "json", "label": "By channel the person's address; null takes it away", "actions": ["set_preferences"]},
            {"name": "notice_id", "type": "string", "label": "Which notice", "required_for": ["settle"]},
            {"name": "notice_ids", "type": "array", "label": "Which notices were read", "actions": ["mark_read"]},
            {"name": "all", "type": "boolean", "label": "true: every notice of the person was read", "actions": ["mark_read"]},
            {"name": "only", "type": "string", "label": "Only notices that are unread, read or open", "actions": ["notices"], "options": ["unread", "read", "open"]},
            {"name": "was_sent", "type": "boolean", "label": "Of a notice that may be out: true closes it, false lets it be tried again", "required_for": ["settle"]},
            {"name": "start", "type": "string", "label": "First day that is counted", "actions": ["usage"]},
            {"name": "end", "type": "string", "label": "Last day that is counted", "actions": ["usage"]},
            {"name": "limit", "type": "number", "label": "How many are shown, the newest first; 50 where nothing is said", "actions": ["notices", "outbox"]},
        ],
        "quick_actions": [
            {"icon": "✉️", "label": "Send Email", "prompt": "Send an email notification"},
            {"icon": "🔗", "label": "Webhook", "prompt": "POST signed JSON to NOTIFY_WEBHOOK_URL"},
            {"icon": "📮", "label": "SMTP", "prompt": "Send via SMTP_URL"},
        ],
    }

    @only_what_is_said(keep=("payload", "input", "params", "blocks", "preferences", "addresses"), beside=True)
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, dict):
            return {"status": "error",
                    "error": f"notification input must be an object, got {type(input_data).__name__}"}
        # The product's word holds, and an empty field in the input does not blank it.
        beside = {k: v for k, v in params.items() if v is not None}
        data = {**(input_data or {}), **beside}
        action = data.get("action") or "send"
        for names in _SAME:
            said = {str(data[n]) for n in names if data.get(n)}
            if len(said) > 1:
                return {"status": "error", "sent": False, "error": f"{' and '.join(names)} are one field and are given differently"}

        if action == "send":
            return await self._send(data, beside)
        elif action == "broadcast":
            return await self._broadcast(data, beside)
        elif action == "health":
            async with kept(self._box):
                return self._health_check()
        elif action == "outbox":
            async with kept(self._box) as in_a_file:
                return {**self._list_outbox(data), "outbox_kept": "in a file" if in_a_file else "in memory only"}
        does = {"notify": self._notify, "notices": self._list_notices, "mark_read": self._mark_read, "send_open": self._send_open, "settle": self._settle,
                "preferences": self._preferences, "set_preferences": self._set_preferences, "usage": self._usage}.get(action)
        if does is None:
            return {"status": "error", "error": f"Unknown action: {action}",
                    "valid_actions": list(self.ACTIONS)}
        try:
            return await does({**data, "tenant_id": "" if data.get("tenant_id") is None else _text(data["tenant_id"], "tenant_id")})
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "action": action}

    # ── Core Send ──────────────────────────────────────────────────────────────

    async def _send(self, data: Dict, beside: Optional[Dict] = None) -> Dict:
        channel = data.get("channel")
        if not isinstance(channel, str) or not channel.strip():
            return {
                "status": "error",
                "error": "channel required: one of mcp | email | webhook | smtp | slack | whatsapp",
            }
        channel = channel.strip().lower()
        for field in ("message", "subject", "html"):
            value = data.get(field)
            if value is not None and not isinstance(value, str):
                return {"status": "error", "channel": channel, "sent": False,
                        "error": f"{field} must be a string, got {type(value).__name__}"}
        if not any(data.get(field) not in (None, "", {}, []) for field in _SAYS):
            return {"status": "error", "channel": channel, "sent": False, "error": "nothing to send: message is empty"}
        handlers = {
            "mcp": self._send_mcp,
            "email": self._send_email,
            "webhook": self._send_webhook,
            "smtp": self._send_smtp_url,
            "slack": self._send_slack,
            "whatsapp": self._send_whatsapp,
        }
        handler = handlers.get(channel)
        if not handler:
            return {"status": "error", "channel": channel, "sent": False,
                    "error": f"Unknown channel: {channel}", "valid_channels": list(self.CHANNELS)}
        result = await (handler(data, beside or {}) if channel == "mcp" else handler(data))

        # Emit event for subscribers (non-blocking)
        if result.get("status") == "success":
            try:
                await notification_hub.send_and_emit(
                    channel=channel,
                    message=data.get("message", ""),
                    result=result,
                    source=self.name,
                )
            except Exception as exc:
                logger.warning("notification hub emit failed after %s delivery: %s", channel, exc)

        return result

    async def _broadcast(self, data: Dict, beside: Dict) -> Dict:
        """Send to multiple channels at once."""
        channels = data.get("channels")
        if beside.get("channel") and channels != [beside["channel"]]:
            return {"status": "error", "error": "the channel is said beside the input; a broadcast does not go to others"}
        if (not isinstance(channels, list) or not channels
                or not all(isinstance(c, str) and c.strip() for c in channels)):
            return {
                "status": "error",
                "error": "channels required: a list of any of mcp | email | webhook | smtp | slack | whatsapp",
            }
        results = []
        for channel in channels:
            result = await self._send({**data, "channel": channel}, beside)
            results.append({"channel": channel, **result})
        failed = [r["channel"] for r in results if result_is_refusal(r)]
        if not failed:
            # Every channel either delivered or recorded to the declared outbox.
            sent_all = all(r.get("status") == "success" for r in results)
            return {"status": "success" if sent_all else "partial", "results": results}
        delivered = any(r.get("status") == "success" for r in results)
        return {
            "status": "partial" if delivered else "error",
            "success": False,
            "error": f"delivery failed on: {', '.join(failed)}",
            "results": results,
        }

    # ── MCP (Model Context Protocol) ───────────────────────────────────────────

    def _mcp_blocks(self) -> set:
        """The blocks the product lets a request call by name."""
        said = self.config.get("mcp_blocks") or self._env("NOTIFY_MCP_BLOCKS").split(",")
        return {str(b).strip() for b in said if str(b).strip()}

    async def _send_mcp(self, data: Dict, beside: Dict) -> Dict:
        """Deliver to a sibling block as an MCP tool call.

        A block does what its params and payload say, and some run code: the
        block and its params are the product's to choose. A request may name
        only a block the product listed.

        The block resolves through the platform when one is injected or the
        API server is loaded, and through the Store registry when the
        notification container runs alone. Delivery counts only when the
        called block accepted the call: its refusal is this send's refusal.
        """
        block_name = data.get("block") or data.get("tool")
        if not isinstance(block_name, str) or not block_name.strip():
            return {"status": "error", "channel": "mcp", "sent": False,
                    "error": "block or tool name required for MCP channel"}
        block_name = block_name.strip()
        if block_name == self.name:
            return {"status": "error", "channel": "mcp", "sent": False,
                    "error": "the MCP channel cannot deliver to the notification block itself"}
        params = data.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            return {"status": "error", "channel": "mcp", "sent": False,
                    "error": "params must be an object"}
        if block_name not in self._mcp_blocks():
            if not (beside.get("block") or beside.get("tool")):
                return {"status": "error", "channel": "mcp", "sent": False, "block": block_name,
                        "error": f"block '{block_name}' is named in the input only; the product names it beside the input or in NOTIFY_MCP_BLOCKS"}
            if params and beside.get("params") is None:
                return {"status": "error", "channel": "mcp", "sent": False, "block": block_name,
                        "error": "params for the called block are given in the input only; the product says them beside the input"}
        payload = data.get("payload")
        if payload is None:
            payload = data.get("input")
        if payload is None:
            payload = data.get("message")

        try:
            block = self.resolve_block(block_name)
        except Exception as e:  # restricted / tier-gated resolution
            return {"status": "error", "channel": "mcp", "sent": False, "block": block_name,
                    "error": f"Block '{block_name}' cannot be used: {e}"}
        if block is None:
            return {"status": "error", "channel": "mcp", "sent": False, "block": block_name,
                    "error": f"Block '{block_name}' not found"}
        try:
            result = await block.execute(payload, params)
        except Exception as e:
            return {"status": "error", "channel": "mcp", "sent": False, "block": block_name,
                    "error": f"MCP dispatch failed: {e}"}
        if not isinstance(result, dict) or result_is_refusal(result):
            inner = result.get("result") if isinstance(result, dict) else None
            reason = next((source[key] for source in (inner, result) if isinstance(source, dict) for key in ("error", "reason") if source.get(key)),
                          "block refused the call")
            return {"status": "error", "channel": "mcp", "sent": False, "block": block_name,
                    "error": f"block '{block_name}' refused: {reason}", "result": result}
        return {
            "status": "success",
            "channel": "mcp",
            "sent": True,
            "block": block_name,
            "message_id": result.get("request_id"),
            "result": result,
        }

    # ── Email ──────────────────────────────────────────────────────────────────

    async def _send_email(self, data: Dict) -> Dict:
        to = data.get("to") or data.get("email")
        if not to:
            return {"status": "error", "channel": "email", "sent": False, "error": "to (email) required"}

        # SendGrid when its key is configured, otherwise SMTP_HOST through the
        # same TLS-enforcing stdlib path as the smtp channel.
        sg_key = self.config.get("sendgrid_api_key")
        if sg_key:
            subject = " ".join(str(data.get("subject") or "").split()) or "Cerebrum Notification"
            return await self._send_sendgrid(
                to, subject, str(data.get("message") or data.get("body") or "") or subject, data.get("html") or "", sg_key,
            )
        host = self.config.get("smtp_host")
        if not host:
            return {"status": "error", "channel": "email", "sent": False,
                    "error": "email not configured (set SENDGRID_API_KEY or SMTP_HOST)",
                    "error_kind": UNAVAILABLE}
        given = self.config.get("smtp_port") or os.getenv("SMTP_PORT") or 587
        try:
            port = int(given)
        except (TypeError, ValueError):
            return {"status": "error", "channel": "email", "sent": False,
                    "error": f"the SMTP port is no number: {given!r} (smtp_port, or SMTP_PORT)"}
        return await self._smtp_send(
            "email", data,
            scheme="smtps" if port == 465 else "smtp",
            host=host, port=port,
            user=self.config.get("smtp_user") or None,
            password=self.config.get("smtp_pass") or None,
            from_addr=self.config.get("default_from_email") or "cerebrum@localhost",
            to=to,
        )

    async def _send_sendgrid(self, to: Any, subject: str, body: str, html: str, api_key: str) -> Dict:
        import httpx
        recipients = to if isinstance(to, list) else str(to).split(",")
        payload = {
            "personalizations": [{"to": [{"email": t.strip()} for t in recipients if str(t).strip()]}],
            "from": {"email": self.config.get("default_from_email")},
            "subject": subject,
            "content": [
                {"type": "text/plain", "value": body},
            ],
        }
        if html:
            payload["content"].append({"type": "text/html", "value": html})

        try:
            async with httpx.AsyncClient(timeout=30) as client:
                resp = await client.post(
                    "https://api.sendgrid.com/v3/mail/send",
                    headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
                    json=payload,
                )
                if resp.status_code in (200, 202):
                    return {"status": "success", "channel": "email", "sent": True,
                            "http_status": resp.status_code,
                            "message_id": resp.headers.get("X-Message-Id")}
                return {"status": "error", "channel": "email", "sent": False,
                        "http_status": resp.status_code, "error": f"SendGrid error: {resp.status_code}"}
        except Exception as e:
            return {"status": "error", "channel": "email", "sent": False, "error": f"SendGrid failed: {e}"}

    # ── Envelope, delivery record, outbox ─────────────────────────────────────

    WEBHOOK_RETRIES = 2   # retries after the first attempt (3 attempts total)
    OUTBOX_LIMIT = 1000

    @staticmethod
    def _env(name: str) -> str:
        return os.getenv(name, "").strip()

    @staticmethod
    def _truthy(value: str) -> bool:
        return value.strip().lower() in {"1", "true", "yes", "on"}

    def _envelope(self, data: Dict, channel: str) -> Dict[str, Any]:
        """The one envelope every live channel carries and every record names."""
        payload = data.get("payload")
        return {
            "id": uuid.uuid4().hex,
            "channel": channel,
            "event": str(data.get("event") or "notification"),
            "source": str(data.get("source") or self.name),
            "subject": " ".join(str(data.get("subject") or "").split()),
            "message": str(data.get("message") or data.get("body") or ""),
            "payload": payload if isinstance(payload, dict) else ({} if payload is None else {"value": payload}),
            "sent_at": datetime.now(timezone.utc).isoformat(),
        }

    @staticmethod
    def _redact_target(url: str) -> str:
        """scheme://host[:port]/path -- never userinfo, never the query."""
        parsed = urlparse(url)
        host = parsed.hostname or ""
        port = f":{parsed.port}" if parsed.port else ""
        return f"{parsed.scheme}://{host}{port}{parsed.path or ''}"

    async def _to_outbox(self, channel: str, data: Dict, reason: str) -> Dict:
        # As JSON text and back: the outbox holds what a delivery would have carried.
        envelope = json.loads(json.dumps(self._envelope(data, channel), default=str))
        dropped = 0
        async with kept(self._box) as in_a_file:
            self._outbox.append({"envelope": envelope, "reason": reason})
            if len(self._outbox) > self.OUTBOX_LIMIT:
                dropped = len(self._outbox) - self.OUTBOX_LIMIT
                del self._outbox[:dropped]
        record = {
            "id": envelope["id"],
            "channel": channel,
            "mode": "outbox",
            "delivered": False,
            "attempts": 0,
            "target": None,
            "reason": reason,
            "outbox_size": len(self._outbox),
            "kept": "in a file" if in_a_file else "in memory only: gone when this program ends or the block is made anew",
            **({"oldest_dropped": dropped} if dropped else {}),
        }
        return {
            "status": "outbox",
            "channel": channel,
            "sent": False,
            "message_id": envelope["id"],
            "delivery": record,
            "note": f"nothing left the process, and nothing will send it later: {reason}",
        }

    def _list_outbox(self, data: Dict) -> Dict:
        limit = data.get("limit", 50)
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            return {"status": "error", "error": "limit must be a positive integer"}
        entries = self._outbox[-limit:]
        return {
            "status": "success",
            "channel": "outbox",
            "count": len(self._outbox),
            "shown": len(entries),
            "entries": [
                {"id": e["envelope"]["id"], "channel": e["envelope"]["channel"],
                 "event": e["envelope"]["event"], "reason": e["reason"],
                 "recorded_at": e["envelope"]["sent_at"]}
                for e in entries
            ],
        }

    # ── Webhook ────────────────────────────────────────────────────────────────

    async def _send_webhook(self, data: Dict) -> Dict:
        import asyncio
        import httpx

        # Caller-supplied URL: `url`, `webhook_url`, or an http(s) URL in the
        # unified `to` field. Guarded as a CALLER URL: public hosts only.
        url = data.get("url") or data.get("webhook_url")
        candidate = data.get("to")
        if isinstance(candidate, str) and candidate.startswith(("http://", "https://")):
            if url and url != candidate:
                return {"status": "error", "channel": "webhook", "sent": False,
                        "error": "to and url are one address here and are given differently"}
            url = candidate
        if url:
            url_source, allow_private = "caller", False
        else:
            # Operator-configured URL. The operator may declare, in env, that
            # their sink is on loopback / a private network. Link-local
            # (cloud metadata) stays refused in every mode (app.core.url_guard).
            url = self._env("NOTIFY_WEBHOOK_URL")
            url_source = "env:NOTIFY_WEBHOOK_URL"
            allow_private = self._truthy(self._env("NOTIFY_WEBHOOK_ALLOW_PRIVATE"))
        if not url:
            return await self._to_outbox("webhook", data, "NOTIFY_WEBHOOK_URL not set and no url supplied")

        try:
            url = await asyncio.to_thread(validate_outbound_url, url, allow_private)
        except UnsafeURLError as e:
            return {"status": "error", "channel": "webhook", "sent": False,
                    "error": f"unsafe webhook url ({url_source}): {e}"}

        method = str(data.get("method") or "POST").upper()
        if method != "POST":
            return {"status": "error", "channel": "webhook", "sent": False,
                    "error": f"webhook channel delivers a signed POST only (got {method})"}

        envelope = self._envelope(data, "webhook")
        # Serialize ONCE. Sign these bytes. Send these bytes.
        body = json.dumps(envelope, sort_keys=True, separators=(",", ":"), default=str).encode("utf-8")

        headers: Dict[str, str] = {}
        extra = data.get("headers")
        if isinstance(extra, dict):
            headers.update({str(k): str(v) for k, v in extra.items()})
        headers.update({
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": f"cerebrum-notification/{self.version}",
            "X-Cerebrum-Delivery-Id": envelope["id"],
            "X-Cerebrum-Event": envelope["event"],
            # Wall-clock UTC seconds (not a monotonic loop reading).
            "X-Cerebrum-Timestamp": str(int(time.time())),
        })
        headers = {name: _header_text(value) for name, value in headers.items()}
        secret = self._env("NOTIFY_WEBHOOK_SECRET")
        signed = bool(secret)
        if signed:
            digest = hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
            headers["X-Cerebrum-Signature"] = f"sha256={digest}"

        target = self._redact_target(url)
        timeout = float(self.config.get("webhook_timeout") or 10)
        configured_backoff = self.config.get("webhook_retry_backoff")
        backoff = 0.5 if configured_backoff is None else float(configured_backoff)
        attempts = 0
        last_error: Optional[str] = None
        http_status: Optional[int] = None
        preview = ""
        async with httpx.AsyncClient(timeout=timeout, follow_redirects=False) as client:
            for attempt in range(1, self.WEBHOOK_RETRIES + 2):
                attempts = attempt
                try:
                    resp = await client.post(url, content=body, headers=headers)
                except httpx.HTTPError as exc:
                    last_error = f"{type(exc).__name__}: {exc}"
                else:
                    http_status = resp.status_code
                    preview = resp.text[:500]
                    if 200 <= resp.status_code < 300:
                        record = {
                            "id": envelope["id"], "channel": "webhook", "mode": "live",
                            "delivered": True, "attempts": attempts, "target": target,
                            "url_source": url_source, "signed": signed,
                            "http_status": http_status, "sent_at": envelope["sent_at"],
                            "bytes": len(body),
                        }
                        return {
                            "status": "success", "channel": "webhook", "sent": True,
                            "message_id": envelope["id"], "http_status": http_status,
                            "response_preview": preview, "delivery": record,
                        }
                    last_error = f"HTTP {resp.status_code}"
                    if 300 <= resp.status_code < 400:  # not followed, so nobody took the message
                        last_error += ": the address sends its callers elsewhere, which is not followed; give the address where it is now"
                    if resp.status_code < 500:
                        break  # a redirect or a client error will not change on retry
                if attempt <= self.WEBHOOK_RETRIES and backoff > 0:
                    await asyncio.sleep(backoff * attempt)

        record = {
            "id": envelope["id"], "channel": "webhook", "mode": "live",
            "delivered": False, "attempts": attempts, "target": target,
            "url_source": url_source, "signed": signed,
            "http_status": http_status, "sent_at": envelope["sent_at"],
            "error": last_error, "bytes": len(body),
        }
        return {
            "status": "error", "channel": "webhook", "sent": False,
            "message_id": envelope["id"], "http_status": http_status,
            "response_preview": preview, "delivery": record,
            "error": f"webhook delivery failed after {attempts} attempt(s): {last_error}",
        }

    # ── SMTP (stdlib smtplib, SMTP_URL) ────────────────────────────────────────

    @staticmethod
    def _smtp_deliver(host: str, port: int, scheme: str, user: Optional[str], password: Optional[str],
                      from_addr: str, to_addrs: List[str], msg: EmailMessage, timeout: float) -> Dict[str, Any]:
        """Blocking send; runs in a worker thread. Raises smtplib.SMTPException / OSError."""
        context = ssl.create_default_context()
        if scheme == "smtps":
            client = smtplib.SMTP_SSL(host, port, timeout=timeout, context=context)
            tls = True
        else:
            client = smtplib.SMTP(host, port, timeout=timeout)
            tls = False
        with client:
            client.ehlo()
            if not tls:
                if client.has_extn("starttls"):
                    client.starttls(context=context)
                    client.ehlo()
                    tls = True
                elif scheme == "smtp+starttls":
                    raise smtplib.SMTPException("server does not offer STARTTLS (required by smtp+starttls://)")
            if user:
                if not tls:
                    raise smtplib.SMTPException(
                        "refusing to send SMTP credentials without TLS; use smtps:// or a server that offers STARTTLS"
                    )
                client.login(user, password or "")
            refused = client.send_message(msg, from_addr=from_addr, to_addrs=to_addrs)
            return {"tls": tls, "refused": {k: v[0] for k, v in refused.items()}}

    async def _send_smtp_url(self, data: Dict) -> Dict:
        import asyncio

        smtp_url = self._env("SMTP_URL")
        if not smtp_url:
            return await self._to_outbox("smtp", data, "SMTP_URL not set")

        parsed = urlparse(smtp_url)
        scheme = parsed.scheme.lower()
        if scheme not in ("smtp", "smtps", "smtp+starttls") or not parsed.hostname:
            return {"status": "error", "channel": "smtp", "sent": False,
                    "error": "SMTP_URL must be smtp://, smtps:// or smtp+starttls:// with a host"}
        host = parsed.hostname
        port = parsed.port or (465 if scheme == "smtps" else 587)
        user = unquote(parsed.username) if parsed.username else None
        password = unquote(parsed.password) if parsed.password else None
        query = parse_qs(parsed.query)
        from_addr = (
            (query.get("from") or [None])[0]
            or self._env("NOTIFY_SMTP_FROM")
            or self.config.get("default_from_email")
            or "cerebrum@localhost"
        )
        to = data.get("to") or data.get("email") or self._env("NOTIFY_SMTP_TO")
        if not to:
            return {"status": "error", "channel": "smtp", "sent": False,
                    "error": "to (email) required, or set NOTIFY_SMTP_TO"}
        return await self._smtp_send(
            "smtp", data, scheme=scheme, host=host, port=port,
            user=user, password=password, from_addr=from_addr, to=to,
        )

    async def _smtp_send(self, channel: str, data: Dict, *, scheme: str, host: str, port: int,
                         user: Optional[str], password: Optional[str], from_addr: str, to: Any) -> Dict:
        """One SMTP delivery with retries and a delivery record (smtp and email channels)."""
        import asyncio

        raw_addrs = to if isinstance(to, list) else str(to).split(",")
        to_addrs = [str(t).strip() for t in raw_addrs if t and str(t).strip()]
        if not to_addrs:
            return {"status": "error", "channel": channel, "sent": False, "error": "to (email) required"}

        envelope = self._envelope(data, channel)
        msg = EmailMessage(policy=_MailPolicy())
        msg["Subject"] = envelope["subject"] or " ".join(f"[{envelope['source']}] {envelope['event']}".split())
        msg["From"] = from_addr
        msg["To"] = ", ".join(to_addrs)
        msg["Date"] = format_datetime(datetime.now(timezone.utc))
        msg["X-Cerebrum-Delivery-Id"] = envelope["id"]
        msg["X-Cerebrum-Event"] = _header_text(envelope["event"])
        msg.set_content(envelope["message"] or msg["Subject"])
        html = data.get("html")
        if html:
            msg.add_alternative(str(html), subtype="html")

        target = f"{scheme}://{host}:{port}"
        timeout = float(self.config.get("smtp_timeout") or 15)
        configured_backoff = self.config.get("smtp_retry_backoff")
        backoff = 0.5 if configured_backoff is None else float(configured_backoff)
        attempts = 0
        last_error: Optional[str] = None
        for attempt in range(1, self.WEBHOOK_RETRIES + 2):
            attempts = attempt
            try:
                outcome = await asyncio.to_thread(
                    self._smtp_deliver, host, port, scheme, user, password, from_addr, to_addrs, msg, timeout
                )
            except (smtplib.SMTPException, OSError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
                policy_refusal = (
                    isinstance(exc, (smtplib.SMTPAuthenticationError, smtplib.SMTPRecipientsRefused))
                    or "refusing to send SMTP credentials" in str(exc)
                    or "does not offer STARTTLS" in str(exc)
                )
                if policy_refusal:
                    break  # retrying will not change a policy or auth refusal
            else:
                record = {
                    "id": envelope["id"], "channel": channel, "mode": "live",
                    "delivered": True, "attempts": attempts, "target": target,
                    "tls": outcome["tls"], "authenticated": bool(user),
                    "recipients": to_addrs, "refused": outcome["refused"],
                    "sent_at": envelope["sent_at"],
                }
                return {"status": "success", "channel": channel, "sent": True,
                        "message_id": envelope["id"], "delivery": record}
            if attempt <= self.WEBHOOK_RETRIES and backoff > 0:
                await asyncio.sleep(backoff * attempt)

        record = {
            "id": envelope["id"], "channel": channel, "mode": "live",
            "delivered": False, "attempts": attempts, "target": target,
            "authenticated": False, "recipients": to_addrs,
            "sent_at": envelope["sent_at"], "error": last_error,
        }
        return {"status": "error", "channel": channel, "sent": False,
                "message_id": envelope["id"], "delivery": record,
                "error": f"smtp delivery failed after {attempts} attempt(s): {last_error}"}

    # ── Slack ──────────────────────────────────────────────────────────────────

    async def _send_slack(self, data: Dict) -> Dict:
        import asyncio
        import httpx
        url = data.get("webhook_url") or self.config.get("slack_webhook_url")
        text = data.get("message") or data.get("text", "")
        blocks = data.get("blocks")

        if not url:
            return {"status": "error", "channel": "slack", "sent": False,
                    "error": "Slack webhook URL not configured", "error_kind": UNAVAILABLE}
        # Slack incoming webhooks are public endpoints: the same public-host
        # guard as a caller-supplied webhook, whoever supplied the URL.
        try:
            url = await asyncio.to_thread(validate_outbound_url, url, False)
        except UnsafeURLError as e:
            return {"status": "error", "channel": "slack", "sent": False,
                    "error": f"unsafe slack webhook url: {e}"}
        if blocks is not None and not isinstance(blocks, list):
            return {"status": "error", "channel": "slack", "sent": False,
                    "error": "blocks must be a list of Slack block objects"}

        payload = {"text": text}
        if blocks:
            payload["blocks"] = blocks

        try:
            async with httpx.AsyncClient(timeout=30, follow_redirects=False) as client:
                resp = await client.post(url, json=payload)
                if resp.status_code == 200 and resp.text == "ok":
                    return {"status": "success", "channel": "slack", "sent": True, "http_status": 200}
                return {"status": "error", "channel": "slack", "sent": False,
                        "http_status": resp.status_code,
                        "error": f"Slack error: {resp.status_code} {resp.text[:200]}"}
        except Exception as e:
            return {"status": "error", "channel": "slack", "sent": False, "error": f"Slack failed: {e}"}

    # ── WhatsApp ───────────────────────────────────────────────────────────────

    async def _send_whatsapp(self, data: Dict) -> Dict:
        """Through the block that holds the product's provider, consent and allowlist. Its word is this send's word."""
        to = data.get("to")
        text = data.get("message") or data.get("body") or data.get("text")
        if not isinstance(to, str) or "," in to:
            return {"status": "error", "channel": "whatsapp", "sent": False, "error": "to required: one number"}
        if not isinstance(text, str):
            return {"status": "error", "channel": "whatsapp", "sent": False, "error": "message required: whatsapp carries text"}
        try:
            block = self.resolve_block("connector_messaging")
        except Exception as e:  # restricted / tier-gated resolution
            logger.warning("connector_messaging cannot be used: %s", e)
            block = None
        if block is None:
            return {"status": "error", "channel": "whatsapp", "sent": False, "error_kind": UNAVAILABLE,
                    "error": "the block connector_messaging, which sends to whatsapp, is not here"}
        answer = await block.execute({"to": to, "body": text}, {"action": "send"})
        result = answer.get("result") if isinstance(answer, dict) and isinstance(answer.get("result"), dict) else {}
        message_id = result.get("message_id") or (result.get("data") or {}).get("message_id")
        if result_is_refusal(answer) or result_is_refusal(result) or not message_id:
            why = result.get("error") or result.get("reason") or result.get("detail") or "connector_messaging did not say that it was sent"
            return {"status": "error", "channel": "whatsapp", "sent": False, "error": f"whatsapp: {why}"}
        return {"status": "success", "channel": "whatsapp", "sent": True, "message_id": message_id}

    # ── Notices: raised, sent, failed, read ────────────────────────────────────

    NOTICE_LIMIT = 5000  # of one customer; the oldest that are done make room, one that is open never does

    @staticmethod
    def _kept_word(in_a_file: Optional[bool]) -> str:
        return "in a file" if in_a_file else "in memory only: gone when this program ends or the block is made anew"

    @staticmethod
    def _state(notice: Dict) -> str:
        """``open`` while a channel has not taken it; ``recorded`` when none was to send it."""
        states = {d["state"] for d in notice["deliveries"].values()} - {"switched_off"}
        return "open" if states - {"sent"} else "sent" if states else "recorded"

    def _shown_notice(self, notice: Dict) -> Dict:
        return {**{k: v for k, v in notice.items() if k not in ("tenant_id", "html") and v is not None}, "state": self._state(notice), "read": bool(notice["read_at"])}

    def _on_for(self, tenant: str, person: str, kind: str) -> List[str]:
        """The channels this person switched on for this kind of notice. ``*`` is every kind that is not named."""
        chosen = self._book.people.get(tenant, {}).get(person, {}).get("channels", {})
        return [c for c in self.TO_A_PERSON if chosen.get(c, {}).get(kind, chosen.get(c, {}).get("*")) is True]

    def _address(self, notice: Dict, channel: str) -> Optional[str]:
        """The address the program said for this notice, else the person's own as it is now."""
        said = notice["deliveries"][channel].get("said_to")
        return said or self._book.people.get(notice["tenant_id"], {}).get(notice["person_id"], {}).get("addresses", {}).get(channel)

    def _for_whom(self, data: Dict) -> Optional[List[str]]:
        """The persons a notice is for, None for everyone who switched its kind on."""
        everyone = data.get("everyone")
        ways = [w for w in ("person_id", "person_ids") if data.get(w) is not None] + (["everyone"] if everyone is True else [])
        if len(ways) != 1 or everyone not in (None, True, False):
            raise ValueError("say for whom, in one way: person_id, person_ids, or everyone: true for all who switched this kind on")
        if ways == ["everyone"]:
            return None
        people = data["person_ids"] if ways == ["person_ids"] else [data["person_id"]]
        if not isinstance(people, list) or not people:
            raise ValueError("person_ids must be a list of persons")
        return list(dict.fromkeys(_text(p, "person_id") for p in people))

    async def _notify(self, data: Dict) -> Dict:
        tenant, kind, message = data["tenant_id"], _text(data.get("kind"), "kind"), data.get("message")
        if not isinstance(message, str):
            raise ValueError("message is required, as text")
        for field in ("subject", "html"):
            if data.get(field) is not None and not isinstance(data[field], str):
                raise ValueError(f"{field} must be a text")
        people, named, to = self._for_whom(data), data.get("channels"), data.get("to")
        if named is not None and (not isinstance(named, list) or not named or any(c not in self.TO_A_PERSON for c in named)):
            raise ValueError(f"channels must be a list of any of {', '.join(self.TO_A_PERSON)}")
        if to is not None and (not isinstance(to, str) or "," in to or data.get("person_id") is None or named is None or len(named) != 1 or named == ["slack"]):
            raise ValueError("to is one address, for one person_id and one channel in channels; slack has the product's own")
        payload = data.get("payload")
        try:
            payload = None if payload is None else json.loads(json.dumps(payload, allow_nan=False))
        except (TypeError, ValueError):
            raise ValueError("payload must be plain values, as JSON holds them") from None

        raised: List[Dict] = []
        async with kept(self._book) as in_a_file:
            if people is None:
                people = [p for p in self._book.people.get(tenant, {}) if self._on_for(tenant, p, kind)]
            for person in people:
                channels = list(dict.fromkeys(named)) if named else self._on_for(tenant, person, kind)
                chosen_by = {"state": "waiting", "attempts": 0, "chosen_by": "the program" if named else "the person", **({"said_to": to} if to else {})}
                notice = {
                    "notice_id": uuid.uuid4().hex, "tenant_id": tenant, "person_id": person, "kind": kind, "subject": data.get("subject"),
                    "message": message, "html": data.get("html"), "payload": payload, "raised_at": _now(), "read_at": None,
                    "deliveries": {c: dict(chosen_by) for c in channels},
                }
                self._book.notices[notice["notice_id"]] = notice
                raised.append({"notice_id": notice["notice_id"], "person_id": person, "channels": channels})
            dropped = self._make_room(tenant, {one["notice_id"] for one in raised})
        for one in raised:
            await self._tell_the_program(one["notice_id"], tenant, one["person_id"], kind)
            for channel in one["channels"]:
                await self._deliver(one["notice_id"], channel)
        async with kept(self._book):
            shown = [self._shown_notice(self._book.notices[one["notice_id"]]) for one in raised if one["notice_id"] in self._book.notices]
        still, listed = (sum(n["state"] == state for n in shown) for state in ("open", "recorded"))
        note = (f"{still} could not be sent by every channel and stay open: send_open tries them again" if still
                else "nobody switched this kind on, so no notice was raised" if not shown
                else f"{listed} stand in the person's list only: no channel is switched on for {kind[:60]!r}" if listed else "")
        return {
            "status": "partial" if still else "success", "notices": shown, "count": len(shown), "sent": bool(shown) and all(n["state"] == "sent" for n in shown),
            **({"note": note} if note else {}), **({"oldest_dropped": dropped} if dropped else {}), "notices_kept": self._kept_word(in_a_file),
        }

    def _make_room(self, tenant: str, new: set) -> int:
        mine = [n for n in self._book.notices.values() if n["tenant_id"] == tenant]
        done = sorted((n for n in mine if n["notice_id"] not in new and self._state(n) != "open"), key=lambda n: (n["read_at"] is None, n["raised_at"]))
        gone = done[: max(0, len(mine) - self.NOTICE_LIMIT)]
        for notice in gone:
            del self._book.notices[notice["notice_id"]]
        return len(gone)

    async def _tell_the_program(self, notice_id: str, tenant: str, person: str, kind: str) -> None:
        """For a page that is open now: whoever subscribed to ``notice.raised`` hears whose it is, not what it says."""
        await notification_hub.emit(NotificationEvent(event_type="notice.raised", source_block=self.name,
                                                      payload={"notice_id": notice_id, "tenant_id": tenant, "person_id": person, "kind": kind}))

    def _cannot(self, channel: str, to: Optional[str]) -> str:
        """Why nothing would leave, before anything is tried. A notice does not go into the outbox: it stays open itself."""
        if to is None and channel in ("email", "smtp", "whatsapp"):
            return f"no address of this person is known for {channel}: set_preferences takes it in addresses"
        if channel == "smtp" and not self._env("SMTP_URL"):
            return "SMTP_URL not set"
        if channel == "webhook" and to is None and not self._env("NOTIFY_WEBHOOK_URL"):
            return "NOTIFY_WEBHOOK_URL not set and the person has no address for webhook"
        return ""

    async def _deliver(self, notice_id: str, channel: str) -> None:
        """Mark, send, close: three steps, so that a stop between any two of them never sends twice."""
        async with kept(self._book):
            notice = self._book.notices.get(notice_id)
            if notice is None or notice["deliveries"][channel]["state"] not in ("waiting", "failed"):
                return  # another call has it
            delivery = notice["deliveries"][channel]
            if delivery["chosen_by"] == "the person" and channel not in self._on_for(notice["tenant_id"], notice["person_id"], notice["kind"]):
                delivery.update(state="switched_off", at=_now())
                return
            to = self._address(notice, channel)
            delivery.update(attempts=delivery["attempts"] + 1, at=_now())
            cannot = self._cannot(channel, to)
            if cannot:
                delivery.update(state="failed", why=cannot)
                return
            delivery["state"] = "sending"
            mine = json.loads(json.dumps(notice))
        payload = mine["payload"] if isinstance(mine["payload"], dict) else {} if mine["payload"] is None else {"value": mine["payload"]}
        said = {"channel": channel, "message": mine["message"], "event": mine["kind"], "payload": {**payload, "notice_id": notice_id},
                **{k: mine[k] for k in ("subject", "html") if mine[k]}, **({"url" if channel == "webhook" else "to": to} if to and channel != "slack" else {})}
        try:
            result = await self._send(said)
        except Exception as exc:  # noqa: BLE001 - whether it left nobody can say, so it is not sent again by itself
            result = {"error": f"{type(exc).__name__}: {exc}"}
        async with kept(self._book):
            notice = self._book.notices.get(notice_id)
            if notice is not None and notice["deliveries"][channel]["state"] == "sending":
                why = str(result.get("error") or result.get("note") or "the channel did not say why")[:500]
                self._close(notice, channel, result.get("sent"), why, result.get("message_id"))

    def _close(self, notice: Dict, channel: str, sent: Any, why: str, message_id: Any = None) -> None:
        delivery = notice["deliveries"][channel]
        if sent is True:
            delivery.pop("why", None)
            delivery.update(state="sent", sent_at=_now(), **({"message_id": str(message_id)} if message_id else {}))
            day = self._book.sent_counts.setdefault(notice["tenant_id"], {}).setdefault(delivery["sent_at"][:10], {})
            day[channel] = day.get(channel, 0) + 1
        elif sent is False:
            delivery.update(state="failed", failed_at=_now(), why=why)
        else:
            delivery["why"] = why

    async def _send_open(self, data: Dict) -> Dict:
        """Everything of this customer that a channel did not take yet, once more. The program calls it as often as it wants."""
        tenant, only, person = data["tenant_id"], data.get("notice_id"), data.get("person_id")

        def asked() -> List[Dict]:
            return [n for n in self._book.notices.values() if n["tenant_id"] == tenant and only in (None, n["notice_id"]) and person in (None, n["person_id"])]

        async with kept(self._book) as in_a_file:
            mine = asked()
            if only is not None and not mine:
                raise ValueError(f"there is no notice {str(only)[:60]!r} here")
            todo = [(n["notice_id"], c) for n in mine for c, d in n["deliveries"].items() if d["state"] in ("waiting", "failed")]
        for notice_id, channel in todo:
            await self._deliver(notice_id, channel)
        async with kept(self._book):
            tried = {i for i, _ in todo}
            shown = [self._shown_notice(n) for n in asked() if n["notice_id"] in tried]
            unsure = [{"notice_id": n["notice_id"], "person_id": n["person_id"], "channel": c, "since": d["at"], **({"why": d["why"]} if d.get("why") else {})}
                      for n in asked() for c, d in n["deliveries"].items() if d["state"] == "sending"]
        still = sum(n["state"] == "open" for n in shown)
        return {
            "status": "partial" if still or unsure else "success", "notices": shown, "count": len(shown), "still_open": still, "unsure": unsure,
            **({"note": "the unsure ones were on their way when the program stopped, or the channel did not say; they may be out and are not sent again until settle says"}
               if unsure else {}),
            "notices_kept": self._kept_word(in_a_file),
        }

    async def _settle(self, data: Dict) -> Dict:
        """Somebody looked whether it had gone out."""
        if not isinstance(data.get("was_sent"), bool):
            raise ValueError("was_sent is required: true or false")
        channel = _text(data.get("channel"), "channel")
        async with kept(self._book) as in_a_file:
            notice = self._book.notices.get(_text(data.get("notice_id"), "notice_id"))
            if notice is None or notice["tenant_id"] != data["tenant_id"] or channel not in notice["deliveries"]:
                raise ValueError("there is no such notice here, or it was not to go by this channel")
            state = notice["deliveries"][channel]["state"]
            if state != "sending":
                raise ValueError(f"by {channel} it is {state}; only one that may be out is settled")
            self._close(notice, channel, data["was_sent"], "somebody looked: it had not been sent")
            return {"status": "success", "notices": [self._shown_notice(notice)], "count": 1, "notices_kept": self._kept_word(in_a_file)}

    async def _list_notices(self, data: Dict) -> Dict:
        limit, only = data.get("limit", 50), data.get("only")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
            raise ValueError("limit must be a positive integer")
        if only not in (None, "unread", "read", "open"):
            raise ValueError("only must be unread, read or open")
        person = None if data.get("everyone") is True else _text(data.get("person_id"), "person_id")
        async with kept(self._book) as in_a_file:
            mine = [self._shown_notice(n) for n in self._book.notices.values() if n["tenant_id"] == data["tenant_id"] and person in (None, n["person_id"])]
        fits = {None: lambda n: True, "open": lambda n: n["state"] == "open", "read": lambda n: n["read"], "unread": lambda n: not n["read"]}[only]
        found = [n for n in reversed(mine) if fits(n)]
        return {"status": "success", "notices": found[:limit], "count": len(found), "shown": len(found[:limit]), "unread": sum(not n["read"] for n in mine),
                "open": sum(n["state"] == "open" for n in mine), "notices_kept": self._kept_word(in_a_file)}

    async def _mark_read(self, data: Dict) -> Dict:
        person, ids = _text(data.get("person_id"), "person_id"), data.get("notice_ids")
        if ids is None and data.get("notice_id") is not None:
            ids = [data["notice_id"]]
        if (data.get("all") is True) == (ids is not None) or ids is not None and not isinstance(ids, list):
            raise ValueError("say which: notice_id, a list of notice_ids, or all: true")
        async with kept(self._book) as in_a_file:
            mine = {i: n for i, n in self._book.notices.items() if n["tenant_id"] == data["tenant_id"] and n["person_id"] == person}
            wanted = list(mine) if ids is None else [str(i) for i in ids]
            missing = [i for i in wanted if i not in mine]
            if missing and len(missing) == len(wanted):
                raise ValueError(f"there is no notice {missing[0][:60]!r} of this person here")
            for notice_id in wanted:
                if notice_id in mine and mine[notice_id]["read_at"] is None:
                    mine[notice_id]["read_at"] = _now()
            read = {i: mine[i]["read_at"] for i in wanted if i in mine}
        return {"status": "partial" if missing else "success", "read": read, "count": len(read), **({"not_found": missing} if missing else {}),
                "notices_kept": self._kept_word(in_a_file)}

    # ── What a person chose ────────────────────────────────────────────────────

    async def _preferences(self, data: Dict) -> Dict:
        person = _text(data.get("person_id"), "person_id")
        async with kept(self._book) as in_a_file:
            there = json.loads(json.dumps(self._book.people.get(data["tenant_id"], {}).get(person) or {"channels": {}, "addresses": {}}))
        return {"status": "success", "preferences": there["channels"], "addresses": there["addresses"], "notices_kept": self._kept_word(in_a_file),
                **({} if there["channels"] else {"note": "this person chose no channel yet: notices stand in the list and go nowhere"})}

    async def _set_preferences(self, data: Dict) -> Dict:
        """What is said is changed, the rest stays. null takes a choice or an address away."""
        person = _text(data.get("person_id"), "person_id")
        chosen, addresses = data.get("preferences"), data.get("addresses")
        if chosen is None and addresses is None:
            raise ValueError("preferences or addresses is required, as {'email': {'price_alert': true}} and {'email': 'p1@example.com'}")
        for name, said in (("preferences", chosen), ("addresses", addresses)):
            if said is not None and (not isinstance(said, dict) or any(c not in self.TO_A_PERSON for c in said)):
                raise ValueError(f"{name} must be an object by channel: {', '.join(self.TO_A_PERSON)}")
        for channel, on in (chosen or {}).items():
            by_kind = on if isinstance(on, dict) else {"*": on}
            if not all(isinstance(kind, str) and kind.strip() and (yes is None or isinstance(yes, bool)) for kind, yes in by_kind.items()):
                raise ValueError(f"preferences.{channel} must be true or false for every kind of notice, or an object of kinds, each true or false")
        for channel, to in (addresses or {}).items():
            if channel == "slack":
                raise ValueError("slack goes to the product's one address; no person has one of their own")
            if to is not None and (not isinstance(to, str) or not to.strip() or any(sign in to for sign in ",\r\n")):
                raise ValueError(f"addresses.{channel} must be one address")
            if to is not None and channel == "webhook" and not to.strip().startswith(("http://", "https://")):
                raise ValueError("addresses.webhook must be a web address")
        async with kept(self._book):
            there = self._book.people.setdefault(data["tenant_id"], {}).setdefault(person, {"channels": {}, "addresses": {}})
            for channel, on in (chosen or {}).items():
                # true or false is for every kind and takes the place of what was chosen; an object changes only the kinds it names
                now = {**there["channels"].get(channel, {}), **on} if isinstance(on, dict) else {"*": on}
                there["channels"][channel] = {kind: yes for kind, yes in now.items() if yes is not None}
                if not there["channels"][channel]:
                    del there["channels"][channel]
            for channel, to in (addresses or {}).items():
                there["addresses"].pop(channel, None)
                if to is not None:
                    there["addresses"][channel] = to.strip()
        return await self._preferences(data)

    async def _usage(self, data: Dict) -> Dict:
        """How many notices went out, by day (UTC) and channel."""
        ends = []
        for name, said in (("start", data.get("start")), ("end", data.get("end"))):
            try:
                ends.append(None if said is None else date.fromisoformat(str(said)[:10]).isoformat())
            except ValueError:
                raise ValueError(f"{name} must be a date like 2026-01-31") from None
        async with kept(self._book) as in_a_file:
            days = {day: dict(by) for day, by in sorted(self._book.sent_counts.get(data["tenant_id"], {}).items())
                    if (ends[0] is None or day >= ends[0]) and (ends[1] is None or day <= ends[1])}
        totals: Dict[str, int] = {}
        for by in days.values():
            for channel, sent in by.items():
                totals[channel] = totals.get(channel, 0) + sent
        return {"status": "success", "sent_by_channel": totals, "days": days, "count": sum(totals.values()),
                "note": "notices that a channel took; a plain send or broadcast is not counted", "notices_kept": self._kept_word(in_a_file)}

    # ── Health ─────────────────────────────────────────────────────────────────

    def _health_check(self) -> Dict:
        channels = []
        channels.append("mcp")
        if self.config.get("sendgrid_api_key") or self.config.get("smtp_host"):
            channels.append("email")
        if self.config.get("slack_webhook_url"):
            channels.append("slack")
        channels.append("webhook")
        channels.append("smtp")
        webhook_live = bool(self._env("NOTIFY_WEBHOOK_URL"))
        smtp_live = bool(self._env("SMTP_URL"))
        return {
            "status": "healthy",
            "available_channels": channels,
            # Live means an env target is configured; otherwise the channel
            # records to the outbox and says so per result.
            "delivery": {
                "webhook": "live" if webhook_live else "outbox",
                "webhook_signed": bool(self._env("NOTIFY_WEBHOOK_SECRET")),
                "smtp": "live" if smtp_live else "outbox",
                "whatsapp": "through connector_messaging, which says itself whether it can send",
                "outbox_size": len(self._outbox),
            },
            "block_id": self.name,
            "version": self.version,
        }
