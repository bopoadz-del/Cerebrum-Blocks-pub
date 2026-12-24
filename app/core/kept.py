"""What a block says it keeps, kept in a file.

A block names the attributes that hold its records: ``keeps = ("_jobs", "_rules")``. Around each call the shared base reads
them from one SQLite file, runs the call and writes them back, all in one transaction: the next call knows what this one
saved, also in another process and after a restart, and of two callers at once the second waits for the first. Where the
block's program names no place (``store_path`` in its config, or DATA_DIR), they live in memory and the answer says so.

Only plain values and the block's own small records (dataclasses, enums) are written; anything else is refused by name when
it is saved, never dropped.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib
import json
import os
import sqlite3
import time
from collections import Counter, OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from contextvars import ContextVar
from datetime import date, datetime, timedelta
from datetime import time as clock
from decimal import Decimal
from enum import Enum
from pathlib import Path
from typing import Any, AsyncIterator, Dict, Optional, Tuple
from uuid import UUID

WAIT_SECONDS = 30.0
_TAG = "\u0000kept"
_HELD: ContextVar[Tuple[str, ...]] = ContextVar("cerebrum_kept_files", default=())


class CannotKeep(ValueError):
    """A record could not be kept. The message says which, and why."""


class TryAgain(RuntimeError):
    """Another call held the records too long. Nothing of this call was saved."""


def pack(value: Any) -> Any:
    if value is None or isinstance(value, (bool, str)) or type(value) in (int, float):
        return value
    if isinstance(value, Enum):
        return {_TAG: "enum", "of": _name(type(value)), "is": pack(value.value)}
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return {_TAG: "record", "of": _name(type(value)), "is": {f.name: pack(getattr(value, f.name)) for f in dataclasses.fields(value)}}
    if type(value) is dict and all(isinstance(k, str) for k in value) and _TAG not in value:
        return {k: pack(v) for k, v in value.items()}
    if isinstance(value, defaultdict):
        kind = value.default_factory
        if kind not in _FACTORIES.values() and kind is not None:
            raise CannotKeep(f"a dictionary that makes its own {getattr(kind, '__name__', kind)} cannot be kept")
        return {_TAG: "defaultdict", "makes": next((n for n, f in _FACTORIES.items() if f is kind), None), "is": [[pack(k), pack(v)] for k, v in value.items()]}
    for kind, name in ((Counter, "counter"), (OrderedDict, "ordered"), (dict, "dict")):
        if isinstance(value, kind):
            return {_TAG: name, "is": [[pack(k), pack(v)] for k, v in value.items()]}
    if type(value) is list:
        return [pack(v) for v in value]
    if isinstance(value, deque):
        return {_TAG: "deque", "most": value.maxlen, "is": [pack(v) for v in value]}
    for kind, name in ((tuple, "tuple"), (set, "set"), (frozenset, "frozenset")):
        if type(value) is kind:
            return {_TAG: name, "is": [pack(v) for v in value]}
    if isinstance(value, bytes):
        return {_TAG: "bytes", "is": value.hex()}
    if isinstance(value, timedelta):
        return {_TAG: "timedelta", "is": [value.days, value.seconds, value.microseconds]}
    for kind, name in ((datetime, "datetime"), (date, "date"), (clock, "time")):
        if isinstance(value, kind):
            return {_TAG: name, "is": value.isoformat()}
    if isinstance(value, (Decimal, UUID)):
        return {_TAG: type(value).__name__, "is": str(value)}
    raise CannotKeep(f"{type(value).__name__} is no plain value")


_FACTORIES = {"list": list, "dict": dict, "set": set, "int": int, "float": float, "str": str, "deque": deque}
_READ = {
    "counter": lambda v: Counter({unpack(k): unpack(x) for k, x in v}),
    "ordered": lambda v: OrderedDict((unpack(k), unpack(x)) for k, x in v),
    "dict": lambda v: {unpack(k): unpack(x) for k, x in v},
    "tuple": lambda v: tuple(unpack(x) for x in v),
    "set": lambda v: {unpack(x) for x in v},
    "frozenset": lambda v: frozenset(unpack(x) for x in v),
    "bytes": bytes.fromhex,
    "timedelta": lambda v: timedelta(v[0], v[1], v[2]),
    "datetime": datetime.fromisoformat,
    "date": date.fromisoformat,
    "time": clock.fromisoformat,
    "Decimal": Decimal,
    "UUID": UUID,
}


def unpack(value: Any) -> Any:
    if isinstance(value, list):
        return [unpack(v) for v in value]
    if not isinstance(value, dict):
        return value
    kind = value.get(_TAG)
    if kind is None:
        return {k: unpack(v) for k, v in value.items()}
    if kind == "enum":
        return _type(value["of"], Enum)(unpack(value["is"]))
    if kind == "record":
        cls = _type(value["of"], None)
        out = object.__new__(cls)
        for field in dataclasses.fields(cls):
            if field.name in value["is"]:
                object.__setattr__(out, field.name, unpack(value["is"][field.name]))
            elif field.default is not dataclasses.MISSING:
                object.__setattr__(out, field.name, field.default)
            elif field.default_factory is not dataclasses.MISSING:
                object.__setattr__(out, field.name, field.default_factory())
        return out
    if kind == "defaultdict":
        return defaultdict(_FACTORIES.get(value["makes"]), {unpack(k): unpack(v) for k, v in value["is"]})
    if kind == "deque":
        return deque((unpack(v) for v in value["is"]), value["most"])
    return _READ[kind](value["is"])


def _name(cls: type) -> str:
    return f"{cls.__module__}:{cls.__qualname__}"


def _type(name: str, kind: Optional[type]) -> type:
    """A record's own class. The file is the program's, yet it names only classes that hold records."""
    module, _, path = name.partition(":")
    found: Any = importlib.import_module(module)
    for part in path.split("."):
        found = getattr(found, part)
    if not isinstance(found, type) or not (issubclass(found, kind) if kind else dataclasses.is_dataclass(found)):
        raise CannotKeep(f"{name} is no record")
    return found


def place(block: Any) -> Optional[Path]:
    """The file of this block's records, or None when its program named no place."""
    config = getattr(block, "config", None) or {}
    given = config.get("store_path") if isinstance(config, dict) else None
    if given:
        return Path(str(given))
    folder = os.environ.get("DATA_DIR")
    return Path(folder) / "kept" / f"{block.name}.db" if folder else None


@asynccontextmanager
async def kept(block: Any) -> AsyncIterator[Optional[bool]]:
    """Around one call. Yields True when the records are in a file, False in memory only, None when the block keeps nothing."""
    names: Tuple[str, ...] = tuple(getattr(block, "keeps", ()) or ())
    path = place(block) if names else None
    if path is None:
        yield False if names else None
        return
    key = str(path.resolve())
    if key in _HELD.get():  # the block called itself: the outer call holds the file
        yield True
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(key, timeout=0, isolation_level=None, check_same_thread=False)
    held = _HELD.set((*_HELD.get(), key))
    try:
        until = time.monotonic() + WAIT_SECONDS
        while True:
            try:
                db.execute("BEGIN IMMEDIATE")
                break
            except sqlite3.OperationalError as busy:
                if "locked" not in str(busy) and "busy" not in str(busy):
                    raise CannotKeep(f"the records cannot be opened: {busy}") from busy
                if time.monotonic() > until:
                    raise TryAgain("another call holds these records; nothing of this call was saved: try again") from None
                await asyncio.sleep(0.02)
        db.execute(f"PRAGMA busy_timeout={int(WAIT_SECONDS * 1000)}")  # a caller looking at the lock may hold up the COMMIT for a moment
        db.execute("CREATE TABLE IF NOT EXISTS kept (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        rows: Dict[str, str] = dict(db.execute("SELECT name, value FROM kept"))
        first = block.__dict__.setdefault("_kept_at_first", {name: _pack(block, name) for name in names})
        for name in names:
            _put(block, name, unpack(json.loads(rows.get(name, first[name]))))
        before = {name: _pack(block, name) for name in names}
        yield True
        for name in names:
            now = _pack(block, name)
            if now != before[name] or name not in rows:
                db.execute("INSERT INTO kept VALUES (?,?) ON CONFLICT(name) DO UPDATE SET value=excluded.value", (name, now))
        db.execute("COMMIT")
    except sqlite3.DatabaseError as broken:
        raise CannotKeep(f"the file of the records cannot be used: {broken}") from broken
    finally:
        _HELD.reset(held)
        if db.in_transaction:
            db.execute("ROLLBACK")
        db.close()


def _pack(block: Any, name: str) -> str:
    try:
        return json.dumps(pack(getattr(block, name)), ensure_ascii=False, separators=(",", ":"))
    except CannotKeep as exc:
        raise CannotKeep(f"{block.name} cannot keep {name}: {exc}") from None


def _put(block: Any, name: str, value: Any) -> None:
    """In place where the block's own parts hold the same object."""
    there = getattr(block, name, None)
    if type(there) is type(value) and isinstance(there, dict) and not isinstance(there, defaultdict):
        there.clear()
        there.update(value)
    elif type(there) is list and type(value) is list:
        there[:] = value
    else:
        setattr(block, name, value)
