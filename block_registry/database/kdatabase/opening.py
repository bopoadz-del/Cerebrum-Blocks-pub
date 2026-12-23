"""Open the database from one setting."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.engine import URL, make_url
from sqlalchemy.exc import ArgumentError

from .columns import EXACT, compare_exact
from .errors import DatabaseError, Refused

SETTING = "DATABASE_URL"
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
            return create_engine(url, pool_size=pool_size, max_overflow=pool_size, pool_pre_ping=True, pool_recycle=300,
                                 pool_use_lifo=True, connect_args={"connect_timeout": 10})
        except ImportError as error:
            raise DatabaseError("PostgreSQL needs the package psycopg, and it is not installed") from error
    file = Path(str(url.database))
    if file.is_dir():
        raise Refused(f"{file} is a folder, not a database file")
    try:
        file.parent.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise DatabaseError(f"the folder of the database cannot be made: {error}") from error
    engine = create_engine(url, pool_size=pool_size, max_overflow=pool_size, connect_args={"timeout": 30.0})
    event.listen(engine, "connect", _prepare_sqlite)
    event.listen(engine, "begin", _begin_sqlite)
    return engine


def _prepare_sqlite(connection: Any, _record: Any) -> None:
    connection.isolation_level = None  # the transaction is begun below, not by the driver
    connection.create_collation(EXACT, compare_exact)
    # SQLite's own lower() knows A to Z only: "contains" would miss MÜLLER for "müller", and PostgreSQL finds it
    connection.create_function("lower", 1, _lower, deterministic=True)
    cursor = connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    if cursor.execute("PRAGMA journal_mode").fetchone()[0] != "wal":
        try:
            cursor.execute("PRAGMA journal_mode=WAL")  # readers go on while one writes
        except connection.OperationalError as error:
            if "locked" not in str(error):  # another connection is making the same change
                raise
    cursor.close()


def _lower(value: Any) -> str | None:
    if value is None:
        return None
    return (value.decode("utf-8", "replace") if isinstance(value, bytes) else str(value)).lower()


def _begin_sqlite(connection: Any) -> None:
    # A change takes the write lock at its start, so it waits its turn and never fails half way for having read first.
    connection.exec_driver_sql("BEGIN IMMEDIATE" if connection.get_execution_options().get("immediate") else "BEGIN")
