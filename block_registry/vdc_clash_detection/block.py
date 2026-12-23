#!/usr/bin/env python3
"""Clash and clearance check of boxes, as a part of a product. No key, no network and no package but Python's own.

The whole code is in ``boxclash/`` beside this file.

    wall = {"id": "w1", "element_type": "IfcWall", "min": [0, 0, 0], "max": [5, 0.2, 3]}
    duct = {"id": "d1", "element_type": "IfcDuctSegment", "min": [1, 0.23, 2], "max": [1.5, 0.7, 2.5]}
    run(elements=[wall, duct])["clashes"]                          # 0.03 m apart, where 0.05 m are asked for

Every answer is a dict with ``status``: "ok", or "error" with the reason in ``error``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from boxclash import ask, detect

__all__ = ["ask", "detect", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: the inputs of the card, in ``input`` (an object, or its JSON text) or beside it. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    return ask(kwargs.pop("input", None), kwargs)
