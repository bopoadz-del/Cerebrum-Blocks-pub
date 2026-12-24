"""One call and its two places.

What the product says stands beside the input; the input may be what a request sent. A field is said in one of the two, or
alike in both. Where they differ the call is refused, for what the product says is not the request's to change. A field that
is not known is refused by its name: left out in silence, a limit is one that nobody keeps. None is nothing said.

A name is compared as a block reads it: with a space around it, in capitals, or in another form of the same letters it is the
same field. Two spellings of one name in one place are refused, for only one of them could count.

Where a file or a folder is, is the program's word. A field of that kind (``places``) is taken beside the input; in it only as
a ``pathlib.Path``, which no request can send.

Every block that takes its calls this way carries this file, so that its folder is whole by itself. It is one file.
"""

from __future__ import annotations

import os
import unicodedata
from collections.abc import Iterable, Mapping, Sequence
from difflib import get_close_matches
from typing import Any


class NotOneCall(ValueError):
    """The two places do not make one call. The message says which field, and why."""


def one_call(inside: Any, beside: Any, takes: Iterable[str] | None = None, same: Sequence[Sequence[str]] = (),
             places: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Every field once, from the input and from what stands beside it. ``takes``: the fields there are, or None when the block
    looks at that itself. ``same``: names of one field, the one it comes back under first. ``places``: the fields that only the
    program can say, each with what can be sent in its stead, or "". A path comes back as text."""
    first = {name: names[0] for names in same for name in names}
    known = None if takes is None else {*takes, *first}
    plain = [plain_name(name) for name in known or ()]
    read = {plain_name(name): name for name in known or () if plain.count(plain_name(name)) == 1}
    if known is None:
        read = {plain_name(name): name for name in places or ()}
    fields: dict[str, Any] = {}
    said: dict[str, tuple[str, int]] = {}
    for words, place in ((beside, 0), (inside, 1)):
        if words is None:
            continue
        if not isinstance(words, Mapping):
            raise NotOneCall(f"the input must be an object, not {type(words).__name__}")
        spelled: dict[str, Any] = {}
        for raw, value in words.items():
            name = raw
            if known is None:
                name = read.setdefault(plain_name(raw), raw)
            elif raw not in known:
                name = read.get(plain_name(raw), raw)
            if name in spelled:
                raise NotOneCall(f"{_shown(name)} is written in two ways, {_shown(spelled[name])!r} and {_shown(raw)!r}: only one can count, so give one")
            spelled[name] = raw
            if known is not None and name not in known:
                like = get_close_matches(plain_name(raw), sorted(known), 1, 0.6)
                raise NotOneCall(f"there is no field {_shown(raw)!r} here" + (f"; did you mean {like[0]!r}?" if like else "")
                                 + f" It takes {', '.join(sorted(known))}")
            if value is None:
                continue
            field = first.get(name, name)
            if places and place and field in places and (wrong := names_a_place(value, places)):
                raise NotOneCall(f"{_shown(name)} {wrong}{places[field]}")
            if places and field in places:
                value = os.fspath(value) if isinstance(value, os.PathLike) else value
            if field in fields and not alike(fields[field], value):
                other, there = said[field]
                both = _shown(name) if other == _shown(name) else f"{_shown(name)} and {other}, one field by two names,"
                raise NotOneCall(f"{both} is said beside the input and differently in it; what the product says is not the request's to change"
                                 if place != there else f"{both} are given and differ")
            fields.setdefault(field, value)
            said.setdefault(field, (_shown(name), place))
    return fields


def plain_name(name: Any) -> str:
    """A field's name as every reader reads it: one form of each letter, small ones, no space around it nor a sign that does
    not show, and one line where words are parted."""
    text = unicodedata.normalize("NFKC", str(name)).casefold()
    text = "".join(c for c in text if c.isspace() or unicodedata.category(c) not in ("Cf", "Cc", "Mn"))
    return "_".join(text.replace("-", " ").split())


def names_a_place(value: Any, places: Mapping[str, str]) -> str:
    """Why the input cannot say this of a field that is the program's, or "". Content is no place: bytes, or an object that
    names none itself."""
    if isinstance(value, Mapping):
        return next((f"holds {_shown(k)}, which {wrong}" for k, v in value.items() if v is not None and plain_name(k) in {plain_name(p) for p in places}
                     and (wrong := names_a_place(v, places))), "")
    if isinstance(value, (list, tuple)):
        return next((wrong for v in value if (wrong := names_a_place(v, places))), "")
    if isinstance(value, os.PathLike) or value is not True and not (isinstance(value, str) and value.strip()):
        return ""  # a path the program gave, or what names nothing: the block itself says what is wrong with it
    return "is the program's to say, beside the input: what a request sends cannot name a file or a folder here, nor have one written over"


def _shown(name: Any) -> str:
    return str(name)[:60]


def alike(one: Any, other: Any) -> bool:
    """The same value. A list and a tuple of the same are, and a path and its text; 1 and true are not."""
    if one is other:
        return True
    one, other = (os.fspath(value) if isinstance(value, os.PathLike) else value for value in (one, other))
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
