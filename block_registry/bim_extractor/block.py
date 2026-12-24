#!/usr/bin/env python3
"""Building elements, quantities and a box clash check from an IFC model, as a part of a product. No key and no network.

The whole code is in ``ifcread/`` beside this file.

    read = run(input="tower.ifc")
    read["quantities"]["walls"]["totals"], read["clash_report"]["clashes"], read["notes"]

Every answer is a dict with ``status``: "success", or "error" with the reason in ``error``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from ifcread import SETTINGS, ModelError, extract, gather, refusal

__all__ = ["SETTINGS", "ModelError", "extract", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the model's path or bytes, or an object with ``file_path`` and settings; the rest its settings.
    What stands beside ``input`` is the product's word: where a request's input says otherwise the call is refused."""
    try:
        model, settings = gather(kwargs.pop("input", None), kwargs)
    except ModelError as exc:
        return refusal(exc)
    return extract(model, **settings)
