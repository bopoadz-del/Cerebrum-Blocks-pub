"""The tables, and the database they are in. Every time is in whole seconds since 1970, UTC."""

from __future__ import annotations

import os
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

from .errors import BAD_INPUT, AccountsError, Refused

SETTING = "DATABASE_URL"
TABLES = MetaData()
_ID = String(64)

PEOPLE = Table(
    "auth_people", TABLES,
    Column("id", _ID, primary_key=True), Column("customer", String(255), nullable=False), Column("email", String(254), nullable=False),
    Column("name", String(255), nullable=False), Column("role", String(64), nullable=False), Column("password_hash", String(128), nullable=False),
    Column("made_at", BigInteger, nullable=False), Column("confirmed", Boolean, nullable=False), Column("blocked", Boolean, nullable=False),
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
    engine = create_engine(url.set(drivername="sqlite+pysqlite"), connect_args={"timeout": 30.0})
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


@contextmanager
def connected(engine: Engine, writing: bool = False) -> Iterator[Connection]:
    """One transaction: all of it is saved, or nothing when it ends in an error."""
    try:
        with engine.connect() as connection:
            # the database block's own engine reads the same option, so one engine may serve both
            connection.execution_options(immediate=writing)
            with connection.begin():
                yield connection
    except IntegrityError:
        raise
    except DBAPIError as error:
        raise AccountsError(f"the database did not do it: {error.orig}") from error
    except SQLAlchemyError as error:
        raise AccountsError(f"the database did not do it: {error}") from error


def make_tables(engine: Engine) -> None:
    try:
        with connected(engine, writing=True) as connection:
            TABLES.create_all(connection)
    except (AccountsError, IntegrityError):  # another process may be making them at this moment
        with connected(engine) as connection:
            if set(TABLES.tables) - set(inspect(connection).get_table_names()):
                raise
