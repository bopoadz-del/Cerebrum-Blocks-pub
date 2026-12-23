"""One number: the set-up check, what comes in, and what is sent."""

from __future__ import annotations

import hashlib
import hmac
import inspect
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
NAME = re.compile(r"[a-z0-9_]{1,512}")
LANGUAGE = re.compile(r"[a-z]{2,3}(_[A-Za-z]{2,4})?")
#: What an HTTP client calls the failures in which nothing left this machine.
_NOT_REACHED = {"ConnectError", "ConnectTimeout", "PoolTimeout", "UnsupportedProtocol", "InvalidURL", "ConnectionRefusedError"}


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
        self.settings, self._client, self._clock, self._timeout = settings, client, clock, timeout_s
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

    def _need(self, *names: str) -> None:
        if missing := self.missing(*names):
            raise NotSetUp(missing)

    # ---------- what comes in ----------
    def handshake(self, query: Mapping[str, str]) -> str:
        """The answer to the service's check at the set-up: send it back as plain text with status 200."""
        self._need("verify_token")
        if not isinstance(query, Mapping):
            raise Refused("the query of the request is needed, as names and values")
        word, challenge = str(query.get("hub.verify_token") or ""), query.get("hub.challenge")
        if query.get("hub.mode") != "subscribe" or not hmac.compare_digest(word.encode(), self.settings.verify_token.encode()):
            raise NotAuthentic("the set-up check does not carry the word that was agreed")
        if not isinstance(challenge, str) or not challenge:
            raise Refused("the set-up check carries no hub.challenge")
        return challenge

    def receive(self, headers: Mapping[str, str], body: bytes, then: Callable[[Delivery], Any] | None = None) -> Delivery:
        """A delivery of the service, checked and taken apart. A record that came before is only counted.

        ``then`` is called with what is new, before it is marked as seen. When it fails, nothing is marked, and the
        service's next try is new again: so nothing is lost. Answer the service 200 only after this returned.
        """
        self._need("app_secret", "phone_number_id")
        if not isinstance(body, bytes) or not isinstance(headers, Mapping):
            raise Refused("the request's headers and its raw body, as bytes, are needed")
        given = next((v for k, v in headers.items() if str(k).lower() == "x-hub-signature-256"), None)
        ours = "sha256=" + hmac.new(self.settings.app_secret.encode(), body, hashlib.sha256).hexdigest()
        if not isinstance(given, str) or not hmac.compare_digest(given.encode(), ours.encode()):
            raise NotAuthentic("the delivery has no signature" if not given else "the delivery's signature is wrong")
        number, now = self.settings.phone_number_id, self._clock()
        out = take_apart(body, number)
        with self._seen.all_or_nothing():
            self._seen.forget_old(now)
            messages = [m for m in out.messages if self._seen.first_time(number, m.message_id, "message", m.at, now)]
            statuses = [s for s in out.statuses if self._seen.first_time(number, s.message_id, s.status, s.at, now)]
            out.repeated = len(out.messages) + len(out.statuses) - len(messages) - len(statuses)
            out.messages, out.statuses = messages, statuses
            for m in (m for m in messages if m.kind != "system"):  # a notice of the service is no word of the person
                self._seen.wrote(number, m.sender, min(datetime.fromisoformat(m.at).timestamp(), now))
            if then is not None and (messages or statuses or out.unread):
                waiting = then(out)
                if inspect.iscoroutine(waiting):
                    waiting.close()
                    raise Refused("'then' has to be a plain function, not an async one")
        return out

    def message_status(self, message_id: str) -> list[dict[str, str]]:
        """What the service has told about a sent message, oldest first; empty when it has told nothing yet."""
        self._need("phone_number_id")
        if not isinstance(message_id, str) or not message_id.strip():
            raise Refused("the id of a sent message is needed")
        return [{"status": s, "at": at} for s, at in self._seen.statuses(self.settings.phone_number_id, message_id)]

    def media(self, ref: str, limit: int = 100 * 1024 * 1024) -> tuple[bytes, str]:
        """The content of an attachment and its type. The service keeps it for a few weeks only."""
        self._need("access_token", "api_version")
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
        content = self._get(_safe(url)).content
        if len(content) > limit:
            raise Refused(f"the attachment has {len(content)} bytes, more than {limit}")
        return content, str(about.get("mime_type") or "")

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
        self._need("access_token", "phone_number_id", "api_version")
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
        self._need("access_token", "phone_number_id", "api_version")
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
        if not re.fullmatch(r"v\d+\.\d+", self.settings.api_version) or not (path[0].isascii() and path[0].isalnum()):
            raise Refused("WHATSAPP_API_VERSION is like v24.0, and WHATSAPP_PHONE_NUMBER_ID is digits")
        return "/".join((_safe(self.settings.base_url), self.settings.api_version, *path))

    def _http(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client()
        return self._client

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.settings.access_token}"}

    def _get(self, url: str) -> Any:
        try:
            answer = self._http().get(url, headers=self._headers(), timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001 - each HTTP client has its own errors
            raise NotSent(f"the service did not answer ({type(exc).__name__})") from None
        if not 200 <= answer.status_code < 300:
            raise NotSent(self._why(answer))
        return answer

    def _send(self, body: dict[str, Any]) -> str:
        """One request, never repeated: a message sent twice cannot be taken back."""
        url = self._url(self.settings.phone_number_id, "messages")
        whole = {"messaging_product": "whatsapp", "recipient_type": "individual", **body}
        try:
            answer = self._http().post(url, headers=self._headers(), json=whole, timeout=self._timeout)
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
        words = f"the service answered {answer.status_code}" + (f" ({problem(error)})" if error else "")
        return words.replace(self.settings.access_token, "***")


def _safe(url: str) -> str:
    """The token goes over https only, or to this machine itself."""
    try:
        parts = urlsplit(url)
        host = parts.hostname
    except ValueError:
        parts, host = None, None
    if not host or not (parts.scheme == "https" or (parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1"))):
        raise Refused("the service's address has to begin with https://")
    return url.rstrip("/")
