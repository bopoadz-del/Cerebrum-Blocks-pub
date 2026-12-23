"""One call and its two places.

What the product says stands beside the input; the input may be what a request sent. A field is said in one of the two, or
alike in both. Where they differ the call is refused, for what the product says is not the request's to change. A field that
is not known is refused by its name: left out in silence, a limit is one that nobody keeps. None is nothing said.

Every block that takes its calls this way carries this file, so that its folder is whole by itself. It is one file.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from difflib import get_close_matches
from typing import Any


class NotOneCall(ValueError):
    """The two places do not make one call. The message says which field, and why."""


def one_call(inside: Any, beside: Any, takes: Iterable[str] | None = None, same: Sequence[Sequence[str]] = ()) -> dict[str, Any]:
    """Every field once, from the input and from what stands beside it. ``takes``: the fields there are, or None when the block
    looks at that itself. ``same``: names of one field, the one it comes back under first."""
    first = {name: names[0] for names in same for name in names}
    known = None if takes is None else {*takes, *first}
    fields: dict[str, Any] = {}
    said: dict[str, tuple[str, int]] = {}
    for words, place in ((beside, 0), (inside, 1)):
        if words is None:
            continue
        if not isinstance(words, Mapping):
            raise NotOneCall(f"the input must be an object, not {type(words).__name__}")
        for name, value in words.items():
            if known is not None and name not in known:
                like = get_close_matches(str(name), sorted(known), 1, 0.6)
                raise NotOneCall(f"there is no field {str(name)[:60]!r} here" + (f"; did you mean {like[0]!r}?" if like else "")
                                 + f" It takes {', '.join(sorted(known))}")
            if value is None:
                continue
            field = first.get(name, name)
            if field in fields and not alike(fields[field], value):
                other, there = said[field]
                both = str(name)[:60] if other == name else f"{str(name)[:60]} and {other}, one field by two names,"
                raise NotOneCall(f"{both} is said beside the input and differently in it; what the product says is not the request's to change"
                                 if place != there else f"{both} are given and differ")
            fields.setdefault(field, value)
            said.setdefault(field, (str(name)[:60], place))
    return fields


def alike(one: Any, other: Any) -> bool:
    """The same value. A list and a tuple of the same are; 1 and true are not."""
    if one is other:
        return True
    if isinstance(one, bool) or isinstance(other, bool):
        return isinstance(one, bool) and isinstance(other, bool) and one == other
    if isinstance(one, Mapping) and isinstance(other, Mapping):
        return one.keys() == other.keys() and all(alike(value, other[name]) for name, value in one.items())
    if isinstance(one, (list, tuple)) and isinstance(other, (list, tuple)):
        return len(one) == len(other) and all(alike(a, b) for a, b in zip(one, other))
    try:
        return bool(one == other)
    except Exception:  # noqa: BLE001 - two things that cannot be compared are not alike
        return False
