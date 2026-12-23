"""Which steps are applied, and applying the ones that wait: a copy first, then all of them in one transaction."""

from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from . import files
from .errors import MigrationError, NotSetUp, Refused, StepFailed
from .steps import NAME, TEMPLATES, Step, read

_COLUMNS = ("number", "name", "checksum", "applied_at", "ran")
_NOT_IN_A_STEP = (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH)


class Migrations:
    """``database`` is a SQLite file; it is made when it is not there. ``steps`` is the folder of numbered files.
    ``copies`` is where copies go: ``backups`` beside the database when not given. ``table`` holds the record."""

    def __init__(self, database: str | Path, steps: str | Path, copies: str | Path | None = None, table: str = "schema_migrations",
                 timeout_s: float = 30) -> None:
        self.path = files.database_path(database)
        if not isinstance(steps, (str, Path)) or not str(steps).strip():
            raise Refused("steps is the folder that holds the numbered steps")
        if not isinstance(table, str) or not NAME.fullmatch(table) or table[0].isdigit():
            raise Refused(f"{table!r} is no table name")
        self.folder, self.table, self._timeout = Path(steps), table, timeout_s
        self.copies_folder = Path(copies) if copies else self.path.parent / "backups"

    @classmethod
    def from_env(cls) -> Migrations:
        """MIGRATION_DATABASE and MIGRATION_STEPS; MIGRATION_COPIES when the copies belong elsewhere, such as another disk."""
        if missing := [name for name in ("MIGRATION_DATABASE", "MIGRATION_STEPS") if not os.environ.get(name, "").strip()]:
            raise NotSetUp(f"it is not set which database and which steps: {', '.join(missing)} not given")
        return cls(os.environ["MIGRATION_DATABASE"], os.environ["MIGRATION_STEPS"], os.environ.get("MIGRATION_COPIES"))

    # ---------- telling ----------
    def status(self) -> dict[str, Any]:
        """What is applied and what waits, by number. It changes nothing."""
        steps, applied = read(self.folder), self._applied()
        return {"applied": applied, "waiting": [{"number": s.number, "name": s.name} for s in steps if s.number not in {a["number"] for a in applied}],
                "current": max((a["number"] for a in applied), default=None), "problems": self._problems(steps, applied)}

    def copies(self) -> list[str]:
        """The names of the copies, oldest first."""
        return sorted(f.name for f in self.copies_folder.glob(f"{self.path.stem}-*.db"))

    def _applied(self, connection: sqlite3.Connection | None = None) -> list[dict[str, Any]]:
        if connection is None:
            if not self.path.is_file():
                return []
            with closing(files.connect(self.path, self._timeout)) as opened:
                return self._applied(opened)
        try:
            there = [row[1] for row in connection.execute(f'PRAGMA table_info("{self.table}")')]
            if not there:
                return []
            if set(there) != set(_COLUMNS):
                raise Refused(f"the table {self.table} is there and is not this block's: give another table name")
            rows = connection.execute(f'SELECT {", ".join(_COLUMNS)} FROM "{self.table}" ORDER BY number').fetchall()
        except sqlite3.DatabaseError as exc:
            raise MigrationError(f"the database cannot be read: {exc}") from None
        return [{**dict(zip(_COLUMNS, row, strict=True)), "ran": bool(row[-1])} for row in rows]

    @staticmethod
    def _problems(steps: list[Step], applied: list[dict[str, Any]]) -> list[str]:
        """Where the folder and the record do not agree. While there is one, no step is applied."""
        by_number, last = {s.number: s for s in steps}, max((a["number"] for a in applied), default=-1)
        out = []
        for a in applied:
            step = by_number.pop(a["number"], None)
            if step is None:
                out.append(f"step {a['number']} ({a['name']}) was applied and its file is gone")
            elif step.checksum != a["checksum"]:
                out.append(f"step {step} was changed after it was applied: put the change in a new step")
        return out + [f"step {s} waits and is numbered before {last}, which is applied: give it a higher number" for s in by_number.values() if s.number < last]

    # ---------- applying ----------
    def migrate(self, to: int | None = None, try_only: bool = False) -> dict[str, Any]:
        """Apply every step that waits, or those up to number ``to``. With ``try_only`` they are run and all taken back."""
        steps = self._up_to(to)
        if try_only and not self.path.is_file():
            with files.held(":memory:", self._timeout) as connection:
                return self._apply(connection, steps, None)
        with files.held(self.path, self._timeout) as connection:
            applied = self._applied(connection)
            if problems := self._problems(read(self.folder), applied):
                raise Refused("; ".join(problems))
            done = {a["number"] for a in applied}
            waiting = [s for s in steps if s.number not in done]
            if not waiting:
                return {"applied": [], "copy": None, "tried_only": try_only}
            if try_only:
                return self._apply(connection, waiting, None)
            holds_something = connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 0
            copy = files.make_copy(self.path, self.copies_folder, f"before-{waiting[0].number}", self._timeout)[0] if holds_something else None
            try:
                out = self._apply(connection, waiting, copy.name if copy else None)
                connection.execute("COMMIT")
            except BaseException:
                connection.close()  # SQLite takes back what was not committed
                self._as_before(copy, {s.number for s in waiting})
                raise
            return {**out, "tried_only": False}

    def _apply(self, connection: sqlite3.Connection, waiting: list[Step], copy: str | None) -> dict[str, Any]:
        connection.execute(f'CREATE TABLE IF NOT EXISTS "{self.table}" (number INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL, '
                           "applied_at TEXT NOT NULL, ran INTEGER NOT NULL)")
        before = _loose_keys(connection)
        for step in waiting:
            tried: list[int] = []
            try:
                connection.set_authorizer(_guard(tried))
                step.run(connection)
                connection.set_authorizer(None)
                if before is not None:
                    after = _loose_keys(connection)
                    if after is None:
                        raise MigrationError("it leaves a foreign key that fits no table")
                    if loose := after - before:
                        raise MigrationError(f"it leaves rows in {min(loose, key=str)[0]} that point to a row that is not there: {sum(loose.values())}")
                self._record(connection, step, ran=True)
            except Exception as exc:
                why = ("a step may not begin, commit or roll back, nor attach another file: all steps stand or fall together" if tried
                       else str(exc) or type(exc).__name__)
                raise StepFailed(f"step {step} failed: {why}. The database is as it was before", step.number, copy) from exc
        return {"applied": [{"number": s.number, "name": s.name} for s in waiting], "copy": copy, "tried_only": True}

    def _as_before(self, copy: Path | None, tried: set[int]) -> None:
        """After a failure: the file has to be whole and hold none of the steps. If not, the copy is put back. What others
        saved in the meantime is no reason for that."""
        if copy is None:
            return
        try:
            files.check(self.path)
            fine = not tried & {a["number"] for a in self._applied()}
        except MigrationError:
            fine = False
        if not fine:
            files.put_back(copy, self.path, self._timeout)

    def _record(self, connection: sqlite3.Connection, step: Step, ran: bool) -> None:
        now = datetime.now(UTC).isoformat(timespec="seconds")
        connection.execute(f'INSERT INTO "{self.table}" ({", ".join(_COLUMNS)}) VALUES (?, ?, ?, ?, ?)', (step.number, step.name, step.checksum, now, int(ran)))

    def _up_to(self, to: Any) -> list[Step]:
        steps = read(self.folder)
        if to is None:
            return steps
        if not isinstance(to, int) or isinstance(to, bool) or to not in {s.number for s in steps}:
            raise Refused(f"there is no step {to!r}; the steps are {', '.join(str(s.number) for s in steps)}")
        return [s for s in steps if s.number <= to]

    # ---------- going back, adopting, starting a step ----------
    def go_back(self, copy: str) -> dict[str, Any]:
        """Put a copy back, with the product stopped: what was saved since that copy is no longer in the database. The
        present state is copied first, so this too can be undone."""
        if not isinstance(copy, str) or copy not in self.copies():
            raise Refused(f"there is no copy {copy!r}; there are: {', '.join(self.copies()) or 'none'}")
        before, kept = {}, None
        if self.path.is_file():
            kept, before = files.make_copy(self.path, self.copies_folder, "before-going-back", self._timeout)
        after = files.put_back(self.copies_folder / copy, self.path, self._timeout)
        return {"copy": copy, "kept": kept.name if kept else None, "rows_before": before, "rows_after": after}

    def adopt(self, to: int) -> dict[str, Any]:
        """Record the steps up to ``to`` as applied without running them: for a database that had their tables before."""
        if to is None:
            raise Refused("the number of the last step the database already has is needed")
        steps = self._up_to(to)
        if not self.path.is_file():
            raise Refused("there is no database yet: apply the steps instead")
        with files.held(self.path, self._timeout) as connection:
            applied = self._applied(connection)
            if not connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0]:
                raise Refused("the database is empty: apply the steps instead")
            added = [s for s in steps if s.number not in {a["number"] for a in applied}]
            if problems := self._problems(read(self.folder), [*applied, *({"number": s.number, "name": s.name, "checksum": s.checksum} for s in added)]):
                raise Refused("; ".join(problems))
            self._apply(connection, [], None)
            for step in added:
                self._record(connection, step, ran=False)
            connection.execute("COMMIT")
        return {"adopted": [{"number": s.number, "name": s.name} for s in added]}

    def new_step(self, name: str, kind: str = "sql") -> Path:
        """Start the next numbered file. It is refused until something is written in it."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Refused("the step's name is needed: letters, digits and _")
        if kind not in TEMPLATES:
            raise Refused(f"a step is {' or '.join(TEMPLATES)}, not {kind!r}")
        self.folder.mkdir(parents=True, exist_ok=True)
        numbers = [int(m[1]) for f in self.folder.iterdir() if (m := re.match(r"(\d+)_", f.name))]
        number = max(numbers, default=0) + 1
        file = self.folder / f"{number:04}_{name}.{kind}"
        with file.open("x", encoding="utf-8", newline="\n") as out:
            out.write(TEMPLATES[kind].format(number=number, name=name))
        return file


def _guard(tried: list[int]) -> Callable[..., int]:
    def allow(action: int, *_: Any) -> int:
        if action in _NOT_IN_A_STEP:
            tried.append(action)
            return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return allow


def _loose_keys(connection: sqlite3.Connection) -> Counter[tuple[Any, ...]] | None:
    """The rows whose foreign key points to nothing; None when a foreign key itself fits no table."""
    try:
        return Counter(tuple(row) for row in connection.execute("PRAGMA foreign_key_check"))
    except sqlite3.OperationalError:
        return None
