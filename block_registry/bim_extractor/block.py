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

from ifcread import SETTINGS, ModelError, extract

__all__ = ["SETTINGS", "ModelError", "extract", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the model's path or bytes, or an object with ``file_path`` and settings; the rest its settings."""
    given = dict(kwargs)
    source = given.pop("input", None)
    if isinstance(source, dict):
        given = {**source, **given}
        source = None
    named = [given.pop(k, None) for k in ("file", "bytes", "file_path", "path")]
    return extract(next((v for v in (source, *named) if v is not None), None), **given)
