#!/usr/bin/env python3
"""IFC models of a project, as a part of a product: parse one, list its elements, find what stands in a box, compare two
versions, index a folder. No key and no network.

The code is in ``ifcmodels/`` beside this file and runs on the code of two other blocks: a product takes the folders ``bim``
and ``bim_extractor``, and ``drawing_qto`` as well when it reads PDF drawings (``process_pdf``), and keeps them side by side.

    run(action="compare_versions", old_version="march.ifc", new_version="may.ifc")["added"]
    run(action="spatial_query", file_path="tower.ifc", bbox=[0, 0, 0, 5, 5, 3])["matches_by_type"]

Every answer is a dict with ``status``: "success", or "error" with the reason in ``error``.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from ifcmodels import ACTIONS, ModelError, answer, gather, refusal

__all__ = ["ACTIONS", "ModelError", "answer", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``action`` with its inputs, in ``input`` or beside it. ``input`` may also be the model's path. What stands
    beside ``input`` is the product's word: where a request's input says otherwise the call is refused."""
    try:
        action, given = gather(kwargs.pop("input", None), kwargs)
    except ModelError as exc:
        return refusal(exc)
    return answer(action, given)
