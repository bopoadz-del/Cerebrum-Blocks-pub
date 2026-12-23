#!/usr/bin/env python3
"""Clashes as a BCF 2.1 file, as a part of a product. No key, no network and no package but Python's own.

The whole code is in ``bcfwrite/`` beside this file.

    clash = {"id": "w1|d1", "element_a": "w1", "element_b": "d1", "intersection_center": [1.2, 0.1, 2.2], "severity": "medium"}
    run(clashes=[clash], output_path="issues.bcfzip")["topic_guids"]

Every answer is a dict with ``status``: "ok", or "error" with the reason in ``error``.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from bcfwrite import export

__all__ = ["export", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: the inputs of the card, in ``input`` (an object, or its JSON text) or beside it."""
    given = dict(kwargs)
    source = given.pop("input", None)
    if isinstance(source, (str, bytes)):
        try:
            source = json.loads(source)
        except ValueError:
            return {"status": "error", "error": f"input must be an object, not {source!r}."}
    if source is not None and not isinstance(source, dict):
        return {"status": "error", "error": f"input must be an object, not {source!r}."}
    given = {**(source or {}), **given}
    action = given.get("action") or "export"
    if action != "export":
        return {"status": "error", "error": f"Unknown action: {action!r}. The only one is export."}
    return export(given.get("clashes"), given.get("output_path"), author=given.get("author") or "store")
