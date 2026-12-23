"""What a column may hold, and the check of every value before it is saved or compared.

Exact numbers stay exact in both databases. SQLite has no exact number of its own, so there the figure is kept as its
own digits ("12.50") and compared by value, never as text and never as a binary fraction.
"""

from __future__ import annotations

import json
import math
import re
from datetime import UTC, date, datetime
from decimal import Context, Decimal, InvalidOperation
from functools import lru_cache
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    Column,
    Date,
    DateTime,
    Integer,
    Numeric,
    String,
    Text,
    collate,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.types import JSON, Float, TypeDecorator, UserDefinedType

from .errors import Refused

KINDS = ("text", "integer", "decimal", "boolean", "date", "datetime", "json")
EXACT = "exact_decimal"
WIDE = Context(prec=400)
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,62}")
_NUMBER = re.compile(r"[+-]?(\d+(\.\d*)?|\.\d+)", re.ASCII)
_EXACT_COLUMN = re.compile(r"DECIMAL_TEXT_(\d+)_(\d+)")


def name_of(value: Any, what: str) -> str:
    """A table's or column's name: letters, digits and _ only, so it can never carry SQL."""
    if not isinstance(value, str) or not value.strip():
        raise Refused(f"the {what} needs a name, as text")
    if not _NAME.fullmatch(value) or value.lower().startswith(("sqlite_", "pg_")):
        raise Refused(f"{value[:80]!r} is not a {what} name: use letters, digits and _, 63 at most, no digit first")
    return value


def compare_exact(one: str, two: str) -> int:
    try:
        a, b = Decimal(one), Decimal(two)
    except InvalidOperation:  # a value some other program wrote into the file
        return (one > two) - (one < two)
    return (a > b) - (a < b)


def _one_case(letter: str) -> str:
    for form in (letter.casefold(), letter.lower()):
        if len(form) == 1:
            return form
    return letter


@lru_cache(maxsize=1)
def _cases() -> dict[int, str]:
    """Each letter that has another case, with the one form all its cases share. In every alphabet."""
    return {n: form for n in range(0x20000) if (form := _one_case(chr(n))) != chr(n)}


def same_case(text: str) -> str:
    return text.translate(_cases())


def contains(column: Column, part: str, backend: str) -> Any:
    """The part is in the text, in either case. It does not lean on the database's own lower(): that one knows the
    letters of its locale only, and with the locale C no more than A to Z."""
    part = same_case(part)
    if backend == "sqlite":
        return func.instr(func.same_case(column), part) > 0
    others = {chr(n): form for n, form in _cases().items() if form in part}  # no other letter can make it fit
    return func.strpos(func.translate(collate(column, "C"), "".join(others), "".join(others.values())), part) > 0


class _Named(UserDefinedType):
    cache_ok = True

    def __init__(self, spelled: str) -> None:
        self.spelled = spelled

    def get_col_spec(self, **_: Any) -> str:
        return self.spelled


class ExactDecimal(TypeDecorator):
    """NUMERIC in PostgreSQL; the figure's own digits in SQLite."""

    impl, cache_ok = String, True

    def __init__(self, digits: int, places: int) -> None:
        super().__init__()
        self.digits, self.places = digits, places

    def load_dialect_impl(self, dialect: Any) -> Any:
        if dialect.name == "sqlite":
            return dialect.type_descriptor(_Named(f"DECIMAL_TEXT_{self.digits}_{self.places} COLLATE {EXACT}"))
        return dialect.type_descriptor(Numeric(self.digits, self.places))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return format(value, "f") if value is not None and dialect.name == "sqlite" else value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return None if value is None else Decimal(value)


class UtcTime(TypeDecorator):
    """A moment. Saved in UTC and given back in UTC; SQLite itself would drop the zone."""

    impl, cache_ok = DateTime, True

    def load_dialect_impl(self, dialect: Any) -> Any:
        return dialect.type_descriptor(_Named("UTC_DATETIME") if dialect.name == "sqlite" else DateTime(timezone=True))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        if value is None or dialect.name != "sqlite":
            return value
        return value.astimezone(UTC).replace(tzinfo=None).isoformat(" ", "microseconds")

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        if isinstance(value, str):
            return datetime.fromisoformat(value).replace(tzinfo=UTC)
        return value.astimezone(UTC) if value is not None else None


class JsonValue(TypeDecorator):
    impl, cache_ok = Text, True

    def load_dialect_impl(self, dialect: Any) -> Any:
        return dialect.type_descriptor(_Named("JSON_TEXT") if dialect.name == "sqlite" else JSONB(none_as_null=True))

    def process_bind_param(self, value: Any, dialect: Any) -> Any:
        return json.dumps(value, ensure_ascii=False) if value is not None and dialect.name == "sqlite" else value

    def process_result_value(self, value: Any, dialect: Any) -> Any:
        return json.loads(value) if value is not None and dialect.name == "sqlite" else value


def _whole(value: Any, low: int, high: int, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
        raise Refused(f"{what} must be a whole number from {low} to {high}")
    return value


def make_columns(given: Any) -> list[Column]:
    """The columns of a new table. ``{"name": "text", "price": {"type": "decimal", "places": 2, "required": True}}``"""
    if not isinstance(given, dict) or not given:
        raise Refused('the columns must be an object such as {"name": "text", "price": {"type": "decimal", "places": 2}}')
    columns, seen = [], set()
    for name, spec in given.items():
        name_of(name, "column")
        if name.lower() in seen:
            raise Refused(f"two columns are named {name!r}, the letters' case aside")
        seen.add(name.lower())
        spec = {"type": spec} if isinstance(spec, str) else spec
        if not isinstance(spec, dict):
            raise Refused(f"column {name!r} needs a type: one of {', '.join(KINDS)}")
        extra = set(spec) - {"type", "places", "digits", "required", "unique", "key"}
        if extra:
            raise Refused(f"column {name!r} has {sorted(map(str, extra))}, which is not known")
        kind = spec.get("type").strip().lower() if isinstance(spec.get("type"), str) else None
        if kind not in KINDS:
            raise Refused(f"column {name!r} has no known type: use one of {', '.join(KINDS)}")
        flags = {f: spec.get(f, False) for f in ("required", "unique", "key")}
        if any(not isinstance(v, bool) for v in flags.values()):
            raise Refused(f"column {name!r}: required, unique and key are true or false")
        if kind == "decimal":
            if "places" not in spec:
                raise Refused(f"column {name!r}: say how many places after the point it keeps, as \"places\"")
            digits = _whole(spec.get("digits", 28), 1, 100, f"column {name!r}: digits")
            sql: Any = ExactDecimal(digits, _whole(spec["places"], 0, digits, f"column {name!r}: places"))
        elif {"places", "digits"} & set(spec):
            raise Refused(f"column {name!r}: places and digits are for a decimal")
        else:
            sql = {"text": Text(), "integer": BigInteger().with_variant(Integer(), "sqlite"), "boolean": Boolean(),
                   "date": Date(), "datetime": UtcTime(), "json": JsonValue()}[kind]
        if kind == "json" and (flags["unique"] or flags["key"]):
            raise Refused(f"column {name!r}: json cannot be unique or the key")
        made_by_database = name == "id" and kind == "integer"
        key = flags["key"] or made_by_database
        columns.append(Column(name, sql, primary_key=key, nullable=not (flags["required"] or key),
                              unique=flags["unique"] or None, autoincrement=made_by_database))
    keys = [c.name for c in columns if c.primary_key]
    if len(keys) > 1:
        raise Refused(f"one column is the key, not {len(keys)}: {', '.join(keys)}")
    if not keys:
        if "id" in seen:
            raise Refused('column "id" is the key: make it an integer, which the database numbers, or give it "key": true')
        columns.insert(0, Column("id", BigInteger().with_variant(Integer(), "sqlite"), primary_key=True, autoincrement=True))
    return columns


def spelled_type(declared: str) -> Any:
    """The type of a column this block made in SQLite, from how it is spelled there; None for any other."""
    exact = _EXACT_COLUMN.fullmatch(declared)
    if exact:
        return ExactDecimal(int(exact[1]), int(exact[2]))
    return {"UTC_DATETIME": UtcTime(), "JSON_TEXT": JsonValue()}.get(declared)


def postgres_type(found: Any) -> Any:
    """The same for PostgreSQL, whose own types say it."""
    if isinstance(found, Numeric) and not isinstance(found, Float) and found.precision is not None:
        return ExactDecimal(found.precision, found.scale or 0)
    if isinstance(found, DateTime) and found.timezone:
        return UtcTime()
    return JsonValue() if isinstance(found, JSONB) else None


def kind_of(column: Column) -> str:
    """One of KINDS, or "other" for a column another program made with a type this block does not check."""
    for sql, kind in ((ExactDecimal, "decimal"), (UtcTime, "datetime"), (JsonValue, "json"), (Boolean, "boolean"),
                      (Integer, "integer"), (Date, "date")):
        if isinstance(column.type, sql):
            return kind
    return "text" if isinstance(column.type, String) and not isinstance(column.type, JSON) else "other"


def described(column: Column) -> dict[str, Any]:
    told: dict[str, Any] = {"type": kind_of(column), "required": not column.nullable, "key": column.primary_key}
    if isinstance(column.type, ExactDecimal):
        told.update(digits=column.type.digits, places=column.type.places)
    return told


def number(value: Any, what: str) -> Decimal:
    """An exact number from a Decimal, a whole number, its digits as text, or a float as it is written."""
    if isinstance(value, float) and math.isfinite(value):
        value = Decimal(repr(value))
    elif isinstance(value, str) and _NUMBER.fullmatch(value.strip()) or isinstance(value, int) and not isinstance(value, bool):
        value = Decimal(value)
    if not isinstance(value, Decimal) or not value.is_finite():
        raise Refused(f"{what} takes a number, such as 12.50")
    if len(value.as_tuple().digits) > 200:
        raise Refused(f"{what}: the number has too many digits")
    return value


def checked(column: Column, value: Any, saving: bool) -> Any:
    """The value as the column takes it, or a refusal that names the column."""
    kind, what = kind_of(column), f"column {column.name!r}"
    if value is None:
        if saving and not column.nullable:
            raise Refused(f"{what} is required")
        return None
    if kind == "text":
        if not isinstance(value, str):
            raise Refused(f"{what} takes text, not {type(value).__name__}")
        if saving and not column.nullable and not value.strip():
            raise Refused(f"{what} is required and must not be blank")
        if "\x00" in value or not value.isascii() and any("\ud800" <= c <= "\udfff" for c in value):
            raise Refused(f"{what}: the text holds a character that cannot be saved")
    elif kind == "integer":
        if isinstance(value, bool) or not isinstance(value, int):
            raise Refused(f"{what} takes a whole number, not {type(value).__name__}")
        if not -(2**63) <= value < 2**63:
            raise Refused(f"{what}: the number is out of range")
    elif kind == "decimal":
        value = number(value, what)
        if saving:
            digits, places = column.type.digits, column.type.places
            if value.normalize(WIDE).as_tuple().exponent < -places:
                raise Refused(f"{what} keeps {places} places after the point, and {value} has more: round it first")
            if value and value.adjusted() >= digits - places:
                raise Refused(f"{what}: the number is out of range, {digits - places} digits before the point at most")
            value = abs(value) if not value else value
            value = value.quantize(Decimal(1).scaleb(-places), context=WIDE)
    elif kind == "boolean":
        if not isinstance(value, bool):
            raise Refused(f"{what} takes true or false")
    elif kind == "date":
        value = _moment(value, date, what, "a date such as 2026-01-31")
        if isinstance(value, datetime):
            raise Refused(f"{what} takes a date without a time")
    elif kind == "datetime":
        value = _moment(value, datetime, what, "a time with its zone, such as 2026-01-31T09:00:00+03:00")
        if value.tzinfo is None:
            raise Refused(f"{what}: the time does not say its zone; add it, such as +03:00 or Z")
        try:
            value = value.astimezone(UTC)
        except OverflowError:
            raise Refused(f"{what}: the time is out of range") from None
    elif kind == "json":
        try:
            json.dumps(value, allow_nan=False, ensure_ascii=False).encode("utf-8")
        except (TypeError, ValueError, RecursionError) as error:
            raise Refused(f"{what} takes what JSON can hold: {error}") from None
    return value


def _moment(value: Any, kind: type, what: str, show: str) -> Any:
    if isinstance(value, str):
        try:
            return kind.fromisoformat(value.strip())
        except ValueError:
            raise Refused(f"{what} takes {show}") from None
    if not isinstance(value, kind):
        raise Refused(f"{what} takes {show}")
    return value
