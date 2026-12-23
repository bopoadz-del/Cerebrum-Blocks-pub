"""One entry of the trail: what it must say, and the hash that ties it to the entry before it."""

from __future__ import annotations

import hashlib
import hmac
import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

#: The longest id or name, and the shortest secret.
ID_LENGTH, SECRET_LENGTH = 190, 16
#: How far ahead of this computer's clock the clock that timed an event may be.
CLOCKS_APART = timedelta(minutes=5)
#: For ``when``: it happens now, by the trail's own clock. ``None`` is not that; it is a time that is missing.
NOW: Any = object()
#: What an entry says. All of it is under its hash, with the hash of the entry before.
FIELDS = ("id", "tenant_id", "kind", "principal_id", "action", "happened_at", "created_at", "resource_type", "resource_id",
          "project_id", "category", "status", "details", "waited", "previous_hash")


class Refused(ValueError):
    """The entry or the question is not taken; ``str()`` is the reason."""


class NotSaved(RuntimeError):
    """The entry is in no database and no file. It was written to the process's error output, and the caller decides
    whether what it is about may go on."""


def text(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise Refused(f"{what} is missing" if value is None else f"{what} must be text, not {type(value).__name__}")
    value = value.strip()
    if not value:
        raise Refused(f"{what} is empty")
    if len(value) > ID_LENGTH:
        raise Refused(f"{what} is longer than {ID_LENGTH} characters")
    if not value.isprintable():
        raise Refused(f"{what} holds a character that cannot be shown")
    return value


def moment(value: Any, what: str) -> str:
    """A time with its zone, as UTC in one form, so that times sort as text."""
    if isinstance(value, str) and value.strip():
        try:
            value = datetime.fromisoformat(value.strip())
        except ValueError as exc:
            raise Refused(f"{what} must be a date and time such as 2026-01-31T09:30:00+03:00") from exc
    if not isinstance(value, datetime):
        raise Refused(f"{what} is missing" if value is None or isinstance(value, str) else f"{what} must be a date and time")
    if value.tzinfo is None:
        raise Refused(f"{what} has no time zone")
    try:
        return value.astimezone(UTC).isoformat(timespec="microseconds")
    except OverflowError as exc:
        raise Refused(f"{what} is out of range") from exc


def as_json(value: Any, what: str) -> str:
    """The value as JSON text, when it comes back from that as it was."""
    try:
        kept = json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))
        same = json.loads(kept) == value
    except (TypeError, ValueError, RecursionError) as exc:
        raise Refused(f"{what} cannot be kept as JSON: {exc}") from exc
    if not same:
        raise Refused(f"{what} would not be read back as it is; give lists and text only (an amount of money as text)")
    return kept


def new_entry(
    tenant_id: Any, principal_id: Any, action: Any, when: Any = NOW, *, resource_type: Any = None, resource_id: Any = None,
    project_id: Any = None, category: Any = "system", status: Any = "ok", details: Any = None, kind: str = "log",
) -> dict[str, Any]:
    """Who did what and when, and what more is said of it. Refused when who, what or when is missing."""
    now = datetime.now(UTC)
    entry = {
        "id": uuid.uuid4().hex, "tenant_id": text(tenant_id, "tenant_id (the customer)"), "kind": kind,
        "principal_id": text(principal_id, "principal_id (who)"), "action": text(action, "the action (what)"),
        "happened_at": moment(now if when is NOW else when, "when"), "created_at": moment(now, "the clock"),
        "category": text(category, "category"), "status": text(status, "status"), "waited": 0,
    }
    if entry["happened_at"] > moment(now + CLOCKS_APART, "the clock"):
        raise Refused("when is in the future: that has not happened yet")
    for name, value in (("resource_type", resource_type), ("resource_id", resource_id), ("project_id", project_id)):
        entry[name] = None if value is None else text(value, name)
    if details is not None and not isinstance(details, dict):
        raise Refused("details must be an object")
    entry["details"] = as_json(details or {}, "details")
    return entry


class Hasher:
    """Hashes what is given. With a secret, only one who has it can make a hash that holds."""

    def __init__(self, secret: Any = None) -> None:
        if secret is not None and (not isinstance(secret, str) or len(secret.strip()) < SECRET_LENGTH):
            raise Refused(f"the secret must be text of at least {SECRET_LENGTH} characters")
        self._key = None if secret is None else secret.encode("utf-8")
        self.sealed = secret is not None

    def of(self, value: dict[str, Any]) -> str:
        said = json.dumps(value, sort_keys=True, default=str, separators=(",", ":")).encode("utf-8")
        return (hashlib.sha256(said) if self._key is None else hmac.new(self._key, said, hashlib.sha256)).hexdigest()

    def of_entry(self, entry: dict[str, Any]) -> str:
        return self.of({name: entry.get(name) for name in FIELDS})

    def of_end(self, tenant_id: str, number: int, last_hash: str) -> str:
        return self.of({"tenant_id": tenant_id, "last_number": number, "last_hash": last_hash})


def shown(row: dict[str, Any]) -> dict[str, Any]:
    """An entry as it is given back."""
    entry = {name: row.get(name) for name in ("number", *FIELDS, "hash")}
    entry["waited"] = bool(entry["waited"])
    try:
        entry["details"] = json.loads(entry["details"])
    except (TypeError, ValueError):
        pass  # somebody changed it to what is no JSON; it is shown as it stands, and verify names it
    return entry
