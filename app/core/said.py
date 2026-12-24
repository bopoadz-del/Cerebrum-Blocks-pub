"""What a request really says, for a block that takes named fields.

A request comes from a page, a form or a model: a field left empty arrives as
null, as "" or as spaces, a list as [null], a number as NaN, the whole input as
a bare number. Read as it comes, null turns into the text "None" and spaces
into a name, and something is done for nobody. ``only_what_is_said`` stands on
a block's ``process`` and hands it only what is said::

    @only_what_is_said
    async def process(self, input_data, params=None): ...

* a field of the input that is null, empty text or spaces is not there, at any
  depth, and neither is such an entry of a list; the block's own check then
  finds it missing. ``keep`` names the fields where null or empty is an answer
  of its own (the value to store, a filter to clear).
* a number that is none (NaN, infinite) is refused, with the field's name.
* an input that is no object is refused; none at all is an empty one, so what
  the program says beside it is still read. ``bare="text"`` takes a bare text
  as that field.

What the program says beside the input is not touched. A block that takes its
fields from there as well says ``beside=True``: they are then heard in the same
way, and a blank that was taken out of the input does not come back through them.
"""

from __future__ import annotations

import functools
import math
from collections.abc import Callable, Iterable
from typing import Any


class NotANumber(ValueError):
    """A field holds NaN or an infinite number; ``str`` is its path."""


def _heard(value: Any, keep: frozenset[str], where: str) -> Any:
    if isinstance(value, float) and not math.isfinite(value):
        raise NotANumber(where or "the input")
    if isinstance(value, dict):
        out = {}
        for name, inner in value.items():
            if name in keep:
                out[name] = inner
            elif not _nothing(heard := _heard(inner, keep, f"{where}.{name}" if where else str(name))):
                out[name] = heard
        return out
    if isinstance(value, (list, tuple)):
        return [heard for at, inner in enumerate(value) if not _nothing(heard := _heard(inner, keep, f"{where}[{at}]"))]
    return value


def _nothing(value: Any) -> bool:
    return value is None or (isinstance(value, str) and not value.strip())


def only_what_is_said(process: Callable[..., Any] | None = None, *, keep: Iterable[str] = (), bare: str | None = None, beside: bool = False) -> Callable[..., Any]:
    if process is None:
        return functools.partial(only_what_is_said, keep=tuple(keep), bare=bare, beside=beside)
    kept = frozenset(keep)

    @functools.wraps(process)
    async def heard(self: Any, input_data: Any = None, params: Any = None, *more: Any, **named: Any) -> Any:
        if _nothing(input_data):
            input_data = {}
        if bare is not None and isinstance(input_data, str):
            input_data = {bare: input_data}
        if not isinstance(input_data, dict):
            return {"status": "error", "error": f"the input is an object of named fields, not {type(input_data).__name__}", "code": 400}
        try:
            input_data = _heard(input_data, kept, "")
            if beside and isinstance(params, dict):
                params = _heard(params, kept, "")
        except NotANumber as where:
            return {"status": "error", "error": f"{str(where)[:80]} is not a number", "code": 400}
        return await process(self, input_data, params, *more, **named)

    return heard
