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

from ksitetext import KINDS, analyse, contract_sums, read_quantities

__all__ = ["KINDS", "analyse", "contract_sums", "read_quantities", "run"]

_SETTINGS = {"analysis_type": "kind", "max_measurements": "most", "extract_measurements": "measurements",
             "extract_quantities": "quantities", "extract_materials": "materials", "include_raw": "raw"}


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is the text, or a record with ``text``; the rest are the settings on the card."""
    settings = {_SETTINGS[k]: v for k, v in kwargs.items() if k in _SETTINGS and v is not None}
    return analyse(kwargs["input"] if "input" in kwargs else kwargs.get("text"), **settings)
