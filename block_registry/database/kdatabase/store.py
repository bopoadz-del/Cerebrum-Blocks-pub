"""The product's tables: make, save, read, change, remove, count and add up."""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    Column,
    Engine,
    MetaData,
    Table,
    UniqueConstraint,
    func,
    inspect,
    or_,
    select,
    text,
)
from sqlalchemy.engine import Connection
from sqlalchemy.exc import DBAPIError, NoSuchTableError, SQLAlchemyError

from .columns import (
    WIDE,
    checked,
    contains,
    described,
    kind_of,
    make_columns,
    name_of,
    postgres_type,
    spelled_type,
)
from .errors import DatabaseError, Refused, first_line, plain_errors
from .opening import address, goes_on, open_engine, take_turn

_COMPARE = {
    "=": lambda c, v: c.is_(None) if v is None else c == v,
    "!=": lambda c, v: c.is_distinct_from(v),  # a row with no value there is "not equal" too
    "<": lambda c, v: c < v,
    "<=": lambda c, v: c <= v,
    ">": lambda c, v: c > v,
    ">=": lambda c, v: c >= v,
    "in": lambda c, v: c.in_(v),
    "not_in": lambda c, v: or_(c.not_in(v), c.is_(None)),
    "contains": None,  # by columns.contains, each database in its own way
    "is_null": lambda c, v: c.is_(None) if v else c.is_not(None),
}
_GIVEN_UP = "the database gave this transaction up, and nothing of it is saved: do the whole of it again"
_WHERE = 'such as {"status": "open"} or {"amount": {">=": 100}}'
#: What SQLite may do for ``query``: read tables and call its functions, nothing else.
_READING = {sqlite3.SQLITE_SELECT, sqlite3.SQLITE_READ, sqlite3.SQLITE_FUNCTION, sqlite3.SQLITE_RECURSIVE}


class Database:
    """One database. Safe to share between threads; every call is saved, or changes nothing at all.

    What is read and then changed for what it said belongs in one ``transaction()``: between two calls by themselves
    another thread may change it.

    ``setting`` is a SQLite file or a PostgreSQL address. Without one: ``DATABASE_URL``, else ``app.db`` in ``DATA_DIR``.
    ``engine`` is the SQLAlchemy engine, for what is not here.
    """

    def __init__(self, setting: str | os.PathLike[str] | None = None, *, pool_size: int = 5) -> None:
        if isinstance(pool_size, bool) or not isinstance(pool_size, int) or not 1 <= pool_size <= 100:
            raise Refused("pool_size must be a whole number from 1 to 100")
        url = address(setting)
        self.backend = url.get_backend_name()
        self.engine: Engine = open_engine(url, pool_size)
        self._tables: dict[str, Table] = {}
        self._open = threading.local()  # the transaction this thread is in, if any
        self._fixed: dict[str, Any] = {}
        self._connection: Connection | None = None
        self._over = False

    def _copy(self, **changed: Any) -> Database:
        copy = object.__new__(Database)
        copy.__dict__.update(self.__dict__, **changed)
        return copy

    def close(self) -> None:
        """Give the connections back. The next call opens again."""
        self.engine.dispose()

    # ---------- one customer, one transaction ----------
    def only(self, **fixed: Any) -> Database:
        """The same database, held to the rows where these columns have these values: ``db.only(customer="c-7")``.

        Everything read, changed, removed or counted through it is that customer's, and everything saved is marked so.
        """
        if not fixed:
            raise Refused('say which rows, such as only(customer="c-7")')
        for name, value in fixed.items():
            name_of(name, "column")
            if value is None or isinstance(value, str) and not value.strip():
                raise Refused(f"only needs a value for {name!r}")
            if self._fixed.get(name, value) != value:
                raise Refused(f"{name!r} is already held to another value")
        return self._copy(_fixed={**self._fixed, **fixed})

    @contextmanager
    def transaction(self) -> Iterator[Database]:
        """All of the changes made through the object it gives, or none of them when the block ends in an error.

        with db.transaction() as t:
            if t.total("moves", "amount", "currency", {"account": "a-7", "currency": "EUR"})[0]["total"] >= 60:
                t.insert("moves", {"account": "a-7", "amount": -60, "currency": "EUR"})

        What it reads stays true until it ends, a count, a total or "no such row" as well: every other change through this
        block, in any thread or process, waits for it, in SQLite and in PostgreSQL. So keep it short, and wait for no
        other service in it. Who waits longer than 30 seconds gets ``TryAgain``: nothing was saved, and the whole block is
        done again. A program that writes to PostgreSQL past this block does not wait; only rows read here are kept from it.
        """
        if self._connection is not None:
            self._in_turn()
            with self._connected(writing=True):
                yield self
            return
        with self._connected(writing=True) as connection:
            inside = self._copy(_connection=connection)
            self._open.now = inside
            try:
                yield inside
            finally:
                self._open.now = None
                inside._over = True

    def _in_turn(self) -> None:
        if self._over:
            raise Refused("this transaction is over: use the database again, or start another")
        if self._connection is None and getattr(self._open, "now", None) is not None:
            raise Refused("a transaction is open here: use the object it gave you until it ends")
        if self._connection is not None and getattr(self._open, "now", None) is None:
            raise Refused("a transaction belongs to the thread that started it")
        if self._connection is not None and not goes_on(self._connection):
            raise DatabaseError(_GIVEN_UP)

    @contextmanager
    def _connected(self, writing: bool = False, alone: bool = True) -> Iterator[Connection]:
        self._in_turn()
        with plain_errors():
            if self._connection is not None:
                # One refused call leaves the rest of the transaction whole. In PostgreSQL a read too: without the
                # savepoint its error would end the transaction, and all that was saved in it would be gone.
                if writing or self.backend != "sqlite":
                    with self._connection.begin_nested():
                        yield self._connection
                else:
                    yield self._connection
                return
            with self.engine.connect() as connection:
                connection.execution_options(immediate=writing)
                with connection.begin():
                    if writing:
                        take_turn(connection, alone)
                    yield connection
                    if writing and not goes_on(connection):
                        raise DatabaseError(_GIVEN_UP)

    # ---------- tables ----------
    def create_table(self, table: str, columns: dict[str, Any], unique: list[list[str]] | None = None) -> bool:
        """Make a table. True when it was made, False when it was there with the same columns; another one is refused.

        A type is text, integer, decimal, boolean, date, datetime or json, or an object:
        ``{"type": "decimal", "places": 2, "required": True, "unique": True}``. A numbered ``id`` is added, unless a
        column says ``"key": True``. ``unique=[["customer", "number"]]``: no two rows with the same pair.
        """
        name_of(table, "table")
        made = make_columns(columns)
        names = {c.name for c in made}
        self._held(names, table)
        groups = [] if unique is None else unique
        if not isinstance(groups, list) or any(not isinstance(g, list) or not g for g in groups):
            raise Refused('unique must be a list of lists of columns, such as [["customer", "number"]]')
        for group in groups:
            unknown = [c for c in group if not isinstance(c, str) or c not in names]
            if unknown or len(set(group)) != len(group):
                raise Refused(f"unique names a column the table does not have, or one twice: {group}")
        wanted = Table(table, MetaData(), *made, *(UniqueConstraint(*g) for g in groups), sqlite_autoincrement=_numbered(made))
        there = self._known(table)
        if there is None:
            try:
                with self._connected(writing=True) as connection:
                    wanted.create(connection)
                return True
            except (DatabaseError, Refused):
                there = self._known(table)  # another process may have made it at this moment
                if there is None:
                    raise
        if _signature(there) != _signature(wanted):
            raise Refused(f"table {table!r} is there with other columns: {_told(there)}. It was not changed")
        return False

    def list_tables(self) -> list[str]:
        with self._connected() as connection:
            return sorted(inspect(connection).get_table_names())

    def columns(self, table: str) -> dict[str, dict[str, Any]]:
        """What the table's columns are, by name."""
        return {c.name: described(c) for c in self._table(table).columns}

    def _known(self, table: str) -> Table | None:
        """The table as the database has it now."""
        with self._connected() as connection:
            try:
                found = Table(table, MetaData(), autoload_with=connection, resolve_fks=False)
            except NoSuchTableError:
                return None
            if self.backend == "sqlite":
                rows = connection.execute(text("SELECT name, type FROM pragma_table_info(:t)"), {"t": table})
                types = {name: spelled_type(declared) for name, declared in rows}
            else:
                types = {c.name: postgres_type(c.type) for c in found.columns}
            for name, sql in types.items():
                if sql is not None:
                    found.columns[name].type = sql
        if self._connection is None:  # a table made in a transaction may still be taken back
            self._tables[table] = found
        return found

    def _table(self, table: str) -> Table:
        found = self._tables.get(name_of(table, "table"))
        if found is None:
            found = self._known(table)
        if found is None:
            raise Refused(f"there is no table {table!r}")
        self._held(found.columns.keys(), table)
        return found

    def _held(self, names: Any, table: str) -> None:
        missing = [c for c in self._fixed if c not in names]
        if missing:
            raise Refused(f"table {table!r} has no column {missing[0]!r}, so its rows cannot be kept apart by it")

    def _fixed_in(self, table: Table, saving: bool = False) -> dict[str, Any]:
        """What ``only`` holds these rows to, as the columns take it: a date given as text is a date."""
        for name in self._fixed:
            if kind_of(table.columns[name]) == "json":
                raise Refused(f"column {name!r} holds json, which is not compared: rows cannot be kept apart by it")
        return {name: checked(table.columns[name], value, saving) for name, value in self._fixed.items()}

    def _column(self, table: Table, name: Any) -> Column:
        name_of(name, "column")
        if name not in table.columns:
            self._tables.pop(table.name, None)  # should another process add it, the next call sees it
            raise Refused(f"table {table.name!r} has no column {name!r}; it has {', '.join(table.columns.keys())}")
        return table.columns[name]

    # ---------- rows ----------
    def insert(self, table: str, values: dict[str, Any]) -> Any:
        """Save one row and give its key."""
        return self.insert_many(table, [values])[0]

    def insert_many(self, table: str, rows: list[dict[str, Any]]) -> list[Any]:
        """Save the rows, all or none, and give their keys in order."""
        found = self._table(table)
        if not isinstance(rows, list) or not rows:
            raise Refused("give a list of one row or more")
        ready, fixed = [], self._fixed_in(found, saving=True)
        for row in rows:
            values = self._values(found, row)
            for name, value in fixed.items():
                if values.setdefault(name, value) != value:
                    raise Refused(f"column {name!r} is held to another value")
            for column in found.columns:
                if column.name not in values and not column.nullable and column.server_default is None and not _is_numbered(column):
                    raise Refused(f"column {column.name!r} is required")
                if column.name in values and _is_numbered(column) and column.name == "id":
                    raise Refused("the database numbers the rows: leave out 'id'")
            ready.append(values)
        with self._connected(writing=True, alone=len(ready) > 1) as connection:
            return [_key(connection.execute(found.insert().values(values)).inserted_primary_key) for values in ready]

    def read(self, table: str, where: dict[str, Any] | None = None, order: str | list[str] | None = None,
             limit: int | None = None, offset: int = 0) -> list[dict[str, Any]]:
        """The rows, each as a dict. ``order="-made_on"`` puts the latest first; equal ones stand in the key's order.

        ``where`` holds each column to a value, a list of comparisons or both: = != < <= > >= in not_in contains is_null.
        """
        found = self._table(table)
        asked = select(found).where(*self._where(found, where))
        names = [order] if isinstance(order, str) else [] if order is None else order
        if not isinstance(names, list) or any(not isinstance(n, str) for n in names):
            raise Refused('order must be a column or a list of them; "-" in front turns it round')
        for name in names:
            column = self._column(found, name.removeprefix("-"))
            asked = asked.order_by((column.desc() if name.startswith("-") else column.asc()).nulls_last())
        asked = asked.order_by(*found.primary_key.columns)
        for what, value, low in (("limit", limit, 1), ("offset", offset, 0)):
            if not (what == "limit" and value is None) and (isinstance(value, bool) or not isinstance(value, int) or not low <= value < 2**63):
                raise Refused(f"{what} must be a whole number, {low} or more, and below 2**63")
        if limit is not None or offset:
            asked = asked.limit(limit if limit is not None else 2**62).offset(offset)
        if self._connection is not None:
            asked = asked.with_for_update()  # PostgreSQL: kept from a program that writes past this block, too
        with self._connected() as connection:
            return [dict(row) for row in connection.execute(asked).mappings()]

    def get(self, table: str, key: Any) -> dict[str, Any] | None:
        """The one row with this key, or None."""
        keys = list(self._table(table).primary_key.columns)
        if len(keys) != 1:
            raise Refused(f"table {table!r} has no single key: use read")
        if key is None:
            raise Refused("the key is missing")
        rows = self.read(table, {keys[0].name: {"=": key}})
        return rows[0] if rows else None

    def update(self, table: str, values: dict[str, Any], where: dict[str, Any]) -> int:
        """Change the rows ``where`` names and say how many there were."""
        found = self._table(table)
        ready = self._values(found, values)
        for name in ready:
            if name in self._fixed or found.columns[name].primary_key:
                raise Refused(f"column {name!r} says whose or which row this is, and is not changed")
        change = found.update().where(*self._where(found, where, needed="change")).values(ready)
        with self._connected(writing=True) as connection:
            return connection.execute(change).rowcount

    def delete(self, table: str, where: dict[str, Any]) -> int:
        """Remove the rows ``where`` names and say how many there were."""
        found = self._table(table)
        remove = found.delete().where(*self._where(found, where, needed="remove"))
        with self._connected(writing=True) as connection:
            return connection.execute(remove).rowcount

    def count(self, table: str, where: dict[str, Any] | None = None) -> int:
        found = self._table(table)
        with self._connected() as connection:
            return connection.execute(select(func.count()).select_from(found).where(*self._where(found, where))).scalar_one()

    def total(self, table: str, column: str, per: str, where: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        """Add up a column exactly, apart for each value of ``per``: the column that holds the currency or the unit.

        ``[{"currency": "EUR", "total": Decimal("30.10"), "rows": 2, "without": 0}]``; ``without`` counts empty values.
        """
        found = self._table(table)
        if per is None or per == "":
            raise Refused("per is needed: the column that holds the currency or the unit, so that nothing of two units is added together")
        figure, unit = self._column(found, column), self._column(found, per)
        if kind_of(figure) not in ("decimal", "integer"):
            raise Refused(f"column {column!r} is {kind_of(figure)}: only a decimal or an integer can be added up")
        if per in ("total", "rows", "without", column) or kind_of(unit) == "json":
            raise Refused(f"per must be the column that holds the unit, not {per!r}")
        asked = select(unit, figure).where(*self._where(found, where)).order_by(unit)
        sums: dict[Any, dict[str, Any]] = {}
        with self._connected() as connection:
            for of, value in connection.execute(asked):
                line = sums.setdefault(of, {per: of, "total": 0 * value if value is not None else 0, "rows": 0, "without": 0})
                line["without" if value is None else "rows"] += 1
                if value is not None:
                    line["total"] = WIDE.add(line["total"], value) if isinstance(value, Decimal) else line["total"] + value
        return list(sums.values())

    def query(self, sql: str, params: dict[str, Any] | list[Any] | None = None) -> list[dict[str, Any]]:
        """Read with one SQL statement of the product's own, for a join or a group. The database itself refuses a change.

        Values go in ``params``, never into the text: ``query("SELECT name FROM people WHERE town = :t", {"t": town})``.
        In SQLite SUM and AVG are not exact for a decimal column; ``total`` is. What it sets is taken back when it ends.
        """
        self._in_turn()
        if self._fixed:
            raise Refused("query is not held to one customer's rows: use read, count or total")
        if not isinstance(sql, str) or not sql.strip():
            raise Refused("the SQL text is empty")
        if params is not None and not isinstance(params, (dict, list, tuple)):
            raise Refused('params must be an object for ":name" in the SQL, or a list in the driver\'s own marks')
        try:
            with self._connected() as connection, self._reading(connection):
                if isinstance(params, (list, tuple)):
                    rows = connection.exec_driver_sql(sql, tuple(params), {"stream_results": True})
                else:
                    rows = connection.execute(text(sql), params or {}, execution_options={"stream_results": True})
                if not rows.returns_rows:
                    raise Refused("only a statement that reads is run here")
                names = list(rows.keys())
                if len(set(names)) != len(names):
                    raise Refused("two columns of the answer have the same name: name them apart with AS")
                return [dict(zip(names, row)) for row in rows.fetchall()]
        except DatabaseError as error:
            cause = error.__cause__
            if isinstance(cause, SQLAlchemyError):
                told = cause.orig if isinstance(cause, DBAPIError) else cause
                raise Refused(f"the SQL was not run: {first_line(told)}") from error
            raise
        except (sqlite3.Error, OverflowError, UnicodeEncodeError) as error:
            raise Refused(f"the SQL was not run: {error}") from error

    @contextmanager
    def _reading(self, connection: Connection) -> Iterator[None]:
        if self.backend != "sqlite":
            # A cursor on the server takes one SELECT only. A SELECT can still call set_config or take a lock that stays
            # with the connection, and the next caller gets that connection: so it is all taken back, never kept.
            asked = connection.begin_nested()
            try:
                connection.execute(text("SET TRANSACTION READ ONLY"))
                yield
            finally:
                asked.rollback()
                connection.exec_driver_sql("SELECT pg_advisory_unlock_all()")
            return
        driver = connection.connection.driver_connection
        driver.set_authorizer(lambda what, *_: sqlite3.SQLITE_OK if what in _READING else sqlite3.SQLITE_DENY)
        try:
            yield
        finally:
            driver.set_authorizer(None)

    # ---------- what a caller gives ----------
    def _values(self, table: Table, values: Any) -> dict[str, Any]:
        if not isinstance(values, dict) or not values:
            raise Refused('the values must be an object with one column or more, such as {"name": "Bolt"}')
        return {name: checked(self._column(table, name), value, True) for name, value in values.items()}

    def _where(self, table: Table, where: Any, needed: str = "") -> list[Any]:
        if where is not None and not isinstance(where, dict):
            raise Refused(f"where must be an object {_WHERE}, never SQL")
        if needed and not where:
            raise Refused(f"say which rows to {needed}, as where: an object {_WHERE}")
        held = [table.columns[name] == value for name, value in self._fixed_in(table).items()]
        for name, asked in (where or {}).items():
            column = self._column(table, name)
            tests = asked if isinstance(asked, dict) else {"=": asked}
            if not tests:
                raise Refused(f"where: column {name!r} has nothing to compare with")
            for sign, value in tests.items():
                held.append(_test(column, sign, value, self.backend))
        return held


def _test(column: Column, sign: Any, value: Any, backend: str) -> Any:
    what = f"where: column {column.name!r}"
    if not isinstance(sign, str) or sign not in _COMPARE:
        raise Refused(f"{what} cannot be compared with {sign!r}: use one of {', '.join(_COMPARE)}")
    if sign == "is_null":
        if not isinstance(value, bool):
            raise Refused(f"{what}: is_null takes true or false")
    elif sign in ("in", "not_in"):
        if not isinstance(value, (list, tuple, set)) or not value or None in value:
            raise Refused(f"{what}: {sign} takes a list of one value or more")
        value = [checked(column, v, False) for v in value]
    elif value is None:
        if sign not in ("=", "!="):
            raise Refused(f"{what}: {sign} needs a value")
    else:
        value = checked(column, value, False)
        if sign == "contains" and (kind_of(column) != "text" or not value):
            raise Refused(f"{what}: contains takes some text, in a text column")
    if kind_of(column) == "json" and value is not None and sign != "is_null":
        raise Refused(f"{what} holds json, which is not compared")
    return contains(column, value, backend) if sign == "contains" else _COMPARE[sign](column, value)


def _is_numbered(column: Column) -> bool:
    return bool(column.primary_key) and kind_of(column) == "integer" and column.name == "id"


def _numbered(columns: list[Column]) -> bool:
    return any(_is_numbered(c) for c in columns)


def _key(key: Any) -> Any:
    return key[0] if len(key) == 1 else tuple(key)


def _signature(table: Table) -> tuple[Any, Any]:
    alone = {frozenset(c.name for c in u.columns) for u in table.constraints if isinstance(u, UniqueConstraint)}
    return {c.name: described(c) for c in table.columns}, alone


def _told(table: Table) -> str:
    return ", ".join(f"{c.name} {kind_of(c)}" + (" required" if not c.nullable else "") for c in table.columns)
