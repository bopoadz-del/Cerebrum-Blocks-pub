"""The same, asked by name, with plain values in and out."""

from __future__ import annotations

import sqlite3
from collections.abc import Callable
from inspect import signature
from typing import Any

from .errors import MigrationError, Refused, StepFailed
from .migrations import Migrations
from .onecall import NotOneCall, one_call, plain_name


def _migrate(m: Migrations, to_version: Any = None, dry_run: Any = False) -> dict[str, Any]:
    if not isinstance(dry_run, bool):
        raise Refused(f"dry_run is true or false, not {dry_run!r}")
    out = m.migrate(to_version, dry_run)
    return {**out, "migrations_run": 0 if dry_run else len(out["applied"])}


def _list_pending(m: Migrations) -> dict[str, Any]:
    waiting = m.status()["waiting"]
    return {"waiting": waiting, "count": len(waiting)}


def _verify(m: Migrations) -> dict[str, Any]:
    now, damage = m.status(), m.damage()
    problems = [*now["problems"], *([damage] if damage else [])]
    return {"valid": not problems, "problems": problems, "checked": len(now["applied"]) + len(now["waiting"]),
            **({"passed_over": now["passed_over"]} if now["passed_over"] else {})}


#: Where the files are. A folder of steps is code that runs here, so a request can name none of these.
WHERE = ("database", "steps", "copies", "table")

ACTIONS: dict[str, Callable[..., dict[str, Any]]] = {
    "migrate": _migrate,
    "status": lambda m: {**m.status(), "copies": m.copies(), "other_copies": m.other_copies()},
    "list_pending": _list_pending,
    "verify": _verify,
    "rollback": lambda m, copy=None: m.go_back(copy),
    "force_version": lambda m, to_version=None: m.adopt(to_version),
    "create_migration": lambda m, name=None, kind="sql": {"created": m.new_step(name, kind).name},
}


def _strange(action: str, given: dict[Any, Any]) -> list[str]:
    """The fields the action does not have. What an action works on is its first parameter and no field, whatever it is called."""
    takes = list(signature(ACTIONS[action]).parameters)[1:]
    return [repr(str(name)[:60]) for name in given if name not in takes]


def gather(inside: Any, beside: Any) -> tuple[Any, dict[str, Any]]:
    """``(action, fields)`` of a call. ``inside`` is the input, which may be what a request sent; ``beside`` is what the product
    says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, dict):
        raise Refused("the input has to be an object with an action")
    # by the name as one_call reads it: "Steps" is steps, and a program that says None of it has said nothing
    sent, said = ({plain_name(name) for name, value in (words or {}).items() if value is not None} for words in (inside, beside))
    if alone := [name for name in WHERE if name in sent and name not in said]:
        raise Refused(f"{' and '.join(alone)} cannot stand in the input: which database, and whose code runs on it, is the product's to say, beside the input")
    try:
        given = one_call(inside, beside)
    except NotOneCall as exc:
        raise Refused(str(exc)) from None
    return given.pop("action", None), given


def act(opens: Callable[[], Migrations], action: Any, given: Any) -> dict[str, Any]:
    """The answer has ``status``: ok, refused, unavailable when a setting is missing, or error."""
    try:
        if not isinstance(given, dict):
            raise Refused("the input has to be an object with an action")
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"action has to be one of {', '.join(ACTIONS)}")
        given = {k: v for k, v in given.items() if k != "action"}
        migrations = opens()
        if strange := _strange(action, given):
            raise Refused(f"{action} does not take {', '.join(strange)}")
        return {"status": "ok", **ACTIONS[action](migrations, **given)}
    except StepFailed as error:
        return {"status": error.status, "error": str(error), "failed_version": error.step, "copy": error.copy, "kept": error.kept,
                "as_it_was": error.as_it_was, "applied": []}
    except MigrationError as error:
        return {"status": error.status, "error": str(error)}
    except (sqlite3.Error, OSError) as error:  # a damaged file, a full disk, a folder that may not be read
        return {"status": "error", "error": f"the database or a folder cannot be used: {error}"}
