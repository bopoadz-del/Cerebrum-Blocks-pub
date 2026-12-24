"""The tables, and the database they are in. Every time is in whole seconds since 1970, UTC."""

from __future__ import annotations

import os
import sqlite3
import threading
import weakref
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Engine,
    ForeignKey,
    MetaData,
    String,
    Table,
    UniqueConstraint,
    create_engine,
    event,
    inspect,
)
from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.exc import ArgumentError, DBAPIError, IntegrityError, SQLAlchemyError
from sqlalchemy.exc import TimeoutError as PoolTimeout

from .errors import BAD_INPUT, AccountsError, Refused, TryAgain

SETTING = "DATABASE_URL"
WAIT_S = 30  # how long a change waits for another one before it is told to try again
TABLES = MetaData()
_ID = String(64)

PEOPLE = Table(
    "auth_people", TABLES,
    Column("id", _ID, primary_key=True), Column("customer", String(255), nullable=False), Column("email", String(254), nullable=False),
    Column("name", String(255), nullable=False), Column("role", String(64), nullable=False), Column("password_hash", String(128), nullable=False),
    Column("made_at", BigInteger, nullable=False), Column("confirmed", Boolean, nullable=False), Column("blocked", Boolean, nullable=False),
    # both encrypted, by secrets_and_codes.locked_up
    Column("totp_secret", String(64)), Column("totp_waiting", String(64)), Column("totp_step", BigInteger, nullable=False),
    UniqueConstraint("customer", "email", name="auth_people_email"),
)
SESSIONS = Table(
    "auth_sessions", TABLES,
    Column("id", _ID, primary_key=True), Column("person", _ID, ForeignKey("auth_people.id"), nullable=False, index=True),
    Column("device", String(255), nullable=False), Column("made_at", BigInteger, nullable=False), Column("used_at", BigInteger, nullable=False),
    Column("ends_at", BigInteger, nullable=False), Column("ended", String(64)),
)
REFRESH = Table(
    "auth_refresh", TABLES,
    Column("digest", _ID, primary_key=True), Column("session", _ID, ForeignKey("auth_sessions.id"), nullable=False, index=True),
    Column("ends_at", BigInteger, nullable=False), Column("used", Boolean, nullable=False),
)
LINKS = Table(
    "auth_links", TABLES,
    Column("digest", _ID, primary_key=True), Column("person", _ID, ForeignKey("auth_people.id"), nullable=False, index=True),
    Column("purpose", String(32), nullable=False), Column("ends_at", BigInteger, nullable=False),
)
TRIES = Table(
    "auth_tries", TABLES,
    Column("who", _ID, primary_key=True), Column("wrong", BigInteger, nullable=False), Column("last_at", BigInteger, nullable=False),
    Column("wait_until", BigInteger, nullable=False),
)


def open_engine(setting: Any = None) -> Engine:
    """An engine for a SQLite file or a PostgreSQL address; without one, ``DATABASE_URL``."""
    show = "give a file such as 'data/app.db' or a PostgreSQL address"
    if setting is None:
        setting = os.environ.get(SETTING) or None
        if setting is None:
            raise Refused(BAD_INPUT, f"no database is set for the accounts: {show}, or set {SETTING}")
    if not isinstance(setting, (str, os.PathLike)) or not os.fspath(setting).strip():
        raise Refused(BAD_INPUT, f"the database setting is not text, or is empty: {show}")
    text = os.fspath(setting).strip()
    if not text.isprintable():
        raise Refused(BAD_INPUT, f"the database setting holds a character that is not text: {show}")
    try:
        url = make_url(text) if "://" in text else URL.create("sqlite", database=text)
    except (ArgumentError, ValueError):
        raise Refused(BAD_INPUT, f"the database address cannot be read: {show}") from None
    kind = url.drivername.partition("+")[0]
    if kind in ("postgres", "postgresql") and url.database:
        try:
            return create_engine(url.set(drivername="postgresql+psycopg"), pool_pre_ping=True, pool_recycle=300, connect_args={"connect_timeout": 10})
        except ImportError as error:
            raise AccountsError("PostgreSQL needs the package psycopg, and it is not installed") from error
    file = url.database or ""
    if kind != "sqlite" or ":memory:" in file or url.query.get("mode") == "memory" or not ("://" in text or file.lower().endswith((".db", ".sqlite", ".sqlite3"))) or not file:
        raise Refused(BAD_INPUT, f"the database setting names no database that is kept: {show}")
    try:
        Path(file).parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise AccountsError(f"the folder of the database cannot be made: {error}") from error
    engine = create_engine(url.set(drivername="sqlite+pysqlite"), connect_args={"timeout": float(WAIT_S)})
    event.listen(engine, "connect", _prepare_sqlite)
    event.listen(engine, "begin", _begin_sqlite)
    return engine


def _prepare_sqlite(connection: Any, _record: Any) -> None:
    connection.isolation_level = None  # the transaction is begun below, not by the driver
    connection.execute("PRAGMA foreign_keys=ON")
    if connection.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        try:
            connection.execute("PRAGMA journal_mode=WAL")
        except connection.OperationalError as error:
            if "locked" not in str(error):  # another connection is making the same change
                raise


def _begin_sqlite(connection: Any) -> None:
    connection.exec_driver_sql("BEGIN IMMEDIATE" if connection.get_execution_options().get("immediate") else "BEGIN")


#: PostgreSQL's codes for a change that crossed another one: no turn within the wait, a deadlock, no order of the two.
_CROSSED = {"55P03", "40P01", "40001"}
_begun = threading.local()  # the connection on which this thread last began a change, its own block's or another's


def _note_begun(connection: Connection) -> None:
    if connection.get_execution_options().get("immediate"):
        _begun.last = weakref.ref(connection)


def _inside_a_change(engine: Engine) -> bool:
    last = getattr(_begun, "last", None)
    other = None if last is None else last()
    return other is not None and not other.closed and other.in_transaction() and other.engine.pool is engine.pool


@contextmanager
def connected(engine: Engine, writing: bool = False) -> Iterator[Connection]:
    """One transaction: all of it is saved, or nothing when it ends in an error."""
    kind = engine.dialect.name
    if writing and kind == "sqlite" and _inside_a_change(engine):  # it would wait for itself
        raise Refused(BAD_INPUT, "a transaction is open on this database in this thread, and SQLite takes one change at a time: "
                                 "call this before it begins, or after it ends")
    try:
        with engine.connect() as connection:
            # the database block's own engine reads the same option, so one engine may serve both
            connection.execution_options(immediate=writing)
            if kind == "postgresql":  # whatever the engine is set to: who waited for a row then sees it as it was left
                connection.execution_options(isolation_level="READ COMMITTED")
            with connection.begin():
                if writing and kind == "postgresql":
                    connection.exec_driver_sql(f"SET LOCAL lock_timeout = '{WAIT_S}s'")
                elif writing and kind == "sqlite" and not connection.connection.driver_connection.in_transaction:
                    connection.exec_driver_sql("BEGIN IMMEDIATE")  # the product's own engine leaves it to the driver
                yield connection
    except IntegrityError:
        raise
    except PoolTimeout as error:
        raise TryAgain("every connection is in use; nothing was saved: try again") from error
    except DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) in _CROSSED or isinstance(error.orig, sqlite3.Error) and "locked" in str(error.orig):
            raise TryAgain("another change was in the way; nothing of this one was saved: try again") from error
        # only the first line: below it PostgreSQL puts its process numbers and the statement
        raise AccountsError(f"the database did not do it: {(str(error.orig).splitlines() or ['no reason was given'])[0]}") from error
    except SQLAlchemyError as error:
        raise AccountsError(f"the database did not do it: {error}") from error


def make_tables(engine: Engine) -> None:
    if engine.dialect.name == "sqlite" and not event.contains(engine, "begin", _note_begun):
        event.listen(engine, "begin", _note_begun)  # to know when the database block's transaction() is open in this thread
    try:
        with connected(engine, writing=True) as connection:
            TABLES.create_all(connection)
    except (AccountsError, IntegrityError):  # another process may be making them at this moment
        with connected(engine) as connection:
            if set(TABLES.tables) - set(inspect(connection).get_table_names()):
                raise
