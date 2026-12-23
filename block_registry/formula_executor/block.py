"""Formulas for quantities, costs, payments, earned value and dates, as a part of another product.

The whole code is in ``kformulas/`` beside this file and needs nothing but Python. A formula is run by its name; what
is missing, of the wrong unit or out of range is refused in words, and nothing runs on a sample size.

    list_formulas()["formula_library"]                                   # what is held
    describe("concrete_volume")["inputs"]                                # what one takes: label, unit, range
    out = calculate("concrete_volume", {"length_m": "20 ft", "width_m": 8, "thickness_m": "200 mm"})
    out["status"], out["result"]["volume_m3"], out["units"]["volume_m3"]  # "success", 9.754, "m3"
    calculate("unit_cost_total", {"quantity": "9.754 m3", "unit_rate": "120 EUR/m3"})["execution_result"]  # 1170.48
    calculate("concrete_volume", {"length_m": "20 kg"})["error"]          # why, in words
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kformulas import (
    NotOneCall,
    ask,
    calculate,
    describe,
    gather,
    list_formulas,
    nearest,
)

__all__ = ["calculate", "describe", "list_formulas", "nearest", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``formula_key`` and ``input_values``, or ``operation`` ``list`` or ``describe``. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    try:
        return ask(gather(kwargs.pop("input", None), kwargs))
    except NotOneCall as exc:
        return {"status": "error", "error": str(exc)}
