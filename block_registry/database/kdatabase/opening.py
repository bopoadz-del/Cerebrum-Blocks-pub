"""Open the database from one setting."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL, Connection, make_url
from sqlalchemy.exc import ArgumentError

from .columns import EXACT, compare_exact, same_case
from .errors import DatabaseError, Refused

SETTING = "DATABASE_URL"
WAIT_S = 30  # how long a change waits for its turn before it is told to try again
_TURN = 0x6B64617461626173  # one lock of PostgreSQL's own, by number: the turn to change this database
FILE_ENDS = (".db", ".sqlite", ".sqlite3")
_SHOW = "give a file such as 'data/app.db', or a PostgreSQL address such as 'postgresql://user:password@host/name'"


def address(setting: str | os.PathLike[str] | None = None) -> URL:
    """The database's address: what is given, else ``DATABASE_URL``, else ``app.db`` in the folder ``DATA_DIR`` names."""
    if setting is None:
        setting = os.environ.get(SETTING, "").strip()
        if not setting:
            folder = os.environ.get("DATA_DIR", "").strip()
            if not folder:
                raise Refused(f"no database is set: {_SHOW}, or set {SETTING}")
            setting = Path(folder) / "app.db"
    if not isinstance(setting, (str, os.PathLike)):
        raise Refused(f"the database setting must be text, not {type(setting).__name__}: {_SHOW}")
    text = os.fspath(setting).strip()
    if not text:
        raise Refused(f"the database setting is empty: {_SHOW}")
    if not text.isprintable():
        raise Refused(f"the database setting holds a character that is not text: {_SHOW}")
    if "://" not in text:
        if not text.lower().endswith(FILE_ENDS):
            raise Refused(f"the database setting names no database: {_SHOW}")
        return URL.create("sqlite+pysqlite", database=text)
    try:
        url = make_url(text)
    except (ArgumentError, ValueError):
        raise Refused(f"the database address cannot be read: {_SHOW}") from None
    kind = url.drivername.partition("+")[0]
    if kind in ("postgres", "postgresql"):
        if not url.database:
            raise Refused(f"the PostgreSQL address names no database: {_SHOW}")
        return url.set(drivername="postgresql+psycopg")  # the one driver this block is written for
    if kind == "sqlite":
        if not url.database or ":memory:" in url.database or url.query.get("mode") == "memory":
            raise Refused("a database in memory is gone at a restart: give a file")
        return url.set(drivername="sqlite+pysqlite")
    raise Refused(f"{kind!r} is not a database this block opens: {_SHOW}")


def open_engine(url: URL, pool_size: int) -> Engine:
    """One pool of connections for the address. Nothing is connected until the first use."""
    if url.get_backend_name() == "postgresql":
        try:
            # READ COMMITTED, whatever the server is set to: a statement that waited for its turn sees what was saved before it
            engine = create_engine(url, pool_size=pool_size, max_overflow=pool_size, pool_pre_ping=True, pool_recycle=300,
                                   pool_use_lifo=True, isolation_level="READ COMMITTED", connect_args={"connect_timeout": 10})
        except ImportError as error:
            raise DatabaseError("PostgreSQL needs the package psycopg, and it is not installed") from error
        event.listen(engine, "connect", _look_at_postgres)
        return engine
    file = Path(str(url.database))
    if file.is_dir():
        raise Refused(f"{file} is a folder, not a database file")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise DatabaseError(f"the folder of the database cannot be made: {error}") from error
    engine = create_engine(url, pool_size=pool_size, max_overflow=pool_size, connect_args={"timeout": float(WAIT_S)})
    event.listen(engine, "connect", _prepare_sqlite)
    event.listen(engine, "begin", _begin_sqlite)
    return engine


def _look_at_postgres(connection: Any, _record: Any) -> None:
    kept_in = connection.info.parameter_status("server_encoding")
    if kept_in != "UTF8":  # it could not hold every text, and SQL_ASCII gives bytes back
        raise DatabaseError(f"the PostgreSQL database keeps its text in {kept_in}: make one with ENCODING 'UTF8'")


def take_turn(connection: Connection, alone: bool) -> None:
    """Wait for the turn to change the database, and hold it to the end of the transaction.

    SQLite lets one writer in at a time. PostgreSQL would let several look at the same rows and each save what it made of
    them; no lock on rows helps when what was looked at is a count, a total or that there is no row. So here one lock is
    asked for before anything is read: ``alone`` waits for every other change, and they wait for it. Changes of one row,
    which hold for themselves, go side by side.
    """
    if connection.dialect.name == "postgresql":
        connection.exec_driver_sql(f"SET LOCAL lock_timeout = '{WAIT_S}s'")
        connection.exec_driver_sql(f"SELECT pg_advisory_xact_lock{'' if alone else '_shared'}({_TURN})")


def goes_on(connection: Connection) -> bool:
    """False when the database gave the whole transaction up. Its end would then say nothing, and save nothing."""
    driver: Any = connection.connection.driver_connection
    return driver.in_transaction if connection.dialect.name == "sqlite" else driver.info.transaction_status.name != "INERROR"


def _prepare_sqlite(connection: Any, _record: Any) -> None:
    connection.isolation_level = None  # the transaction is begun below, not by the driver
    connection.create_collation(EXACT, compare_exact)
    # SQLite's own lower() knows A to Z only
    connection.create_function("lower", 1, _lower, deterministic=True)
    connection.create_function("same_case", 1, lambda v: None if v is None else same_case(_text(v)), deterministic=True)
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    if cursor.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        try:
            cursor.execute("PRAGMA journal_mode=WAL")  # readers go on while one writes
        except connection.OperationalError as error:
            if "locked" not in str(error):  # another connection is making the same change
                raise
    cursor.close()


def _text(value: Any) -> str:
    return value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)


def _lower(value: Any) -> str | None:
    return None if value is None else _text(value).lower()


def _begin_sqlite(connection: Any) -> None:
    # A change takes the write lock at its start, so it waits its turn and never fails half way for having read first.
    connection.exec_driver_sql("BEGIN IMMEDIATE" if connection.get_execution_options().get("immediate") else "BEGIN")
