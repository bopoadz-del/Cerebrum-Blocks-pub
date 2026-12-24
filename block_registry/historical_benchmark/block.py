#!/usr/bin/env python3
"""Indicative unit rates for common construction items, as a part of another product.

The whole code is in ``kunitrates/`` beside this file and needs nothing but Python. A figure is given only at a place whose
location factor names its published source: put the path of such a table in LOCATION_FACTORS_PATH.

    out = run(item="concrete", unit="m3", location="Northtown")
    out["status"], out["rates"]["adjusted_usd"], out["rate_is_per"], out["basis_note"]
    run(item="concrete demolition")["candidates"]                 # not a rate that is held: the ones it may mean
    run(item="concrete", unit="kg")["error"]                      # the rate is per m3
"""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from kunitrates import RATES, ask, look_up

__all__ = ["RATES", "look_up", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``item``, ``unit`` and ``location``, by name or as a record under ``input``. What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    return ask(kwargs.pop("input", None), kwargs, os.environ.get("LOCATION_FACTORS_PATH"))
