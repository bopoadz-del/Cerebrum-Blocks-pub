"""The product's own database: it opens itself from one setting and keeps every row on disk.

The whole code is in ``kdatabase/`` beside this file. The setting is a SQLite file or a PostgreSQL address, given here
or as ``DATABASE_URL``; without either, ``app.db`` in the folder ``DATA_DIR`` names. One ``Database`` serves all threads.

    db = Database("data/app.db")
    db.create_table("orders", {"customer": "text", "amount": {"type": "decimal", "places": 2}, "currency": "text"})
    key = db.insert("orders", {"customer": "c-7", "amount": "12.50", "currency": "EUR"})
    db.read("orders", {"amount": {">=": 10}}, order="-id", limit=20)
    db.update("orders", {"amount": "13.00"}, {"id": key})
    with db.transaction() as t: t.delete("orders", {"id": key})     # all of the block, or none of it

What is read in a ``transaction()`` stays true until it ends, a count, a total or "no such row" too: other changes wait
for it. So a check and the change that rests on it belong in one, and it is kept short.

``db.only(customer="c-7")`` is the same database held to one customer's rows. A wrong call raises ``Refused`` with the
reason in plain words; ``DatabaseError`` says that the database itself did not do it; ``TryAgain``, one of these, that
another change was in the way for 30 seconds or crossed it: nothing was saved, and the whole block is done again.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kdatabase import ACTIONS, Database, DatabaseError, Refused, TryAgain, act
from kdatabase.actions import answer

__all__ = ["ACTIONS", "Database", "DatabaseError", "Refused", "TryAgain", "act", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One action on the database the environment names: ``run(action="read", input={"table": "orders"})``.

    What a request sent goes in ``input``. What the program says goes beside it and cannot be changed by the request:
    ``run(action="read", input=body, only={"customer": "c-7"})``. Where the two differ the call is refused.
    """
    opened: list[Database] = []

    def database() -> Database:
        opened.append(Database())
        return opened[0]

    given = kwargs.pop("input", None)
    try:
        return answer(database, given, kwargs)
    finally:
        for one in opened:
            one.close()
