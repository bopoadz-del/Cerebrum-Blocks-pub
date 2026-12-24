"""The same calls by name, with an object in and an object of plain JSON values out.

What a request sent goes in ``input``. What the program itself says goes beside it, such as whose rows they are:
``run(action="read", input=body, only={"customer": "c-7"})``. Nothing given is dropped: it is used, or the call is refused.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from .errors import DatabaseError, Refused, TryAgain
from .store import Database

#: Each action, and what it reads from the object it is given.
ACTIONS = {
    "create_table": ("table", "schema", "unique"),
    "insert": ("table", "values"),
    "read": ("table", "where", "order", "limit", "offset"),
    "update": ("table", "values", "where"),
    "delete": ("table", "where"),
    "count": ("table", "where"),
    "total": ("table", "column", "per", "where"),
    "list_tables": (),
    "describe": ("table",),
    "query": ("sql", "params"),
    "health": (),
}


def _plain(value: Any) -> Any:
    if isinstance(value, Decimal):
        return format(value, "f")  # digits as text: a JSON number would be read as a binary fraction
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return [_plain(v) for v in value] if isinstance(value, (list, tuple)) else value


def gather(data: Any, beside: Any) -> tuple[Any, Any]:
    """The action and its one object, from the input and what the program says beside it. Two that differ are refused."""
    said = {} if beside is None else beside
    if not isinstance(said, dict):
        raise Refused(f"what stands beside the input must be an object, not {type(said).__name__}")
    if said.get("action") is None:
        said = {k: v for k, v in said.items() if k != "action"}
    if data is None:
        data = {}
    if not isinstance(data, dict):
        return said.get("action"), data  # refused by check, with the reason
    for name in data.keys() & said.keys():
        if type(data[name]) is not type(said[name]) or data[name] != said[name]:
            raise Refused(f"{_shown(name)} is given twice, in the input and beside it, and they differ")
    both = {**data, **said}
    return both.pop("action", None), both


def _shown(name: Any) -> str:
    return str(name)[:60].encode("utf-8", "backslashreplace").decode("utf-8")


def answer(open_database: Callable[[], Database], data: Any, beside: Any) -> dict[str, Any]:
    """Do one action and always answer: ``status`` "error" with the reason, and ``try_again`` when it may be done again."""
    try:
        action, given = gather(data, beside)
        check(action, given)  # before anything is opened
        return act(open_database(), action, given)
    except TryAgain as error:
        return {"status": "error", "error": str(error), "try_again": True}
    except (Refused, DatabaseError) as error:
        return {"status": "error", "error": str(error)}


def check(action: Any, data: Any) -> dict[str, Any]:
    """The action's own object, or a refusal; nothing is opened yet."""
    if not isinstance(action, str) or not action.strip():
        raise Refused(f"say which action: one of {', '.join(ACTIONS)}")
    if action not in ACTIONS:
        raise Refused(f"Unknown action {action[:60]!r}: use one of {', '.join(ACTIONS)}")
    if data is None:
        data = {}
    if not isinstance(data, dict):
        raise Refused(f"the input must be an object, not {type(data).__name__}")
    unknown = [_shown(k) for k in data if k not in (*ACTIONS[action], "action", "only")]
    if unknown:
        raise Refused(f"{action} does not take {', '.join(sorted(unknown))}; it takes {', '.join(ACTIONS[action]) or 'nothing'}")
    return {k: v for k, v in data.items() if k != "action"}


def act(database: Database, action: Any, data: Any = None) -> dict[str, Any]:
    """Do one action. A refusal is raised; an answer always has ``status`` "ok"."""
    given = check(action, data)
    if "only" in given:  # named and empty is a customer that is missing, never "all of them"
        only = given.pop("only")
        if not isinstance(only, dict) or any(not isinstance(k, str) for k in only):
            raise Refused('only must be an object such as {"customer": "c-7"}')
        database = database.only(**only)
    return {"status": "ok", **_plain(_do(database, action, given))}


def _do(db: Database, action: str, given: dict[str, Any]) -> dict[str, Any]:
    table = given.get("table")
    where = given.get("where")
    if action == "create_table":
        return {"created": db.create_table(table, given.get("schema"), given.get("unique")), "table": table}
    if action == "insert":
        values = given.get("values")
        if isinstance(values, list):
            ids = db.insert_many(table, values)
            return {"inserted": True, "ids": ids, "rows_affected": len(ids)}
        return {"inserted": True, "id": db.insert(table, values), "rows_affected": 1}
    if action == "read":
        rows = db.read(table, where, given.get("order"), given.get("limit"), given.get("offset", 0))
        return {"rows": rows, "count": len(rows), "columns": list(db.columns(table))}
    if action == "update":
        changed = db.update(table, given.get("values"), where)
        return {"updated": changed > 0, "rows_affected": changed}
    if action == "delete":
        removed = db.delete(table, where)
        return {"deleted": removed > 0, "rows_affected": removed}
    if action == "count":
        return {"count": db.count(table, where)}
    if action == "total":
        return {"totals": db.total(table, given.get("column"), given.get("per"), where)}
    if action == "describe":
        return {"table": table, "columns": db.columns(table)}
    if action == "query":
        rows = db.query(given.get("sql"), given.get("params"))
        return {"rows": rows, "count": len(rows), "columns": list(rows[0]) if rows else []}
    tables = db.list_tables()
    return {"healthy": True, "backend": db.backend} if action == "health" else {"tables": tables, "count": len(tables)}
