"""One number: the set-up check, what comes in, and what is sent."""

from __future__ import annotations

import base64
import hashlib
import hmac
import inspect
import json
import os
import re
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, fields
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .errors import NotAuthentic, NotSent, NotSetUp, OutcomeUnknown, Refused
from .records import Delivery, address, moment, problem, take_apart
from .seen import Seen

WINDOW_S = 24 * 3600  # how long after a person's last message a free text may be sent to them
MAX_TEXT = 4096  # characters of one text message
WINDOW_CLOSED = 131047  # the service's own code for it
LARGEST_ATTACHMENT = 100 * 1024 * 1024  # bytes, when a call names no limit
NAME = re.compile(r"[a-z0-9_]{1,512}")
LANGUAGE = re.compile(r"[a-z]{2,3}(_[A-Za-z]{2,4})?")
#: What an HTTP client calls the failures in which nothing left this machine.
_NOT_REACHED = {"ConnectError", "ConnectTimeout", "PoolTimeout", "UnsupportedProtocol", "InvalidURL", "ConnectionRefusedError"}
RECEIVES = ("app_secret", "phone_number_id")
SENDS = ("access_token", "phone_number_id", "api_version", "base_url")


@dataclass(frozen=True)
class Settings:
    """What the operator reads on the app's page at the service. Each is an environment variable, ``WHATSAPP_`` in front."""

    phone_number_id: str = ""  # the service's id of the number, not the number itself
    access_token: str = ""  # signs what is sent
    app_secret: str = ""  # signs what comes in
    verify_token: str = ""  # a word the operator chooses, repeated by the service at the set-up
    api_version: str = ""  # such as v24.0; the service retires old ones, so none is built in
    base_url: str = "https://graph.facebook.com"

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> Settings:
        return cls(**{f.name: env[name] for f in fields(cls) if (name := f"WHATSAPP_{f.name.upper()}") in env and env[name].strip()})


SETTINGS = tuple(f.name for f in fields(Settings))


class WhatsApp:
    """``file`` keeps which deliveries have come. ``client`` is an ``httpx.Client`` or one with the same ``get`` and ``post``."""

    def __init__(self, file: str | Path, settings: Settings, client: Any = None, clock: Callable[[], float] = time.time,
                 timeout_s: float = 30) -> None:
        # a setting read from a file often ends in a new line, and no signature would ever fit
        self.settings = Settings(**{name: str(getattr(settings, name)).strip() for name in SETTINGS})
        self._client, self._clock, self._timeout = client, clock, timeout_s
        self._seen = Seen(file)

    @classmethod
    def from_env(cls, client: Any = None) -> WhatsApp:
        file = os.environ.get("WHATSAPP_FILE") or Path(os.environ.get("DATA_DIR") or "data") / "whatsapp.db"
        return cls(file, Settings.from_env(), client)

    def close(self) -> None:
        self._seen.close()

    def missing(self, *names: str) -> list[str]:
        """The settings that are not given, by the name of their environment variable."""
        return [f"WHATSAPP_{n.upper()}" for n in names or SETTINGS if not str(getattr(self.settings, n)).strip()]

    def wrong(self, *names: str) -> list[str]:
        """Why the settings that are given cannot be used. Nothing is asked of the service: it alone knows whether a token
        is still good."""
        s, out = self.settings, []
        for name in names or SETTINGS:
            value, variable = getattr(s, name), f"WHATSAPP_{name.upper()}"
            if not value:
                continue
            if any("\ud800" <= c <= "\udfff" for c in value):
                out.append(f"{variable} holds a character that is none")
            elif name == "api_version" and not re.fullmatch(r"v\d+\.\d+", value, re.ASCII):
                out.append(f"{variable} is like v24.0, not {value!r}")
            elif name == "phone_number_id" and not re.fullmatch(r"\d+", value, re.ASCII):
                out.append(f"{variable} is digits: the service's id of the number, not the number itself")
            elif name == "access_token" and not (value.isascii() and value.isprintable()):
                out.append(f"{variable} holds a character that no token has")
            elif name == "base_url" and (why := _unsafe(value, plain=True)):
                out.append(f"{variable}: {why}")
        return out

    def _need(self, *names: str) -> None:
        if missing := self.missing(*names):
            raise NotSetUp(missing)
        if wrong := self.wrong(*names):
            raise Refused("; ".join(wrong))

    def ready(self, *names: str) -> bool:
        """Whether what needs these settings would get past them. ``receive`` and ``send_text`` ask the same."""
        return not self.missing(*names) and not self.wrong(*names)

    # ---------- what comes in ----------
    def handshake(self, query: Mapping[str, str]) -> str:
        """The answer to the service's check at the set-up: send it back as plain text with status 200."""
        self._need("verify_token")
        if not isinstance(query, Mapping):
            raise Refused("the query of the request is needed, as names and values")
        word, challenge = str(query.get("hub.verify_token") or ""), query.get("hub.challenge")
        if query.get("hub.mode") != "subscribe" or not hmac.compare_digest(word.encode("utf-8", "replace"), self.settings.verify_token.encode()):
            raise NotAuthentic("the set-up check does not carry the word that was agreed")
        if not isinstance(challenge, str) or not challenge:
            raise Refused("the set-up check carries no hub.challenge")
        return challenge

    def receive(self, headers: Mapping[str, str], body: bytes, then: Callable[[Delivery], Any] | None = None) -> Delivery:
        """A delivery of the service, checked and taken apart. A record the product has saved before is only counted.

        A record is marked as seen only when the product has it. ``then`` is called with what is new, and it is marked when
        that returned. Without ``then`` nothing is marked: save what is new, then call ``saved(delivery.receipt)``. When
        saving fails, answer the service with 500 and not 200: it delivers again, and the record is new again. Until it is
        marked, two deliveries at once give the same record twice: save it under its message_id.
        """
        self._need(*RECEIVES)
        if not isinstance(body, bytes) or not isinstance(headers, Mapping):
            raise Refused("the request's headers and its raw body, as bytes, are needed")
        given = next((v for k, v in headers.items() if str(k).lower() == "x-hub-signature-256"), None)
        ours = "sha256=" + hmac.new(self.settings.app_secret.encode(), body, hashlib.sha256).hexdigest()
        if not isinstance(given, str) or not hmac.compare_digest(given.encode("utf-8", "replace"), ours.encode()):
            raise NotAuthentic("the delivery has no signature" if not given else "the delivery's signature is wrong")
        number, now = self.settings.phone_number_id, self._clock()
        out = take_apart(body, number)
        with self._seen.all_or_nothing():
            self._seen.forget_old(now)
            messages = {m.message_id: m for m in reversed(out.messages) if self._seen.is_new(number, m.message_id, "message")}
            statuses = {(s.message_id, s.status): s for s in reversed(out.statuses) if self._seen.is_new(number, s.message_id, s.status)}
            out.repeated = len(out.messages) + len(out.statuses) - len(messages) - len(statuses)
            out.messages, out.statuses = list(messages.values())[::-1], list(statuses.values())[::-1]
            new = [(m.message_id, "message", m.at, "" if m.kind == "system" else m.sender,  # a notice of the service is no word of the person
                    min(datetime.fromisoformat(m.at).timestamp(), now)) for m in out.messages]
            new += [(s.message_id, s.status, s.at, "", 0.0) for s in out.statuses]
            if then is None:
                out.receipt = self._seen.hand_out(number, new, now) if new else ""
            else:
                if new or out.unread or out.other_changes:
                    waiting = then(out)
                    if inspect.iscoroutine(waiting):
                        waiting.close()
                        raise Refused("'then' has to be a plain function, not an async one")
                self._seen.mark(number, new, now)
        return out

    def saved(self, receipt: str) -> int:
        """The product has saved what ``receive`` gave with this receipt: from now on it is seen, and a delivery of it is
        only counted. Returns how many records were marked now; calling it again is no harm."""
        self._need("phone_number_id")
        number = self.settings.phone_number_id
        with self._seen.all_or_nothing():
            given = self._seen.handed_out(number, receipt) if isinstance(receipt, str) else []
            if not given:
                raise Refused("there is no such receipt: it is what receive gave with what was new")
            return self._seen.mark(number, given, self._clock())

    def message_status(self, message_id: str) -> list[dict[str, str]]:
        """What the service has told about a sent message, oldest first; empty when it has told nothing yet."""
        self._need("phone_number_id")
        if not isinstance(message_id, str) or not message_id.strip():
            raise Refused("the id of a sent message is needed")
        return [{"status": s, "at": at} for s, at in self._seen.statuses(self.settings.phone_number_id, message_id)]

    def media(self, ref: str, limit: int = LARGEST_ATTACHMENT) -> tuple[bytes, str]:
        """The content of an attachment and its type. The service keeps it for a few weeks only."""
        self._need("access_token", "api_version", "base_url")
        if not isinstance(ref, str) or not ref.isascii() or not ref.isalnum():
            raise Refused("the media reference of a message is needed")
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            raise Refused("limit is a number of bytes, from 1")
        about = self._json(self._get(self._url(ref)))
        url, size = about.get("url"), about.get("file_size")
        if not isinstance(url, str):
            raise NotSent("the service gave no address for the attachment")
        if isinstance(size, int) and size > limit:
            raise Refused(f"the attachment has {size} bytes, more than {limit}")
        answer, mime_type = self._get(_safe(url)), str(about.get("mime_type") or "")
        content = answer.content
        if len(content) > limit:
            raise Refused(f"the attachment has {len(content)} bytes, more than {limit}")
        if why := _not_the_attachment(content, about, mime_type, str(getattr(answer, "headers", {}).get("content-type") or "")):
            raise NotSent(why)
        return content, mime_type

    # ---------- what is sent ----------
    def window(self, to: str) -> dict[str, Any]:
        """Whether a free text may be sent to this person now, and until when."""
        self._need("phone_number_id")
        last = self._seen.last_wrote(self.settings.phone_number_id, address(to))
        return {"open": last is not None and self._clock() < last + WINDOW_S,
                "last_message_at": None if last is None else moment(last),
                "closes_at": None if last is None else moment(last + WINDOW_S)}

    def send_text(self, to: str, text: str, reply_to: str = "") -> str:
        """Send a text, once. Only within 24 hours of the person's last message. Returns the message's id."""
        self._need(*SENDS)
        to = address(to)
        if not isinstance(text, str) or not text.strip():
            raise Refused("the text is empty")
        if len(text) > MAX_TEXT:
            raise Refused(f"the text has {len(text)} characters, and one message holds {MAX_TEXT}")
        window = self.window(to)
        if not window["open"]:
            when = f"their last message came at {window['last_message_at']}" if window["last_message_at"] else "no message from them is known"
            raise Refused(f"the 24-hour window for {to} is closed: {when}. Send a template message instead")
        body: dict[str, Any] = {"to": to, "type": "text", "text": {"preview_url": False, "body": text}}
        if reply_to:
            body["context"] = {"message_id": str(reply_to)}
        return self._send(body)

    def send_template(self, to: str, name: str, language: str, values: Sequence[str] | Mapping[str, str] = (),
                      extra: Sequence[Mapping[str, Any]] = ()) -> str:
        """Send a template the service has approved, at any time. ``values`` fill the places in its text: a list for
        {{1}}, {{2}}, or names and texts. ``extra`` holds a header's or a button's component as the service writes it."""
        self._need(*SENDS)
        to = address(to)
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Refused("the template's name is needed: small letters, digits and _")
        if not isinstance(language, str) or not LANGUAGE.fullmatch(language):
            raise Refused("the template's language is needed, such as en or en_US")
        named = isinstance(values, Mapping)
        if not named and (isinstance(values, str) or not isinstance(values, Sequence)):
            raise Refused("values is a list of texts, or names with texts")
        if not isinstance(extra, Sequence) or not all(isinstance(e, Mapping) and e.get("type") for e in extra):
            raise Refused("extra is a list of components, each with its type")
        pairs = list(values.items()) if named else [(str(i), v) for i, v in enumerate(values, 1)]
        for place, value in pairs:
            if not isinstance(value, str) or not value.strip():
                raise Refused(f"the value for {place} has to be a text; write a number or an amount as it shall be read")
        filled = [{"type": "text", **({"parameter_name": place} if named else {}), "text": value} for place, value in pairs]
        parts = [dict(e) for e in extra] + ([{"type": "body", "parameters": filled}] if filled else [])
        template = {"name": name, "language": {"code": language}, **({"components": parts} if parts else {})}
        return self._send({"to": to, "type": "template", "template": template})

    # ---------- the service ----------
    def _url(self, *path: str) -> str:
        return "/".join((self.settings.base_url.rstrip("/"), self.settings.api_version, *path))

    def _http(self) -> Any:
        if self._client is None:
            try:
                import httpx
            except ImportError:
                raise NotSent("the package httpx is not installed, so the service was not asked") from None

            self._client = httpx.Client()
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.settings.access_token}"}

    def _get(self, url: str) -> Any:
        client, headers = self._http(), self._headers()
        try:
            answer = client.get(url, headers=headers, timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001 - each HTTP client has its own errors
            raise NotSent(f"the service did not answer ({type(exc).__name__})") from None
        if not 200 <= answer.status_code < 300:
            raise NotSent(self._why(answer))
        return answer

    def _send(self, body: dict[str, Any]) -> str:
        """One request, never repeated: a message sent twice cannot be taken back."""
        url = self._url(self.settings.phone_number_id, "messages")
        whole = {"messaging_product": "whatsapp", "recipient_type": "individual", **body}
        try:  # what cannot be written as a request is found before anything is on its way
            json.dumps(whole, ensure_ascii=False, allow_nan=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError):
            raise Refused("the message cannot be written: it holds half a character, or a value that is no text, number, list or object") from None
        client, headers = self._http(), self._headers()
        try:
            answer = client.post(url, headers=headers, json=whole, timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001 - each HTTP client has its own errors
            if {c.__name__ for c in type(exc).__mro__} & _NOT_REACHED:
                raise NotSent(f"the service could not be reached ({type(exc).__name__}); nothing was sent") from None
            raise OutcomeUnknown(f"the service did not answer ({type(exc).__name__}); the message may have been sent") from None
        if answer.status_code >= 500 or answer.status_code == 408:
            raise OutcomeUnknown(f"{self._why(answer)}; the message may have been sent")
        if not 200 <= answer.status_code < 300:
            if self._error(answer).get("code") == WINDOW_CLOSED:
                raise Refused(f"the 24-hour window for {body['to']} is closed, the service says. Send a template message instead")
            raise NotSent(f"{self._why(answer)}; nothing was sent")
        try:
            message_id = answer.json()["messages"][0]["id"]
        except (ValueError, KeyError, IndexError, TypeError):
            message_id = None
        if not isinstance(message_id, str) or not message_id:
            raise OutcomeUnknown("the service took the message and gave it no id")
        return message_id

    @staticmethod
    def _json(answer: Any) -> dict[str, Any]:
        try:
            data = answer.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            raise NotSent("the service's answer cannot be read")
        return data

    def _error(self, answer: Any) -> dict[str, Any]:
        try:
            error = answer.json()["error"]
        except (ValueError, KeyError, TypeError):
            return {}
        return error if isinstance(error, dict) else {}

    def _why(self, answer: Any) -> str:
        error = self._error(answer)
        return f"the service answered {answer.status_code}" + (f" ({problem(error, self._hide)})" if error else "")

    def _hide(self, words: str) -> str:
        for secret in sorted((self.settings.access_token, self.settings.app_secret), key=len, reverse=True):
            words = words.replace(secret, "***") if secret else words
        return words


def _not_the_attachment(content: bytes, about: dict[str, Any], mime_type: str, came_as: str) -> str:
    """Why what arrived is not what the service holds, by the size and the checksum it gives; "" when it is. Where it gives
    neither, a page in the place of a picture is still told: the network in between may ask for a sign-in of its own."""
    size, checksum = str(about.get("file_size") or ""), str(about.get("sha256") or "").strip()
    if size.isascii() and size.isdigit() and int(size) != len(content):
        return f"the attachment did not arrive whole: {len(content)} of {size} bytes. Fetch it again"
    if checksum:
        found = hashlib.sha256(content)
        if checksum.lower() != found.hexdigest() and checksum != base64.b64encode(found.digest()).decode():
            return "what arrived is not the attachment: its checksum is another than the service gives. Fetch it again"
        return ""
    page = "html" in came_as.lower() or content[:300].lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith((b"<!doctype html", b"<html"))
    if page and "html" not in mime_type.lower() and not size:
        return "what arrived is a web page and not the attachment: the network may ask for a sign-in of its own"
    return ""


def _safe(url: str) -> str:
    """The token goes over https only, or to this machine itself."""
    if why := _unsafe(url):
        raise Refused(why)
    return url


def _unsafe(url: str, plain: bool = False) -> str:
    """Why the token is not sent to this address; "" when it is. ``plain``: it is what other addresses are built on."""
    try:
        parts = urlsplit(url)
        host, _ = parts.hostname, parts.port
    except ValueError:
        return "the service's address cannot be read"
    if not host or not (parts.scheme == "https" or (parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"))):
        return "the service's address has to begin with https://"
    if parts.username is not None or any(c.isspace() or not c.isprintable() for c in url) or (plain and (parts.query or parts.fragment)):
        return "the service's address holds a user name, a space, or a question"
    return ""
