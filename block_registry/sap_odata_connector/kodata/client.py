"""Reads entity sets, page after page. It has no way to write: the only request it makes is GET."""

from __future__ import annotations

import base64
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import urlsplit

from .answers import page, reason
from .errors import Refused, ServiceError
from .query import options, path, spoken

BUSY = (429, 503)
LONGEST_WAIT_S = 60.0
_SAID = {401: "the service did not accept the sign-in", 403: "the user may not read this", 404: "there is no such service or entity",
         429: "the service is still busy after every try", 503: "the service is still busy after every try"}


@dataclass
class Answer:
    rows: list[dict[str, Any]]
    pages: int
    may_be_more: bool  # as many rows as ``top`` allows came back, so the service may hold more


class OData:
    """One host. ``token`` is a bearer token or a function that gives a fresh one. ``client`` is an ``httpx.Client`` or one
    with the same ``get``."""

    def __init__(self, base_url: str, *, username: str = "", password: str = "", token: str | Callable[[], str] = "", version: str = "",
                 sap_client: str = "", client: Any = None, timeout_s: float = 30, attempts: int = 4, wait_s: float = 1,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.base_url = _safe(base_url)
        if bool(token) == bool(username and password) or (token and (username or password)):
            raise Refused("give either a user name and a password, or a token")
        if isinstance(token, str) and not (token.isascii() and token.isprintable()):
            raise Refused("the token holds a character that no token has")
        if ":" in username:
            raise Refused("a user name for this sign-in holds no colon")
        if sap_client and not (isinstance(sap_client, str) and len(sap_client) == 3 and sap_client.isascii() and sap_client.isdigit()):
            raise Refused(f"the SAP client is three digits, not {sap_client!r}")
        if not isinstance(attempts, int) or attempts < 1 or not timeout_s > 0:
            raise Refused("attempts is a number from 1, and timeout_s is above 0")
        self._user, self._password, self._token, self._sent = username, password, token, ""
        self._version, self._sap_client, self._client = spoken(version), sap_client, client
        self._timeout, self._attempts, self._wait, self._sleep = timeout_s, attempts, wait_s, sleep

    def read(self, service: str, entity: str, *, select: Any = None, where: Any = None, order: Any = None, top: int | None = None,
             expand: Any = None, version: str = "", max_rows: int = 100_000) -> Answer:
        """The rows of an entity set, all of them when no ``top`` is given. More than ``max_rows`` is refused, never cut."""
        if not isinstance(max_rows, int) or isinstance(max_rows, bool) or max_rows < 1:
            raise Refused(f"max_rows is a number from 1, not {max_rows!r}")
        address, query = self.question(service, entity, select=select, where=where, order=order, top=top, expand=expand, version=version)
        rows: list[dict[str, Any]] = []
        asked: set[str] = set()
        total: int | None = None
        while True:
            asked.add(query)
            more, link, said = page(self._get(f"{address}?{query}" if query else address), self._hide)
            rows += more
            total = total if said is None else said
            if top is not None and len(rows) >= top:
                return Answer(rows[:top], len(asked), True)
            if len(rows) > max_rows:
                raise Refused(f"there are more than {max_rows} rows: narrow it with where, give a top, or raise max_rows")
            if link is None:
                if total is not None and total > len(rows):
                    raise ServiceError(f"the service says that there are {total} rows, gave {len(rows)} and no link to more, so not every row was read")
                return Answer(rows, len(asked), False)
            query = self._next(link, entity)
            if query in asked:
                raise ServiceError("the service's pages go round in a circle, so not every row was read")

    def question(self, service: str, entity: str, *, select: Any = None, where: Any = None, order: Any = None, top: int | None = None,
                 expand: Any = None, version: str = "") -> tuple[str, str]:
        """The address and the question as they would be sent. Nothing is asked."""
        return f"{self.base_url}/{path(service, entity)}", options(spoken(version) or self._version, select, where, order, top, expand)

    @staticmethod
    def _next(link: str, entity: str) -> str:
        """The question for the next page. Only the question is taken from the link: behind a gateway SAP names its inner
        host there, and the sign-in never goes to a host that an answer names."""
        parts = urlsplit(link)
        if not parts.query or parts.path.rstrip("/").rsplit("/", 1)[-1] not in ("", entity):
            raise ServiceError("the service's link to the next page is of something else, so not every row was read")
        return parts.query

    def _headers(self) -> dict[str, str]:
        if self._token:
            sign_in = f"Bearer {self._token() if callable(self._token) else self._token}"
        else:
            sign_in = "Basic " + base64.b64encode(f"{self._user}:{self._password}".encode()).decode()
        self._sent = sign_in.partition(" ")[2]  # what a function gave as the token, or the user and password as they go out
        return {"Accept": "application/json", "Authorization": sign_in, **({"sap-client": self._sap_client} if self._sap_client else {})}

    def _http(self) -> Any:
        if self._client is None:
            import httpx

            self._client = httpx.Client()
        return self._client

    def _get(self, url: str) -> str:
        """One page. While the service says it is busy it is asked again, as late as it wishes, and longer each time."""
        for tried in range(1, self._attempts + 1):
            answer = self._once(url)
            if answer.status_code not in BUSY or tried == self._attempts:
                break
            wished = _retry_after(answer.headers.get("retry-after"))
            wait = self._wait * 2 ** (tried - 1) if wished is None else wished
            if wait > LONGEST_WAIT_S:
                raise ServiceError(f"the service is busy ({answer.status_code}) and asks to wait {wait:.0f} seconds", answer.status_code)
            self._sleep(wait)
        code = answer.status_code
        if 200 <= code < 300:
            return answer.text
        other = "the service sent the request elsewhere, perhaps to a sign-in page" if 300 <= code < 400 else "the service did not answer the question"
        own = reason(answer.text, self._hide)
        raise ServiceError(f"{_SAID.get(code, other)} ({code})" + (f": {own}" if own else ""), code)

    def _once(self, url: str) -> Any:
        try:
            return self._http().get(url, headers=self._headers(), timeout=self._timeout)
        except Exception as exc:  # noqa: BLE001 - each HTTP client has its own errors
            slow = "Timeout" in type(exc).__name__
            raise ServiceError(f"the service did not answer within {self._timeout:g} seconds" if slow
                               else f"the service could not be reached ({type(exc).__name__})") from None

    def _hide(self, words: str) -> str:
        for secret in sorted((s for s in (self._password, self._token, self._sent) if isinstance(s, str) and s), key=len, reverse=True):
            words = words.replace(secret, "***")
        return words


def _retry_after(given: str | None) -> float | None:
    """Seconds, or a date: the standard allows both."""
    if not given:
        return None
    if given.strip().isascii() and given.strip().isdigit():
        return float(given)
    try:
        return max(0.0, (parsedate_to_datetime(given) - datetime.now(UTC)).total_seconds())
    except (ValueError, TypeError):
        return None


def _safe(url: Any) -> str:
    """The sign-in goes over https only, or to this machine itself."""
    try:
        parts = urlsplit(url if isinstance(url, str) else "")
        host, _ = parts.hostname, parts.port
    except ValueError:
        parts, host = urlsplit(""), None
    local = parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")
    if not host or not (parts.scheme == "https" or local) or parts.username or parts.query or parts.fragment:
        raise Refused("the address of the service is https:// and a host, without a user name or a question in it")
    return url.rstrip("/")
