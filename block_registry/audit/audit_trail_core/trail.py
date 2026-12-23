"""The trail in a database: one chain for each customer, written by any number of processes.

An entry is never changed and never deleted. ``verify`` finds what somebody changed, removed, inserted or cut off behind
the trail's back. Without a secret it cannot find what a person did who can write to the database and works out every
later hash again; with a ``secret`` kept outside the database it can. A number and hash kept elsewhere (every
``record`` gives them) also show a database that was put back to an older copy of itself.
"""

from __future__ import annotations

import json
import logging
import os
import time
from collections.abc import Iterator
from importlib.util import find_spec
from pathlib import Path
from typing import Any

from sqlalchemy import (
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    create_engine,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects import mysql
from sqlalchemy.engine import Engine, make_url
from sqlalchemy.exc import (
    ArgumentError,
    IntegrityError,
    OperationalError,
    SQLAlchemyError,
)
from sqlalchemy.pool import NullPool

from .chain import START, Walk
from .entry import (
    ID_LENGTH,
    NOW,
    Hasher,
    NotSaved,
    Refused,
    as_json,
    moment,
    new_entry,
    shown,
    text,
)
from .waiting import Waiting

log = logging.getLogger(__name__)
#: The kinds of entries a caller makes. "damage" is the trail's own: it says that something was found changed.
LOG, EVIDENCE, DAMAGE = "log", "evidence", "damage"
#: How often, and for how many seconds, a write is tried when another writer is in the way.
TRIES, PATIENCE = 20, 30
#: The most entries one page gives.
MOST = 1000
#: What a walk alone cannot find, said with every answer it holds for.
NO_RECEIPT = ("a chain that was taken away whole and begun again, or put back to an older copy: give known, the number and hash "
              "of an entry kept somewhere else")
NO_SECRET = ("a chain whose hashes were all worked out again by somebody who can write to the database: use a secret kept outside "
             "it, from the first entry on")


def _word(length: int = ID_LENGTH) -> Any:
    # MySQL compares text without regard to case unless told; "Acme" and "acme" are two customers
    exact = mysql.VARCHAR(length, collation="utf8mb4_bin")
    return String(length).with_variant(exact, "mysql", "mariadb")


metadata = MetaData()
entries = Table(
    "audit_trail_entries", metadata,
    Column("tenant_id", _word(), primary_key=True),
    Column("number", Integer, primary_key=True, autoincrement=False),
    Column("id", _word(64), nullable=False, index=True),
    Column("kind", _word(20), nullable=False),
    Column("principal_id", _word(), nullable=False),
    Column("action", _word(), nullable=False),
    Column("happened_at", _word(40), nullable=False),
    Column("created_at", _word(40), nullable=False),
    Column("resource_type", _word()),
    Column("resource_id", _word()),
    Column("project_id", _word()),
    Column("category", _word(), nullable=False),
    Column("status", _word(), nullable=False),
    Column("details", Text().with_variant(mysql.LONGTEXT(), "mysql", "mariadb"), nullable=False),
    Column("waited", Integer, nullable=False),
    Column("previous_hash", _word(64), nullable=False),
    Column("hash", _word(64), nullable=False),
)
#: Where each customer's chain ends. It is what shows that the last entries were cut off.
ends = Table(
    "audit_trail_ends", metadata,
    Column("tenant_id", _word(), primary_key=True),
    Column("last_number", Integer, nullable=False),
    Column("last_hash", _word(64), nullable=False),
    Column("seal", _word(64), nullable=False),
)


def _engine(database: Any) -> tuple[Engine, Path | None]:
    """The product's own engine as it is, or a new one for a database URL; and the folder of an SQLite file."""
    if isinstance(database, Engine):
        engine = database
    elif hasattr(database, "sync_engine"):
        raise Refused("this needs an ordinary SQLAlchemy engine, not an async one")
    elif not isinstance(database, str) or not database.strip():
        raise Refused("needs a database URL, or an SQLAlchemy engine")
    else:
        try:
            url = make_url(database.strip())
            if url.drivername in ("postgres", "postgresql"):
                # which driver SQLAlchemy takes for this differs from one version to the next, so it is said here
                old = find_spec("psycopg") is None and find_spec("psycopg2") is not None
                url = url.set(drivername="postgresql+psycopg2" if old else "postgresql+psycopg")
            lite = url.get_backend_name() == "sqlite"
            place = url.database or ""
            if lite and (place in ("", ":memory:") or place.startswith("file::memory:") or url.query.get("mode") == "memory"):
                raise Refused("a database in memory keeps nothing after a restart; name a file or a server")
            engine = create_engine(url, poolclass=NullPool, connect_args={"timeout": PATIENCE}) if lite else create_engine(url)
        except ArgumentError as exc:
            # the text given is not shown: it may hold a password
            raise Refused("that is not a database URL SQLAlchemy knows") from exc
        except ImportError as exc:
            raise Refused(f"the driver for that database is not installed: {exc.name or exc}") from exc
    if engine.dialect.is_async:
        raise Refused("this needs an ordinary database driver, not an async one")
    place = engine.url.database if engine.dialect.name == "sqlite" else None
    return engine, Path(place).parent if place and place != ":memory:" and not place.startswith("file:") else None


class Trail:
    """Records who did what and when, for each customer, and finds what was changed since."""

    def __init__(self, database: Any, folder: str | Path | None = None, secret: str | None = None) -> None:
        """``folder`` is where entries wait when the database does not take them. It is ``audit_waiting`` beside an
        SQLite file; with a database server, name one. ``secret``: from the first entry on, and always the same."""
        self.engine, beside = _engine(database)
        self.hasher = Hasher(secret)
        if folder is not None and not str(folder).strip():
            raise Refused("the folder is empty")
        self.folder = Path(folder) if folder is not None else beside and beside / "audit_waiting"
        self._beside, self._ready = beside, False

    # ---------- write ----------
    def record(
        self, tenant_id: str, principal_id: str, action: str, when: Any = NOW, *, resource_type: str | None = None,
        resource_id: str | None = None, project_id: str | None = None, category: str = "system", status: str = "ok",
        details: dict[str, Any] | None = None, kind: str = LOG,
    ) -> dict[str, Any]:
        """Keep that ``principal_id`` did ``action``. ``when`` is now, or a time with its zone. The answer is the entry
        with its ``number`` and ``hash``, and ``saved_in``: ``database``, or ``file`` while the database is away.
        ``NotSaved`` is raised when neither took it."""
        if kind not in (LOG, EVIDENCE):
            raise Refused(f"kind must be {LOG!r} or {EVIDENCE!r}")
        entry = new_entry(tenant_id, principal_id, action, when, resource_type=resource_type, resource_id=resource_id,
                          project_id=project_id, category=category, status=status, details=details, kind=kind)
        try:
            self._take_in(entry["tenant_id"])
            return {**shown(self._append(entry["tenant_id"], [entry])[0]), "saved_in": "database"}
        except SQLAlchemyError as exc:
            self._ready = False
            log.warning("the audit database did not take an entry; it waits in a file", exc_info=True)
            why = f"the database did not take it ({type(exc).__name__})"
        try:
            if self.folder is None:
                raise OSError("no folder was named for entries to wait in")
            Waiting(self.folder, entry["tenant_id"], self.hasher).add(entry)
        except OSError as exc:
            # unbuffered, and past any logging queue that drops lines
            os.write(2, f"AUDIT_UNWRITTEN {json.dumps(entry)}\n".encode())
            raise NotSaved(f"{why}, and neither did a file ({exc}); it was written to the error output") from exc
        return {**shown({**entry, "waited": 1}), "saved_in": "file"}

    def _tables(self) -> None:
        if self._ready:
            return
        if self._beside:
            try:
                self._beside.mkdir(parents=True, exist_ok=True)
            except OSError:
                pass  # the database says it better
        try:
            metadata.create_all(self.engine)
        except SQLAlchemyError:
            metadata.create_all(self.engine)  # another process was making the same tables; now they are there
        self._ready = True

    def _append(self, tenant_id: str, new: list[dict[str, Any]], damage: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        self._tables()
        until = time.monotonic() + PATIENCE
        with self.engine.connect() as db:
            for left in reversed(range(TRIES)):
                try:
                    with db.begin():
                        return self._write(db, tenant_id, new, damage)
                except (IntegrityError, OperationalError):
                    if not left or time.monotonic() > until:
                        raise
                    time.sleep(0.01)
        raise AssertionError("unreachable")

    def _write(self, db: Any, tenant_id: str, new: list[dict[str, Any]], damage: dict[str, Any] | None) -> list[dict[str, Any]]:
        """Inside one transaction. The first thing it does is write to the customer's end, so writers follow each other."""
        mine = ends.c.tenant_id == tenant_id
        if not db.execute(update(ends).where(mine).values(last_number=ends.c.last_number)).rowcount:
            db.execute(insert(ends).values(tenant_id=tenant_id, last_number=0, last_hash=START, seal=""))
        end = db.execute(select(ends).where(mine)).mappings().one()
        number, previous = end["last_number"], end["last_hash"]
        stand = entries.c.tenant_id == tenant_id
        highest = db.scalar(select(func.max(entries.c.number)).where(stand)) or 0
        if type(highest) is not int:
            # SQLite lets somebody put a text where a number stands; that must not keep new entries out
            highest = max((n for n in db.scalars(select(entries.c.number).where(stand)) if type(n) is int), default=0)
        found = []
        if end["seal"] == "" and number == 0:
            if highest:
                found = ["the record of where the chain ends was removed, so entries may be cut off"]
                previous = db.scalar(select(entries.c.hash).where(stand, entries.c.number == highest))
        elif self.hasher.of_end(tenant_id, number, previous) != end["seal"]:
            # sealing it again without a word would hide what was done
            found = [f"the record of where the chain ends was changed: it says entry {str(number)[:40]}"]
            number = number if type(number) is int else 0
        if damage:
            found += damage["found"]
        number = max(number, highest)
        if found:
            said = as_json({**(damage or {}), "found": found}, "details")
            new = [*new, {**new_entry(tenant_id, "audit trail", "damage found", kind=DAMAGE), "details": said}]
        ids = [entry["id"] for entry in new if entry["waited"]]
        there = set(db.scalars(select(entries.c.id).where(stand, entries.c.id.in_(ids)))) if ids else set()
        kept = []
        for entry in new:
            if entry["id"] in there:
                continue  # it went in before, and the computer stopped before its file was cleared
            number += 1
            row = {**entry, "number": number, "previous_hash": previous}
            row["hash"] = previous = self.hasher.of_entry(row)
            db.execute(insert(entries).values(**row))
            kept.append(row)
        seal = self.hasher.of_end(tenant_id, number, previous)
        db.execute(update(ends).where(mine).values(last_number=number, last_hash=previous, seal=seal))
        return kept

    def _take_in(self, tenant_id: str) -> None:
        """Put the entries that waited in the file into the database, in their order."""
        if self.folder is None:
            return
        waiting = Waiting(self.folder, tenant_id, self.hasher)
        if not waiting.any():
            return
        try:
            with waiting.taken() as (rows, damage):
                self._append(tenant_id, rows, damage)
        except OSError:
            log.warning("the file of waiting audit entries cannot be read", exc_info=True)

    # ---------- read ----------
    def _wanted(self, tenant_id: Any, since: Any, until: Any, **exactly: Any) -> list[Any]:
        where = [entries.c.tenant_id == text(tenant_id, "tenant_id (the customer)")]
        where += [entries.c[name] == text(value, name) for name, value in exactly.items() if value is not None]
        first, last = (None if t is None else moment(t, what) for t, what in ((since, "since"), (until, "until")))
        if first and last and first > last:
            raise Refused("since is later than until")
        if first:
            where.append(entries.c.happened_at >= first)
        if last:
            where.append(entries.c.happened_at <= last)
        return where

    def read(
        self, tenant_id: str, *, principal_id: str | None = None, resource_type: str | None = None, resource_id: str | None = None,
        project_id: str | None = None, action: str | None = None, category: str | None = None, kind: str | None = None,
        since: Any = None, until: Any = None, before: int | None = None, limit: int | None = 100,
    ) -> dict[str, Any]:
        """One customer's entries, the newest first: by person, record, action or time, both ends included. ``total``
        says how many there are; ``before`` an entry's number gives the next page. ``limit`` None gives all of them."""
        where = self._wanted(tenant_id, since, until, principal_id=principal_id, resource_type=resource_type,
                             resource_id=resource_id, project_id=project_id, action=action, category=category, kind=kind)
        for name, value, most in (("limit", limit, MOST), ("before", before, 2**31 - 1)):
            if value is not None and (type(value) is not int or not 1 <= value <= most):
                raise Refused(f"{name} must be a whole number from 1 to {most}")
        self._tables()
        self._take_in(tenant_id.strip())
        page = select(entries).where(*where).order_by(entries.c.number.desc()).limit(limit)
        with self.engine.connect() as db:
            total = db.scalar(select(func.count()).select_from(entries).where(*where))
            rows = db.execute(page if before is None else page.where(entries.c.number < before)).mappings()
            found = [shown(dict(row)) for row in rows]
        return {"events": found, "count": len(found), "total": total}

    def counts(self, tenant_id: str) -> dict[str, int]:
        """How many entries of each kind this customer has."""
        where = self._wanted(tenant_id, None, None)
        self._tables()
        self._take_in(tenant_id.strip())
        with self.engine.connect() as db:
            found = dict(db.execute(select(entries.c.kind, func.count()).where(*where).group_by(entries.c.kind)).all())
        return {kind: found.get(kind, 0) for kind in (LOG, EVIDENCE, DAMAGE)}

    # ---------- the proof ----------
    def verify(self, tenant_id: str, known: dict[str, Any] | None = None) -> dict[str, Any]:
        """Walk this customer's whole chain and name each entry that was changed, removed, inserted or cut off.
        ``known`` is the ``number`` and ``hash`` of an entry as ``record`` gave them, kept somewhere else."""
        tenant_id = text(tenant_id, "tenant_id (the customer)")
        if known is not None and not (isinstance(known, dict) and type(known.get("number")) is int and isinstance(known.get("hash"), str)):
            raise Refused("known must be an object with the number and the hash of an entry")
        self._tables()
        self._take_in(tenant_id)
        walk, damage = Walk(self.hasher), []
        with self.engine.connect() as db:
            end = self._end(db, tenant_id)
            last = end["last_number"] if end is not None and type(end["last_number"]) is int else None
            for row in self._rows(db, tenant_id, upto=last):
                walk.add([row])
                if row["kind"] == DAMAGE:
                    damage.append(row)
            if end is None:
                end = self._end(db, tenant_id) if walk.walked else None  # the first entry may have come in between
            elif last is not None:
                # read before the end is read again, so an entry past that is not one that came in since
                later = list(self._rows(db, tenant_id, after=last))
                now = self._end(db, tenant_id) or end
                ends_at = now["last_number"] if type(now["last_number"]) is int else last
                walk.add(row for row in later if type(row["number"]) is not int or row["number"] > ends_at)
            walk.close(tenant_id, end)
        if known is not None:
            walk.holds(known["number"], known["hash"])
        elif not walk.walked and not walk.faults:
            raise Refused("nothing is recorded for this customer, so there is nothing to verify")
        for row in damage:
            details = shown(row)["details"]
            for error in details.get("found", []) if isinstance(details, dict) else []:
                walk.fault(row["id"], row["number"], f"found when entry {row['number']} was recorded: {error}")
        last = {"number": walk.walked[-1][1], "hash": walk.walked[-1][2]} if walk.walked else None
        return {"verified": not walk.faults, "records_walked": len(walk.walked), "violations": walk.faults, "last": last,
                "not_seen": [*(() if known is not None else (NO_RECEIPT,)), *(() if self.hasher.sealed else (NO_SECRET,))]}

    @staticmethod
    def _end(db: Any, tenant_id: str) -> dict[str, Any] | None:
        found = db.execute(select(ends).where(ends.c.tenant_id == tenant_id)).mappings().first()
        return None if found is None else dict(found)

    @staticmethod
    def _rows(db: Any, tenant_id: str, upto: int | None = None, after: int | None = None) -> Iterator[dict[str, Any]]:
        wanted = select(entries).where(entries.c.tenant_id == tenant_id).order_by(entries.c.number)
        if upto is not None:
            wanted = wanted.where(entries.c.number <= upto)
        if after is not None:
            wanted = wanted.where(entries.c.number > after)
        for row in db.execute(wanted.execution_options(yield_per=500)).mappings():
            yield dict(row)
