"""Numbered changes to a product's SQLite file, applied once each, with a checked copy made first.

The whole code is in ``kmigration/`` beside this file. A step is a file in one folder: ``0001_make_orders.sql`` with
statements, or ``0002_fill_totals.py`` with ``up(connection)``. What was applied is recorded in the database itself.

    steps = Migrations("data/app.db", "steps")        # copies go to data/backups
    steps.status()                                     # {"applied": [...], "waiting": [...], "current": 1, "problems": []}
    steps.migrate(try_only=True)                       # runs what waits and takes it all back
    steps.migrate()                                    # when the product starts: all that waits, or nothing
    steps.go_back(steps.copies()[-1])                  # puts a copy back, with the product stopped

When a step fails, ``StepFailed`` says which and why, and that the database is as it was; only when its ``as_it_was`` is
False could that not be done, and it says what to do. Let the product not start. ``Refused`` says what is wrong before
anything is touched, such as a step that was changed after it was applied. A step can take back only what it did in the
database, not a file it wrote or a message it sent.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kmigration import (
    ACTIONS,
    WHERE,
    MigrationError,
    Migrations,
    NotSetUp,
    Refused,
    StepFailed,
    act,
    gather,
)

__all__ = ["ACTIONS", "MigrationError", "Migrations", "NotSetUp", "Refused", "StepFailed", "act", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One action: ``run(action="migrate", database="data/app.db", steps="steps")``, or on what the environment names. What a request sent goes in
    ``input``; what stands beside it is the product's word, and where the two differ the call is refused. Which database and
    which folder of steps, copies and table can only stand beside it: the steps are code, and it runs here."""
    try:
        action, given = gather(kwargs.pop("input", None), kwargs)
    except Refused as error:
        return {"status": error.status, "error": str(error)}
    where = {k: given.pop(k) for k in WHERE if k in given}

    def opens() -> Migrations:
        if not where:
            return Migrations.from_env()
        return Migrations(**{"database": None, "steps": None, **where})

    return act(opens, action, given)
