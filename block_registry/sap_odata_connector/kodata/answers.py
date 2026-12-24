"""The rows out of an answer of either version, without the service's own marks, exact numbers kept exact."""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any

from .errors import ServiceError

_DATE = re.compile(r"/Date\((-?\d+)([+-]\d{1,4})?\)/", re.ASCII)
_NEXT = ("__next", "@odata.nextLink", "@nextLink")


_TOTAL = ("__count", "@odata.count", "@count")


def page(text: str, hide: Callable[[str], str] = str) -> tuple[list[dict[str, Any]], str | None, int | None]:
    """The rows of one page, the link to the next one, and how many rows there are in all where the service says it. ``hide`` takes out of the service's words what may not be shown."""
    try:
        data = json.loads(text, parse_float=Decimal, parse_constant=_no_number)
    except ValueError:
        raise ServiceError("the service's answer is no JSON; it may be a sign-in page") from None
    if isinstance(data, dict) and "error" in data:
        raise ServiceError(f"the service answered: {reason(text, hide)}")
    inner = data.get("d") if isinstance(data, dict) and "d" in data else data
    rows, link, total = inner, None, None
    if isinstance(inner, dict):
        rows, link = inner.get("results", inner.get("value")), next((inner[k] for k in _NEXT if inner.get(k)), None)
        said = next((str(inner[k]).strip() for k in _TOTAL if inner.get(k) is not None), "")
        total = int(said) if re.fullmatch(r"[0-9]{1,18}", said) else None
    if not isinstance(rows, list) or not all(isinstance(r, dict) for r in rows) or not (link is None or isinstance(link, str)):
        raise ServiceError("the service's answer is no list of rows")
    return [clean(r) for r in rows], link, total


def _no_number(word: str) -> None:
    raise ValueError(f"{word} is no JSON")


def reason(text: str, hide: Callable[[str], str] = str) -> str:
    """The service's own words for what went wrong, or nothing. What may not be shown is taken out before they are cut: a
    secret at the cut would show its first part."""
    try:
        message = json.loads(text)["error"]["message"]
    except (ValueError, KeyError, TypeError):
        return ""
    return hide(str(message.get("value", "") if isinstance(message, dict) else message))[:300]


def clean(value: Any) -> Any:
    if isinstance(value, list):
        return [clean(v) for v in value]
    if isinstance(value, dict):
        if any(link and (key == "__next" or key.endswith(("@odata.nextLink", "@nextLink"))) for key, link in value.items()):
            raise ServiceError("the service gave only a part of the rows that stand inside a row, so not every row was read: "
                               "read them from their own entity set instead of with expand")
        if set(value) <= {"results", "__count", "__next"} and isinstance(value.get("results"), list):
            return clean(value["results"])
        return {k: clean(v) for k, v in value.items()
                if k != "__metadata" and "@" not in k and not (isinstance(v, dict) and set(v) == {"__deferred"})}
    if isinstance(value, str) and (found := _DATE.fullmatch(value)):
        return _moment(int(found[1]), found[2]) or value
    return value


def _moment(milliseconds: int, minutes: str | None) -> str | None:
    """Version 2 writes a time as milliseconds since 1970; with minutes behind it, it is a time in that zone."""
    try:
        at = datetime(1970, 1, 1) + timedelta(milliseconds=milliseconds)
        if minutes is not None:
            at = at.replace(tzinfo=UTC).astimezone(timezone(timedelta(minutes=int(minutes))))
    except (OverflowError, ValueError):
        return None
    return at.isoformat()
