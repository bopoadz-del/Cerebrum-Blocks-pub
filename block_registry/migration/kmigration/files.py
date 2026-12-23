"""The database's file: opened, copied, checked and put back."""

from __future__ import annotations

import os
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .errors import MigrationError, Refused

_MARK = b"SQLite format 3\x00"


def database_path(given: object) -> Path:
    """A file, or an address that begins with ``sqlite:///``."""
    text = str(given) if isinstance(given, (str, Path)) else ""
    text = text.strip().removeprefix("sqlite:///")
    if not text or text == ":memory:" or "://" in text:
        raise Refused(f"the database is the path of a SQLite file, not {given!r}")
    path = Path(text)
    if path.is_dir() or not path.parent.is_dir():
        raise Refused(f"{path} is a folder, or its folder is not there")
    if path.is_file() and path.stat().st_size:
        with path.open("rb") as file:
            if file.read(16) != _MARK:
                raise Refused(f"{path} is no SQLite database")
    return path


def connect(path: Path | str, timeout_s: float) -> sqlite3.Connection:
    return sqlite3.connect(str(path), timeout=timeout_s, isolation_level=None)


def row_counts(connection: sqlite3.Connection) -> dict[str, int]:
    names = [n for (n,) in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite\\_%' ESCAPE '\\' ORDER BY name")]
    return {name: connection.execute('SELECT count(*) FROM "{}"'.format(name.replace('"', '""'))).fetchone()[0] for name in names}


def check(path: Path) -> dict[str, int]:
    """The rows of each table of a copy, after SQLite has checked every page of it."""
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as copy:
            said = copy.execute("PRAGMA integrity_check").fetchone()[0]
            if said != "ok":
                raise MigrationError(f"{path.name} is damaged: {said}")
            return row_counts(copy)
    except sqlite3.Error as exc:
        raise MigrationError(f"{path.name} cannot be read: {exc}") from None


def make_copy(path: Path, folder: Path, why: str, timeout_s: float) -> tuple[Path, dict[str, int]]:
    """A copy taken through SQLite's own backup, which is whole also while others write; checked before it gets its name."""
    now = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    copy = folder / f"{path.stem}-{now}-{why}.db"
    part = copy.with_suffix(".part")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        with closing(connect(path, timeout_s)) as source, closing(connect(part, timeout_s)) as target:
            source.backup(target, progress=_until(timeout_s))
            target.execute("PRAGMA journal_mode = DELETE")  # one file, without side files
        counts = check(part)
        os.replace(part, copy)
    except (sqlite3.Error, OSError, MigrationError) as exc:
        part.unlink(missing_ok=True)
        raise MigrationError(f"no copy could be made, so nothing was changed: {exc}") from None
    return copy, counts


def put_back(copy: Path, path: Path, timeout_s: float) -> dict[str, int]:
    """The database becomes what the copy holds: all of it, or it stays as it is."""
    counts = check(copy)
    with closing(connect(copy, timeout_s)) as source, closing(connect(path, timeout_s)) as target:
        try:
            source.backup(target, progress=_until(timeout_s))
        except (sqlite3.Error, TimeoutError) as exc:
            raise MigrationError(f"the copy could not be put back, and the database is as it was: {exc}") from None
        if row_counts(target) != counts:
            raise MigrationError(f"the copy {copy.name} was put back and the rows do not agree with it")
    return counts


def _until(timeout_s: float):
    """SQLite's backup waits for ever while another holds the file; this ends it."""
    end = time.monotonic() + timeout_s

    def progress(status: int, _left: int, _all: int) -> None:
        if status in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED) and time.monotonic() > end:
            raise TimeoutError("another program is using the database")

    return progress


@contextmanager
def held(path: Path | str, timeout_s: float) -> Iterator[sqlite3.Connection]:
    """The database with nobody else writing. What was not committed is taken back at the end."""
    connection = connect(path, timeout_s)
    try:
        connection.execute("PRAGMA foreign_keys = OFF")  # SQLite's rule for changing tables; checked after each step instead
        try:
            connection.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            raise MigrationError(f"the database cannot be changed now: {exc}") from None
        yield connection
    finally:
        connection.close()
