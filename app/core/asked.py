"""What a call asks of a block that does several things and keeps records.

The input and what the program says beside it are made one call. A field this block does not know is refused by its name, and so is one
the input gives to an action that has no use for it: left out in silence, it is a condition that nobody keeps. What the program says
beside the input for every call may be of no use to one action; that is no fault.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable, Mapping
from datetime import date
from typing import Any

from app.core.one_call import one_call, plain_name
from app.core.said import _heard

_ONE_FIELD = (("action", "operation"),)
_DAY = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def asked(inside: Mapping[str, Any], beside: Mapping[str, Any] | None, takes: Mapping[str, Iterable[str]],
          always: Iterable[str] = ()) -> tuple[str, dict[str, Any], dict[str, Any]]:
    """``(action, every field of the call, what of it the program said beside the input)``. ``takes`` names the fields of each action,
    ``always`` those of all of them. ``operation`` is another name for ``action``."""
    known = {"action", "operation", *always, *(name for names in takes.values() for name in names)}
    program = one_call({}, _heard({k: v for k, v in (beside or {}).items() if k != "input"}, frozenset(), ""), known, _ONE_FIELD)
    said = one_call(inside, program, known, _ONE_FIELD)
    action = str(said.pop("action", "")).strip().lower()
    if action not in takes:
        raise ValueError(f"action says what is wanted, one of: {', '.join(takes)}" + (f"; there is no {action[:40]!r}" if action else ""))
    fits = {"action", "operation", *always, *takes[action]}
    names = {plain_name(name): name for name in known}
    idle = sorted(name for raw in inside if inside[raw] is not None and (name := names[plain_name(raw)]) not in fits)
    if idle:
        raise ValueError(f"{action} has no use for {', '.join(idle)}; it takes {', '.join(sorted(fits - {'action', 'operation'}))}")
    return action, {k: v for k, v in said.items() if k in fits}, {k: v for k, v in program.items() if k in fits}


def text(value: Any, name: str, most: int = 200, lines: bool = False) -> str:
    """A name, a number or a code as it is written, less the space around it; ``lines``: a note, which may have several."""
    if value is None or isinstance(value, str) and not value.strip():
        raise ValueError(f"{name} is needed")
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        raise ValueError(f"{name} must be a text, not {type(value).__name__}")
    found = str(value).strip()
    if len(found) > most:
        raise ValueError(f"{name} is longer than {most} characters")
    if any(unicodedata.category(c) == "Cc" and not (lines and c in "\n\r\t") for c in found):
        raise ValueError(f"{name} holds a character that is no part of a text")
    return found


def day(value: Any, name: str) -> str:
    """A day as it is written, YYYY-MM-DD; days written so are in order as they stand."""
    if value is None:
        raise ValueError(f"{name} is needed, as YYYY-MM-DD")
    if type(value) is date:
        return value.isoformat()
    if isinstance(value, str) and _DAY.fullmatch(value.strip()):
        try:
            return date.fromisoformat(value.strip()).isoformat()
        except ValueError:
            pass
    raise ValueError(f"{name} must be a day as YYYY-MM-DD, not {str(value)[:40]!r}")


def same(one: str, other: str) -> bool:
    """Two names of one person or one thing: capitals and spaces make no other."""
    return " ".join(one.split()).casefold() == " ".join(other.split()).casefold()


def rows(value: Any, name: str, least: int = 1) -> list[dict[str, Any]]:
    """A list of objects, each one."""
    if not isinstance(value, (list, tuple)) or len(value) < least:
        raise ValueError(f"{name} must be a list" + (" with something in it" if least else ""))
    for at, row in enumerate(value, 1):
        if not isinstance(row, Mapping):
            raise ValueError(f"{name}: number {at} must be an object of named fields, not {type(row).__name__}")
    return [dict(row) for row in value]


def only(row: Mapping[str, Any], fields: Iterable[str], where: str) -> None:
    """A field of a row that nobody reads is refused, not dropped."""
    fields = tuple(fields)
    strange = sorted(str(name)[:60] for name in row if name not in fields)
    if strange:
        raise ValueError(f"{where} has {', '.join(strange)}, which is no field of it; it takes {', '.join(fields)}")
