"""What the product says, and what a request may only ask.

The product speaks beside the input or in the block's config; the input may be what a request sent. Two things are never
the request's to choose: which file outside the product's folder is opened, and the terms (a rate, a price, a limit) the
product has set.
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from decimal import Decimal, InvalidOperation
from typing import Any

from app.core.one_call import NotOneCall, alike

#: The folder requests may name files in: said beside the input, in the config, or LOCAL_DRIVE_ROOT or DATA_DIR, where the Store
#: keeps uploads.
FOLDER = "files_dir"


class NotOpened(ValueError):
    """The file was not opened. The message says why, and what the product can do."""


def product_source(inside: Any, beside: Mapping | None, ways: Iterable[str]) -> dict[str, Any]:
    """The file (or address, or content) the product itself names beside the input, by any of its ``ways``; empty when it
    names none. The input may repeat it. One that names another is refused, by whichever name it says it."""
    ways = tuple(ways)
    mine = {way: beside[way] for way in ways if beside.get(way)} if isinstance(beside, Mapping) else {}
    if not mine:
        return {}
    if isinstance(inside, Mapping):
        other = next((way for way in ways if inside.get(way) and not (way in mine and alike(mine[way], inside[way]))
                      and not any(alike(value, inside[way]) for value in mine.values())), None)
    else:
        other = "the input" if inside and not any(alike(value, inside) for value in mine.values()) else None
    if other:
        raise NotOneCall(f"{next(iter(mine))} is said beside the input and {other} names another in it; which one is read is not the request's to change")
    return mine


def in_folder(path: Any, beside: Mapping | None, config: Mapping | None) -> str:
    """The full path of a file that a request names: only one inside the product's folder."""
    if not isinstance(path, (str, os.PathLike)) or not str(path).strip() or "\0" in str(path):
        raise NotOpened("the file must be named by its path")
    folder = (beside or {}).get(FOLDER) or (config or {}).get(FOLDER) or os.environ.get("LOCAL_DRIVE_ROOT") or os.environ.get("DATA_DIR") or "./data"
    root = os.path.realpath(str(folder))
    for full in (os.path.realpath(os.path.join(root, str(path))), os.path.realpath(str(path))):
        if _under(full, root) and os.path.exists(full):
            return full
    if _under(os.path.realpath(os.path.join(root, str(path))), root):
        raise NotOpened(f"File not found: {path}")
    raise NotOpened(f"{path} is outside the folder files are opened in here; name the folder with {FOLDER} beside the input or in the "
                    "config (or DATA_DIR), or name the file itself beside the input")


def _under(full: str, root: str) -> bool:
    full, root = os.path.normcase(full), os.path.normcase(root)
    return full.startswith(root.rstrip(os.sep) + os.sep)


def terms(inside: Any, beside: Mapping | None, config: Mapping | None, names: Iterable[str]) -> dict[str, Any]:
    """The terms of a call. Where the product has set any of them (beside the input or in the config), its own are all there
    are: one that the request says differently, or adds, is refused. Where it set none, they are the call's own input."""
    names = tuple(names)
    beside = beside if isinstance(beside, Mapping) else {}
    inside = inside if isinstance(inside, Mapping) else {}
    product = {name: config.get(name) for name in names if config and config.get(name) is not None}
    product.update({name: beside[name] for name in names if beside.get(name) is not None})
    asked = {name: inside[name] for name in names if inside.get(name) is not None}
    if not product:
        return asked
    for name, value in asked.items():
        if name not in product:
            raise NotOneCall(f"{name} is not among the terms the product set ({', '.join(sorted(product))}), and is not the request's to add")
        if not _same(product[name], value):
            raise NotOneCall(f"{name} is set by the product and differs in the input; it is not the request's to change")
    return product


def _same(one: Any, other: Any) -> bool:
    if alike(one, other):
        return True
    try:
        return not isinstance(one, bool) and not isinstance(other, bool) and Decimal(str(one)) == Decimal(str(other))
    except (InvalidOperation, ValueError):
        return False


def number(value: Any, name: str) -> Decimal:
    """An exact, finite number. A text that holds more than the number is not guessed at."""
    try:
        if isinstance(value, bool):
            raise ValueError
        found = Decimal(str(value).strip())
        if not found.is_finite():
            raise ValueError
    except (InvalidOperation, ValueError):
        raise ValueError(f"{name} must be a number, not {str(value)[:40]!r}") from None
    return found
