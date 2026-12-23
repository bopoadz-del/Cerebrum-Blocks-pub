#!/usr/bin/env python3
"""Findings from measured rows (cost, delay, tests, safety, carbon), the gravest first, as a part of another product.

The whole code is in ``kadvise/`` beside this file and needs nothing but Python. What to do about a finding is said by your
rules file (its path in RECOMMENDATION_RULES_PATH) or left to a person: no step is built in.

    out = run(variance_data=[{"item": "tiles", "variance_pct": 18.5, "cost_impact": 42000, "currency": "EUR"}])
    out["severity"], out["recommendation_text"], out["all_recommendations"][0]["because"]
    out["not_judged"]                                 # rows without a figure to judge, with the reason
    run(operation="list_rules")["built_in_keys"]      # the findings a rule can give its steps to
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kadvise import answer, list_rules, load_rules, recommend

__all__ = ["answer", "list_rules", "load_rules", "recommend", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``variance_data`` and the settings on the card, by name or as a record under ``input``. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    given = kwargs.pop("input", None)
    if given is not None and not isinstance(given, dict):
        return {"status": "error", "error": f"input must be a record with variance_data, not {type(given).__name__}"}
    return answer(given, kwargs, os.environ.get("RECOMMENDATION_RULES_PATH", ""))
