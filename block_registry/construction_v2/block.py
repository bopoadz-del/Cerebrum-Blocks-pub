#!/usr/bin/env python3
"""The quantities and terms a construction text states, as a part of another product.

The whole code is in ``ksitetext/`` beside this file and needs nothing but Python.

    out = run(input="Do not place more than 50 m3 of concrete per day.")
    out["measurements"][0]["value"], out["measurements"][0]["bound"]          # 50, "at_most"
    run(input=text, analysis_type="contract")["quantities"]["contract_value_amount"]
    out["not_read"], out["figures_without_unit"]                              # what a person has to look at
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from ksitetext import KINDS, analyse, ask, contract_sums, read_quantities

__all__ = ["KINDS", "analyse", "contract_sums", "read_quantities", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the text, or a record with ``text``; the rest are the settings on the card. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    return ask(kwargs.pop("input", None), kwargs)
