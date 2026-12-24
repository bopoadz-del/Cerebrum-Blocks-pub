"""The ways a call ends without an answer, each with its reason in plain words."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager

from sqlalchemy import exc


class Refused(ValueError):
    """What was asked for is wrong or not allowed. Nothing was changed."""


class DatabaseError(RuntimeError):
    """The database itself could not do it: not reachable, or not a database."""


class TryAgain(DatabaseError):
    """Another change was in the way for too long, or crossed this one. Nothing of this one was saved.

    What failed is done again from its start: the one call, or the whole of the ``transaction()`` block with its reads,
    for what they said may be different now.
    """


#: What a broken rule of the table means, by SQLite's name and by PostgreSQL's code.
_BROKEN = {
    "SQLITE_CONSTRAINT_UNIQUE": "a row with this value is already there",
    "SQLITE_CONSTRAINT_PRIMARYKEY": "a row with this key is already there",
    "SQLITE_CONSTRAINT_NOTNULL": "a required value is missing",
    "SQLITE_CONSTRAINT_FOREIGNKEY": "another table's row is still tied to it, or the row it points to does not exist",
    "SQLITE_CONSTRAINT_CHECK": "the value breaks a rule of the table",
    "23505": "a row with this value is already there",
    "23502": "a required value is missing",
    "23503": "another table's row is still tied to it, or the row it points to does not exist",
    "23514": "the value breaks a rule of the table",
}


#: PostgreSQL's codes for a change that crossed another one: no turn within the wait, a deadlock, no order of the two.
_CROSSED = {"55P03", "40P01", "40001"}


def first_line(error: object) -> str:
    """The driver's own words without what PostgreSQL adds below them: its process numbers and the statement."""
    return (str(error).strip().splitlines() or ["no reason was given"])[0]


def _broken_rule(error: exc.IntegrityError) -> str:
    cause = error.orig
    code = getattr(cause, "sqlite_errorname", None) or getattr(cause, "sqlstate", None) or ""
    where = getattr(getattr(cause, "diag", None), "constraint_name", None)
    if where is None and isinstance(cause, sqlite3.Error):
        where = str(cause).partition(": ")[2]
    return _BROKEN.get(code, "the row breaks a rule of the table") + (f" ({where})" if where else "")


@contextmanager
def plain_errors() -> Iterator[None]:
    """Turn the driver's errors into the two above. Neither carries the statement's values or the password."""
    try:
        yield
    except exc.IntegrityError as error:
        raise Refused(_broken_rule(error)) from error
    except exc.DataError as error:
        raise Refused(f"the database does not take this value: {first_line(error.orig)}") from error
    except exc.TimeoutError as error:
        raise TryAgain("every connection is in use; nothing was saved: try again") from error
    except exc.DBAPIError as error:
        if getattr(error.orig, "sqlstate", None) in _CROSSED or isinstance(error.orig, sqlite3.Error) and "locked" in str(error.orig):
            raise TryAgain("another change was in the way; nothing of this one was saved: do the whole of it again") from error
        if error.connection_invalidated:
            raise DatabaseError("the connection to the database was lost; look at what is saved before you do it again") from error
        raise DatabaseError(f"the database did not do it: {first_line(error.orig)}") from error
    except exc.SQLAlchemyError as error:
        raise DatabaseError(f"the database did not do it: {error}") from error
