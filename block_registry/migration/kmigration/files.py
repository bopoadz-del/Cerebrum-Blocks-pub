"""The database's file: opened, copied, checked and put back."""

from __future__ import annotations

import hashlib
import os
import re
import secrets
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from pathlib import Path

from .errors import MigrationError, Refused

_MARK = b"SQLite format 3\x00"
#: What tells this database from every other of the same name: a word of its own for each copy that was made of it, and
#: each copy carries its word in its name. A database that was laid down from the same template does not hold them.
MARK_TABLE = "migration_mark"
_COPY = r"-(?P<place>[0-9a-f]{8})-(?P<mark>[0-9a-f]{12})-(?P<at>\d{8}T\d{12}Z)-[a-z0-9-]+\.db"
_UNMARKED_COPY = r"-\d{8}T\d{12}Z-[a-z0-9-]+\.db"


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
    return {name: connection.execute('SELECT count(*) FROM "{}"'.format(name.replace('"', '""'))).fetchone()[0] for name in names if name != MARK_TABLE}


# ---------- whose copies ----------
def new_mark() -> str:
    return secrets.token_hex(6)


def marks_of(connection: sqlite3.Connection) -> set[str]:
    """The marks in a database; none before its first change."""
    try:
        there = [row[1] for row in connection.execute(f"PRAGMA table_info({MARK_TABLE})")]
        found = connection.execute(f"SELECT mark FROM {MARK_TABLE}").fetchall() if there == ["mark"] else []
    except sqlite3.DatabaseError as exc:
        raise MigrationError(f"the database cannot be read: {exc}") from None
    if there and not (found and all(isinstance(mark, str) and re.fullmatch(r"[0-9a-f]{12}", mark) for (mark,) in found)):
        raise Refused(f"the table {MARK_TABLE} is there and is not this block's")
    return {mark for (mark,) in found}


def add_marks(connection: sqlite3.Connection, marks: set[str]) -> None:
    connection.execute(f"CREATE TABLE IF NOT EXISTS {MARK_TABLE} (mark TEXT NOT NULL)")
    connection.executemany(f"INSERT INTO {MARK_TABLE} VALUES (?)", [(mark,) for mark in sorted(marks - {m for (m,) in connection.execute(f"SELECT mark FROM {MARK_TABLE}")})])


def marks_held(copy: Path) -> set[str]:
    """The marks inside a copy: of the copies that were made before it."""
    try:
        with closing(sqlite3.connect(f"{copy.resolve().as_uri()}?mode=ro", uri=True)) as opened:
            return marks_of(opened)
    except (sqlite3.Error, MigrationError):
        return set()


def _place(path: Path) -> str:
    """Where the database stands, in short: a database that was itself copied to another folder holds the same mark."""
    return hashlib.sha256(os.path.normcase(path.resolve()).encode("utf-8", "surrogatepass")).hexdigest()[:8]


def mark_in(copy: str) -> str:
    """The mark in the name of a copy."""
    return re.search(_COPY, copy, re.ASCII)["mark"]


def copies_of(path: Path, folder: Path, marks: set[str], any_mark: bool = False) -> tuple[list[str], list[str]]:
    """The copies of this very database, oldest first; and those of another database of the same name, which are never
    this one's. With ``any_mark`` every copy taken at this place is its own: for a database that is gone."""
    own, others = [], []
    for name in (f.name for f in folder.iterdir()) if folder.is_dir() else ():
        if found := re.fullmatch(re.escape(path.name) + _COPY, name, re.ASCII):
            mine = found["place"] == _place(path) and (any_mark or found["mark"] in marks)
            (own if mine else others).append((found["at"], name))
        elif re.fullmatch(re.escape(path.name) + _UNMARKED_COPY, name, re.ASCII):
            others.append(("", name))
    return [name for _, name in sorted(own)], [name for _, name in sorted(others)]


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


def make_copy(path: Path, folder: Path, mark: str, why: str, timeout_s: float) -> tuple[Path, dict[str, int]]:
    """A copy taken through SQLite's own backup, which is whole also while others write; checked before it gets its name."""
    now = datetime.now(UTC).strftime("%Y%m%dT%H%M%S%fZ")
    copy = folder / f"{path.name}-{_place(path)}-{mark}-{now}-{why}.db"
    part = copy.with_suffix(".part")
    try:
        folder.mkdir(parents=True, exist_ok=True)
        duplicate(path, part, timeout_s)
        counts = check(part)
        os.replace(part, copy)
    except (sqlite3.Error, OSError, MigrationError) as exc:
        if folder.is_dir():
            part.unlink(missing_ok=True)
        raise MigrationError(f"no copy could be made, so nothing was changed: {exc}") from None
    return copy, counts


def duplicate(path: Path, to: Path, timeout_s: float) -> None:
    with closing(connect(path, timeout_s)) as source, closing(connect(to, timeout_s)) as target:
        source.backup(target, progress=_until(timeout_s))
        target.execute("PRAGMA journal_mode = DELETE")  # one file, without side files


def empty(path: Path, timeout_s: float) -> None:
    """The database holds nothing again."""
    with closing(sqlite3.connect(":memory:")) as nothing, closing(connect(path, timeout_s)) as target:
        nothing.backup(target, progress=_until(timeout_s))


def changes(monitor: sqlite3.Connection) -> int:
    """A number that is another one as soon as somebody else has saved something in the database."""
    return monitor.execute("PRAGMA data_version").fetchone()[0]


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
        except sqlite3.DatabaseError as exc:  # busy, or damaged
            raise MigrationError(f"the database cannot be changed now: {exc}") from None
        yield connection
    finally:
        connection.close()
