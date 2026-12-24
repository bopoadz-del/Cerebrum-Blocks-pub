"""A question in OData's own words. Every name is checked and every value is quoted, so no value can change the question."""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote
from uuid import UUID

from .errors import Refused

VERSIONS = ("2", "4")
COMPARE = ("eq", "ne", "gt", "ge", "lt", "le")
_FIELD = re.compile(r"[A-Za-z_]\w*(/[A-Za-z_]\w*)*", re.ASCII)
_ENTITY = re.compile(r"[A-Za-z_]\w*", re.ASCII)
_STEP = re.compile(r"[\w;=~-][\w.;=~-]*", re.ASCII)
#: How a value that JSON has no kind for is given: {"decimal": "12.50"}.
_KINDS = {"decimal": Decimal, "date": date.fromisoformat, "datetime": datetime.fromisoformat, "guid": UUID}


def spoken(version: Any) -> str:
    """The version as "2" or "4", also from a number; "" when it is not said."""
    said = str(version) if isinstance(version, int) and not isinstance(version, bool) else "" if version is None else version
    if not isinstance(said, str) or said.strip() not in ("", *VERSIONS):
        raise Refused(f"the version of OData is 2 or 4, not {version!r}")
    return said.strip()


def path(service: Any, entity: Any) -> str:
    if not isinstance(service, str) or not (steps := [s for s in service.split("/") if s]) or not all(map(_STEP.fullmatch, steps)):
        raise Refused(f"service is the path of the service at the host, such as sap/opu/odata/sap/NAME, not {service!r}")
    if not isinstance(entity, str) or not _ENTITY.fullmatch(entity):
        raise Refused(f"entity is the name of an entity set of the service, not {entity!r}")
    return "/".join([*steps, entity])


def options(version: str, select: Any, where: Any, order: Any, top: Any, expand: Any) -> str:
    out = {"$select": ",".join(_fields("select", select)), "$expand": ",".join(_fields("expand", expand)),
           "$filter": condition(where, version), "$orderby": ",".join(_order(o) for o in _list("order", order))}
    if top is not None:
        if not isinstance(top, int) or isinstance(top, bool) or top < 1:
            raise Refused(f"top is a number of rows, from 1, not {top!r}")
        out["$top"] = str(top)
    return "&".join(f"{name}=" + quote(value, safe="$',()/:") for name, value in out.items() if value)


def _list(what: str, given: Any) -> Sequence[Any]:
    if given is None:
        return ()
    if isinstance(given, str) or not isinstance(given, Sequence):
        raise Refused(f"{what} is a list of field names, not {given!r}")
    return given


def _field(name: Any) -> str:
    if not isinstance(name, str) or not _FIELD.fullmatch(name):
        raise Refused(f"{name!r} is no field name")
    return name


def _fields(what: str, given: Any) -> list[str]:
    return [_field(name) for name in _list(what, given)]


def _order(name: Any) -> str:
    down = isinstance(name, str) and name.startswith("-")
    return f"{_field(name[1:] if down else name)} {'desc' if down else 'asc'}"


def condition(where: Any, version: str) -> str:
    """``{"CompanyCode": "1000", "Amount": {"ge": Decimal("5")}}``: all of it has to hold."""
    if where is None:
        return ""
    if not isinstance(where, Mapping):
        raise Refused('where is an object: a value for each field, or a comparison such as {"ge": 5}')
    parts = []
    for name, wanted in where.items():
        field = _field(name)
        if isinstance(wanted, Mapping) and not (len(wanted) == 1 and set(wanted) <= set(_KINDS)):
            if not wanted:
                raise Refused(f"the comparison for {field} is empty")
            parts += [_compare(field, how, value, version) for how, value in wanted.items()]
        else:
            parts.append(_compare(field, "eq", wanted, version))
    return " and ".join(parts)


def _compare(field: str, how: Any, value: Any, version: str) -> str:
    if how in COMPARE:
        return f"{field} {how} {literal(value, version)}"
    if how == "in":
        if isinstance(value, str) or not isinstance(value, Sequence) or not value:
            raise Refused(f"the list of values for {field} is empty or no list")
        return "(" + " or ".join(f"{field} eq {literal(v, version)}" for v in value) + ")"
    if how in ("startswith", "contains"):
        if not isinstance(value, str) or not value:
            raise Refused(f"{how} for {field} needs a text")
        text = literal(value, version)
        if how == "contains" and _known(version) == "2":
            return f"substringof({text},{field})"
        return f"{how}({field},{text})"
    raise Refused(f"{how!r} is no comparison; there are {', '.join(COMPARE)}, in, startswith and contains")


def _known(version: str) -> str:
    if version not in VERSIONS:
        raise Refused("a date, a decimal or a part of a text is written differently in OData 2 and 4: say which version the service speaks")
    return version


def literal(value: Any, version: str) -> str:  # one line for each kind of value
    """A value as OData writes it. A quote mark inside a text is doubled, which is the standard's way."""
    if isinstance(value, Mapping):
        value = _typed(value)
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int):
        return str(value)
    if isinstance(value, str):
        if any("\ud800" <= c <= "\udfff" for c in value):
            raise Refused(f"{value!r} holds half a character")
        return "'" + value.replace("'", "''") + "'"
    if isinstance(value, float):
        raise Refused(f"{value!r} is not exact: give an amount as a decimal")
    if isinstance(value, Decimal) and value.is_finite():
        return f"{value:f}" + ("M" if _known(version) == "2" else "")
    if isinstance(value, UUID):
        return f"guid'{value}'" if _known(version) == "2" else str(value)
    if isinstance(value, datetime):
        return _time(value, _known(version))
    if isinstance(value, date):
        return f"datetime'{value.isoformat()}T00:00:00'" if _known(version) == "2" else value.isoformat()
    raise Refused(f"{value!r} is no value to compare with")


def _time(value: datetime, version: str) -> str:
    if value.tzinfo is not None:
        try:
            text = value.astimezone(UTC).replace(tzinfo=None).isoformat() + "Z"
        except OverflowError:
            raise Refused(f"{value.isoformat()} is out of range") from None
        return f"datetimeoffset'{text}'" if version == "2" else text
    if version == "4":
        raise Refused("a time needs its time zone in OData 4")
    return f"datetime'{value.isoformat()}'"


def _typed(value: Mapping[str, Any]) -> Any:
    kind, text = next(iter(value.items()), (None, None))
    if len(value) != 1 or kind not in _KINDS or not isinstance(text, str):
        raise Refused(f"{dict(value)!r} is no value; a kind is given as one of {', '.join(_KINDS)} with a text")
    try:
        return _KINDS[kind](text)
    except (ValueError, InvalidOperation):
        raise Refused(f"{text!r} is no {kind}") from None
