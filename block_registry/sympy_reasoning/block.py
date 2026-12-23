"""A bill against benchmark costs and drawing quantities, and plain arithmetic worked exactly, as a part of a product.

The whole code is in ``bill_check/`` beside this file; it needs Python and sympy.

    bill = [{"item_key": "c30", "quantity": 100, "unit": "m3", "rate": 300, "currency": "EUR"}]
    out = answer({"boq_data": bill, "drawing_data": {"c30": {"qty": 130, "unit": "m3"}},
                  "historical_benchmarks": {"c30": {"avg_cost": 240, "std_dev": 25}}}, {"variance_threshold_pct": 10})
    out["variances"]      # 25% over the benchmark, 30% more on the drawings, each with its severity and its worth
    out["not_compared"]   # what could not be compared, and why
    answer({"expression": "(18.4 - 16) * 2850"})["value"]  # 6840
    answer({"boq_data": bill})["error"]                    # why, in words: nothing to compare with
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from bill_check import answer

__all__ = ["answer", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` holds the request (or its fields are given as they are), beside it variance_threshold_pct. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    return answer(kwargs.pop("input", None), kwargs)
