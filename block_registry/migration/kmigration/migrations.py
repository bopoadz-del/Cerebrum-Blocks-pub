"""Which steps are applied, and applying the ones that wait: a copy first, then all of them in one transaction."""

from __future__ import annotations

import os
import re
import secrets
import sqlite3
from collections import Counter
from collections.abc import Callable
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from . import files
from .errors import MigrationError, NotSetUp, Refused, StepFailed
from .steps import NAME, TEMPLATES, Step, passed_over, read

_COLUMNS = ("number", "name", "checksum", "applied_at", "ran")
_NOT_IN_A_STEP = (sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_ATTACH, sqlite3.SQLITE_DETACH)
_TOGETHER = "a step may not begin, commit or roll back, nor attach another file: all steps stand or fall together"
#: A PRAGMA with a value that works inside a transaction. Any other says it is done and does nothing there, or holds for
#: this one connection: a step of it would be recorded as applied, and the database would be as before.
_WORKS_IN_A_STEP = {"user_version", "application_id", "schema_version", "writable_schema", "defer_foreign_keys", "legacy_alter_table", "ignore_check_constraints",
                    "recursive_triggers", "case_sensitive_like", "optimize", "table_info", "table_xinfo", "table_list", "index_list", "index_info", "index_xinfo",
                    "foreign_key_list", "foreign_key_check", "integrity_check", "quick_check"}
_NOTHING_TO_COPY = "the database held nothing yet, so there was nothing to copy"


class Migrations:
    """``database`` is a SQLite file; it is made when it is not there. ``steps`` is the folder of numbered files.
    ``copies`` is where copies go: ``backups`` beside the database when not given. Many databases may share it, also of
    one name: each holds the marks of the copies made of it in a small table, and only its own copies are offered to it. ``table`` holds
    the record."""

    def __init__(self, database: str | Path, steps: str | Path, copies: str | Path | None = None, table: str = "schema_migrations",
                 timeout_s: float = 30) -> None:
        self.path = files.database_path(database)
        if not isinstance(steps, (str, Path)) or not str(steps).strip():
            raise Refused("steps is the folder that holds the numbered steps")
        if not isinstance(table, str) or not NAME.fullmatch(table) or table[0].isdigit():
            raise Refused(f"{table!r} is no table name")
        if copies is not None and not isinstance(copies, (str, Path)):
            raise Refused(f"copies is the folder where copies go, not {copies!r}")
        self.folder, self.table, self._timeout = Path(steps), table, timeout_s
        self.copies_folder = Path(copies) if str(copies or "").strip() else self.path.parent / "backups"
        if self.copies_folder.exists() and not self.copies_folder.is_dir():
            raise Refused(f"copies is the folder where copies go, and {self.copies_folder} is a file")

    @classmethod
    def from_env(cls) -> Migrations:
        """MIGRATION_DATABASE and MIGRATION_STEPS; MIGRATION_COPIES when the copies belong elsewhere, such as another disk."""
        if missing := [name for name in ("MIGRATION_DATABASE", "MIGRATION_STEPS") if not os.environ.get(name, "").strip()]:
            raise NotSetUp(f"it is not set which database and which steps: {', '.join(missing)} not given")
        return cls(os.environ["MIGRATION_DATABASE"], os.environ["MIGRATION_STEPS"], os.environ.get("MIGRATION_COPIES"))

    # ---------- telling ----------
    def status(self) -> dict[str, Any]:
        """What is applied and what waits, by number. ``problems`` is why the next step would not be applied, and
        ``passed_over`` names files that look like steps and are none. It changes nothing."""
        steps, applied = read(self.folder), self._applied()
        return {"applied": applied, "waiting": [{"number": s.number, "name": s.name} for s in steps if s.number not in {a["number"] for a in applied}],
                "current": max((a["number"] for a in applied), default=None), "problems": self._problems(steps, applied) + self._faults(steps, applied), "passed_over": passed_over(self.folder)}

    def damage(self) -> str:
        """Why the database is damaged, after every page of it was read; "" when it is whole or not there yet."""
        if not self.path.is_file():
            return ""
        try:
            files.check(self.path)
        except MigrationError as exc:
            return str(exc)
        return ""

    def copies(self) -> list[str]:
        """The names of this database's own copies, oldest first. While it is gone: the copies that were taken where it
        stood."""
        return self._copies()[0]

    def other_copies(self) -> list[str]:
        """Copies of a database of the same name that are not known to be of this one: it stood elsewhere, was made anew,
        or no change followed the copy. They are never put back here."""
        return self._copies()[1]

    def _copies(self) -> tuple[list[str], list[str]]:
        marks, there = set(), self.path.is_file()
        if there:
            with closing(files.connect(self.path, self._timeout)) as connection:
                marks = files.marks_of(connection)
        return files.copies_of(self.path, self.copies_folder, marks, any_mark=not there)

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

    @staticmethod
    def _faults(steps: list[Step], applied: list[dict[str, Any]]) -> list[str]:
        """Which of the steps that wait could not run as they stand."""
        done = {a["number"] for a in applied}
        return [s.fault for s in steps if s.fault and s.number not in done]

    # ---------- applying ----------
    def migrate(self, to: int | None = None, try_only: bool = False) -> dict[str, Any]:
        """Apply every step that waits, or those up to number ``to``. With ``try_only`` they run on a copy that is thrown
        away. ``copy`` is the copy made first; without one, ``why_no_copy`` says why."""
        steps = self._up_to(to)
        if not self.path.is_file():
            self._can_run(steps, [])  # before a file is made
        if try_only and not self.path.is_file():
            with files.held(":memory:", self._timeout) as connection:
                return self._try(connection, steps)
        with files.held(self.path, self._timeout) as connection:
            applied = self._applied(connection)
            if problems := self._problems(read(self.folder), applied):
                raise Refused("; ".join(problems))
            done = {a["number"] for a in applied}
            waiting = [s for s in steps if s.number not in done]
            self._can_run(waiting, applied)
            if not waiting:
                return {"applied": [], "copy": None, "why_no_copy": "no step waited, so nothing was changed", "tried_only": try_only}
            if try_only:  # the database stays held, so a step that opens it by its path cannot change it either
                with TemporaryDirectory(prefix="tryout-", dir=self.path.parent, ignore_cleanup_errors=True) as folder:
                    files.duplicate(self.path, trial := Path(folder) / self.path.name, self._timeout)
                    files.check(trial)
                    with files.held(trial, self._timeout) as other:
                        return self._try(other, waiting)
            mark, copy = self._copied(connection, f"before-{waiting[0].number}")
            with closing(files.connect(self.path, self._timeout)) as monitor:
                before, whole = files.changes(monitor), f"s{secrets.token_hex(8)}"
                connection.execute(f"SAVEPOINT {whole}")  # gone as soon as anything has ended the transaction
                try:
                    self._apply(connection, waiting)
                    files.add_marks(connection, {mark})
                    connection.execute("COMMIT")
                except BaseException as exc:
                    ended = _ended(connection, whole)
                    connection.close()  # SQLite takes back what was not committed
                    told = self._put_right(copy, {s.number for s in waiting}, lambda: ended and files.changes(monitor) != before)
                    if isinstance(exc, _Stopped):
                        raise StepFailed(f"{exc}. {told['words']}", exc.step.number, copy.name if copy else None, told["kept"], told["as_it_was"]) from exc.__cause__
                    if isinstance(exc, sqlite3.Error):
                        raise MigrationError(f"the steps could not be recorded: {exc}. {told['words']}") from None
                    exc.add_note(told["words"])
                    raise
            return {"applied": _named(waiting), **_told(copy), "tried_only": False}

    def _can_run(self, waiting: list[Step], applied: list[dict[str, Any]]) -> None:
        if faults := self._faults(waiting, applied):
            raise Refused("; ".join(faults))

    def _try(self, connection: sqlite3.Connection, waiting: list[Step]) -> dict[str, Any]:
        try:
            self._apply(connection, waiting)
        except _Stopped as exc:
            raise StepFailed(f"{exc}. The steps were only tried, and the database was not touched", exc.step.number) from exc.__cause__
        return {"applied": _named(waiting), "copy": None, "why_no_copy": "the steps were only tried, and the database was not touched", "tried_only": True}

    def _copied(self, connection: sqlite3.Connection, why: str) -> tuple[str, Path | None]:
        """A new mark, and under it a checked copy of the database when it holds something. The mark is written with the
        change that follows: a copy that no change followed is not known to be of this database."""
        files.marks_of(connection)  # a table of that name that is another's is left alone
        mark = files.new_mark()
        return mark, files.make_copy(self.path, self.copies_folder, mark, why, self._timeout)[0] if _holds_something(connection) else None

    def _apply(self, connection: sqlite3.Connection, waiting: list[Step]) -> None:
        self._make_record(connection)
        before = _loose_keys(connection)
        for step in waiting:
            try:
                self._run(connection, step)
                if before is not None:
                    after = _loose_keys(connection)
                    if after is None:
                        raise MigrationError("it leaves a foreign key that fits no table")
                    if loose := after - before:
                        raise MigrationError(f"it leaves rows in {min(loose, key=str)[0]} that point to a row that is not there: {sum(loose.values())}")
                self._record(connection, step, ran=True)
            except Exception as exc:
                raise _Stopped(step, str(exc) or type(exc).__name__) from exc

    @staticmethod
    def _run(connection: sqlite3.Connection, step: Step) -> None:
        """Run one step inside a savepoint whose name it does not know. When that is gone afterwards, the step has ended the
        common transaction, by whatever way: through SQLite's own rules (INSERT OR ROLLBACK), or by lifting the guard."""
        point, tried, vain = f"s{secrets.token_hex(8)}", [], []  # type: str, list[int], list[str]
        connection.execute(f"SAVEPOINT {point}")
        try:
            connection.set_authorizer(_guard(tried, vain))
            step.run(connection)
        except (Exception, SystemExit) as exc:
            raise MigrationError(_TOGETHER if tried else _in_vain(vain) if vain else str(exc) or type(exc).__name__) from exc
        if vain:
            raise MigrationError(_in_vain(vain))
        connection.set_authorizer(None)
        connection.row_factory, connection.text_factory = None, str
        try:
            connection.execute(f"RELEASE {point}")
        except sqlite3.Error as exc:
            raise MigrationError(_TOGETHER if "no such savepoint" in str(exc) else str(exc)) from exc

    def _put_right(self, copy: Path | None, tried: set[int], changed: Callable[[], bool]) -> dict[str, Any]:
        """After a failure, with everything taken back that was not committed: make sure that the database is as it was, and
        say so only then. A step that ended the transaction by itself may have saved something; then the copy is put back,
        and what stood there is kept beside it, since others may have saved something too. While the transaction held,
        what others saved after it is no reason to put anything back."""
        try:
            saved = changed()
            files.check(self.path)
            fine = not saved and not tried & {a["number"] for a in self._applied()}
        except (MigrationError, sqlite3.Error):
            fine = False
        if fine:
            return {"words": "The database is as it was before", "kept": None, "as_it_was": True}
        kept = None
        try:
            kept = files.make_copy(self.path, self.copies_folder, files.new_mark(), "after-a-failed-step", self._timeout)[0].name
        except MigrationError:
            pass  # it is damaged: there is nothing whole to keep, and it is said below
        aside = f"; what stood there just before is kept as {kept}" if kept else "; what stood there just before could not be kept"
        try:
            if copy is None:
                files.empty(self.path, self._timeout)
                return {"words": f"The database was no longer as before, so it was made empty again, as it was{aside}", "kept": kept, "as_it_was": True}
            files.put_back(copy, self.path, self._timeout)
            return {"words": f"The database was no longer as before, so its copy was put back, and it is as it was before{aside}", "kept": kept, "as_it_was": True}
        except (MigrationError, sqlite3.Error, TimeoutError) as exc:
            do = f"stop the product and put {copy.name} in its place" if copy else "it was empty before: stop the product and take the file away"
            return {"words": f"The database is NOT as it was before: something was saved in it, and that could not be put right ({exc}). To go back, {do}",
                    "kept": kept, "as_it_was": False}

    def _make_record(self, connection: sqlite3.Connection) -> None:
        connection.execute(f'CREATE TABLE IF NOT EXISTS "{self.table}" (number INTEGER PRIMARY KEY, name TEXT NOT NULL, checksum TEXT NOT NULL, '
                           "applied_at TEXT NOT NULL, ran INTEGER NOT NULL)")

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
        """Put one of the database's own copies back, with the product stopped: what was saved since that copy is no longer
        in the database. The present state is copied first, as ``kept``, so this too can be undone."""
        own, others = self._copies()
        if not isinstance(copy, str) or copy not in own:
            if copy in others:
                raise Refused(f"{copy} is not known to be of this database: it stood elsewhere, was made anew, or no change followed the copy. To use it all the "
                              "same, stop the product and put that file in the database's place")
            raise Refused(f"there is no copy {copy!r}; there are: {', '.join(own) or 'none'}")
        before, kept, mark = {}, None, files.mark_in(copy)
        marks = {mark}
        if self.path.is_file():
            with closing(files.connect(self.path, self._timeout)) as connection:
                holds = _holds_something(connection)
                marks |= files.marks_of(connection)
            if holds:
                fresh = files.new_mark()
                kept, before = files.make_copy(self.path, self.copies_folder, fresh, "before-going-back", self._timeout)
                marks.add(fresh)
        else:  # it was gone: the copies made after this one hold its mark
            marks |= {files.mark_in(other) for other in own if mark in files.marks_held(self.copies_folder / other)}
        after = files.put_back(self.copies_folder / copy, self.path, self._timeout)
        with files.held(self.path, self._timeout) as connection:  # what the copy holds is from before it was made
            files.add_marks(connection, marks)
            connection.execute("COMMIT")
        return {"copy": copy, "kept": kept.name if kept else None, **({} if kept else {"why_not_kept": _NOTHING_TO_COPY}), "rows_before": before, "rows_after": after}

    def adopt(self, to: int) -> dict[str, Any]:
        """Record the steps up to ``to`` as applied without running them: for a database that had their tables before. A
        copy is made first, as before every change."""
        if to is None:
            raise Refused("the number of the last step the database already has is needed")
        steps = self._up_to(to)
        if not self.path.is_file():
            raise Refused("there is no database yet: apply the steps instead")
        with files.held(self.path, self._timeout) as connection:
            applied = self._applied(connection)
            if not _holds_something(connection):
                raise Refused("the database is empty: apply the steps instead")
            added = [s for s in steps if s.number not in {a["number"] for a in applied}]
            if problems := self._problems(read(self.folder), [*applied, *({"number": s.number, "name": s.name, "checksum": s.checksum} for s in added)]):
                raise Refused("; ".join(problems))
            self._can_run(added, applied)
            if not added:
                return {"adopted": [], "copy": None, "why_no_copy": "every one of them is recorded already, so nothing was changed"}
            mark, copy = self._copied(connection, "before-adopting")
            try:
                files.add_marks(connection, {mark})
                self._make_record(connection)
                for step in added:
                    self._record(connection, step, ran=False)
                connection.execute("COMMIT")
            except sqlite3.Error as exc:
                raise MigrationError(f"the steps could not be recorded, and nothing was changed: {exc}") from None
        return {"adopted": _named(added), **_told(copy)}

    def new_step(self, name: str, kind: str = "sql") -> Path:
        """Start the next numbered file. Until something is written in it, no step is applied that waits with it."""
        if not isinstance(name, str) or not NAME.fullmatch(name):
            raise Refused("the step's name is needed: letters, digits and _")
        if not isinstance(kind, str) or kind not in TEMPLATES:
            raise Refused(f"a step is {' or '.join(TEMPLATES)}, not {kind!r}")
        self.folder.mkdir(parents=True, exist_ok=True)
        numbers = [int(m[1]) for f in self.folder.iterdir() if (m := re.match(r"(\d+)_", f.name))]
        number = max(numbers, default=0) + 1
        file = self.folder / f"{number:04}_{name}.{kind}"
        with file.open("x", encoding="utf-8", newline="\n") as out:
            out.write(TEMPLATES[kind].format(number=number, name=name))
        return file


class _Stopped(Exception):
    """A step failed; what became of the database is not said yet."""

    def __init__(self, step: Step, why: str) -> None:
        super().__init__(f"step {step} failed: {why}")
        self.step = step


def _ended(connection: sqlite3.Connection, savepoint: str) -> bool:
    """Whether the transaction that ``savepoint`` was set in is over, committed or not."""
    try:
        connection.set_authorizer(None)
        connection.execute(f"RELEASE {savepoint}")
    except sqlite3.Error:
        return True
    return False


def _named(steps: list[Step]) -> list[dict[str, Any]]:
    return [{"number": s.number, "name": s.name} for s in steps]


def _told(copy: Path | None) -> dict[str, Any]:
    return {"copy": copy.name} if copy else {"copy": None, "why_no_copy": _NOTHING_TO_COPY}


def _holds_something(connection: sqlite3.Connection) -> bool:
    try:
        return connection.execute("SELECT count(*) FROM sqlite_master").fetchone()[0] > 0
    except sqlite3.DatabaseError as exc:
        raise MigrationError(f"the database cannot be read: {exc}") from None


def _guard(tried: list[int], vain: list[str]) -> Callable[..., int]:
    keys_off = False  # the steps run with it off, and the keys are checked after each: a step may say off, and then on again

    def allow(action: int, name: str | None = None, value: str | None = None, *_: Any) -> int:
        nonlocal keys_off
        if action in _NOT_IN_A_STEP:
            tried.append(action)
            return sqlite3.SQLITE_DENY
        if action == sqlite3.SQLITE_PRAGMA and value is not None and (name or "").lower() not in _WORKS_IN_A_STEP:
            off = str(value).lower() in ("0", "off", "false", "no")
            if name.lower() == "foreign_keys" and (off or keys_off):
                keys_off = True
            else:
                vain.append(f"PRAGMA {name} = {value}")
                return sqlite3.SQLITE_DENY
        return sqlite3.SQLITE_OK

    return allow


def _in_vain(said: list[str]) -> str:
    return f"{said[0]} changes nothing in a step: all steps are one transaction, where it is passed over, or it holds for this connection only. Set it where the product opens the database"


def _loose_keys(connection: sqlite3.Connection) -> Counter[tuple[Any, ...]] | None:
    """The rows whose foreign key points to nothing; None when a foreign key itself fits no table."""
    try:
        return Counter(tuple(row) for row in connection.execute("PRAGMA foreign_key_check"))
    except sqlite3.OperationalError:
        return None
