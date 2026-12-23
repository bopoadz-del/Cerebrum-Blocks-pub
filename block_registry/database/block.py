"""The product's own database: it opens itself from one setting and keeps every row on disk.

The whole code is in ``kdatabase/`` beside this file. The setting is a SQLite file or a PostgreSQL address, given here
or as ``DATABASE_URL``; without either, ``app.db`` in the folder ``DATA_DIR`` names. One ``Database`` serves all threads.

    db = Database("data/app.db")
    db.create_table("orders", {"customer": "text", "amount": {"type": "decimal", "places": 2}, "currency": "text"})
    key = db.insert("orders", {"customer": "c-7", "amount": "12.50", "currency": "EUR"})
    db.read("orders", {"amount": {">=": 10}}, order="-id", limit=20)
    db.update("orders", {"amount": "13.00"}, {"id": key})
    with db.transaction() as t: t.delete("orders", {"id": key})     # all of the block, or none of it

``db.only(customer="c-7")`` is the same database held to one customer's rows. A wrong call raises ``Refused`` with the
reason in plain words; ``DatabaseError`` says that the database itself did not answer.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kdatabase import ACTIONS, Database, DatabaseError, Refused, act
from kdatabase.actions import check

__all__ = ["ACTIONS", "Database", "DatabaseError", "Refused", "act", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One action on the database the environment names: ``run(action="read", input={"table": "orders"})``."""
    given = kwargs.get("input", {k: v for k, v in kwargs.items() if k != "action"})
    action = kwargs.get("action") or (given.get("action") if isinstance(given, dict) else None)
    try:
        check(action, given)
        database = Database()
        try:
            return act(database, action, given)
        finally:
            database.close()
    except (Refused, DatabaseError) as error:
        return {"status": "error", "error": str(error)}
