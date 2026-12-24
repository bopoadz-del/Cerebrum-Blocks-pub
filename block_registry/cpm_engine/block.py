#!/usr/bin/env python3
"""The critical path of a list of activities, and what follows from it.

The code is the primavera block's, in ``kprimavera/``: a product takes both folders, ``primavera`` and ``cpm_engine``,
and keeps them side by side.

    from block import run

    run(action="compute", activities=[{"id": "A", "duration": 5}, {"id": "B", "duration": 3, "predecessors": ["A"]}])["result"]
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
#: Beside this block's folder; or in block_registry/ under it, which is how the Store's image is laid out.
for _primavera in (_HERE.parent / "primavera", _HERE / "block_registry" / "primavera"):
    if (_primavera / "kprimavera").is_dir():
        if str(_primavera) not in sys.path:
            sys.path.insert(0, str(_primavera))
        break

try:
    from kprimavera.engine import answer
except ModuleNotFoundError as exc:
    if exc.name != "kprimavera":
        raise
    raise ModuleNotFoundError(f"cpm_engine runs on the primavera block's code: put the primavera block's folder at {_HERE.parent / 'primavera'}",
                              name=exc.name) from exc

__all__ = ["answer", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One ``action`` with its inputs, in ``input`` or beside it. What a request sent goes in ``input``; what stands beside
    it is the product's word, and where the two differ the call is refused. A refusal is raised with its reason."""
    out = answer(kwargs.pop("input", None), kwargs)
    if out["status"] != "ok":
        raise RuntimeError(out["error"])
    return out
