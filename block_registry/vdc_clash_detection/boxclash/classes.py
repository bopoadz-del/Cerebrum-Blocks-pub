"""Which IFC class is a kind of which other: IfcDuctSegment is an IfcFlowSegment, and so an IfcDistributionElement.

The tree is that of IfcProduct in the published schemas IFC2x3, IFC4 and IFC4.3, in ``ifc_classes.json``: each class with the
one right above it (two, where the schemas differ).
"""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

_ABOVE: dict[str, list[str]] = json.loads((Path(__file__).resolve().parent / "ifc_classes.json").read_text(encoding="utf-8"))
#: A model file writes its classes in capitals.
_NAMES = {name.casefold(): name for name in ("IfcProduct", *_ABOVE)}


@lru_cache(maxsize=None)
def kinds_of(name: Any) -> frozenset[str]:
    """The class and every class it is a kind of; empty for a name that is no IFC class of a thing with a place."""
    own = _NAMES.get(name.strip().casefold()) if isinstance(name, str) else None
    if own is None:
        return frozenset()
    found, waiting = set(), [own]
    while waiting:
        one = waiting.pop()
        if one not in found:
            found.add(one)
            waiting += _ABOVE.get(one, [])
    return frozenset(found)
