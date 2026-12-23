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

from kunitrates import RATES, look_up

__all__ = ["RATES", "look_up", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``item``, ``unit`` and ``location``, by name or as a record under ``input``."""
    given = kwargs.get("input")
    if given is not None and not isinstance(given, (str, dict)):
        return {"status": "error", "action": "lookup", "error": f"the input must be the item's name or a record, not {type(given).__name__}"}
    given = {**kwargs, **(given if isinstance(given, dict) else {} if given is None else {"item": given})}
    if given.get("action") not in (None, "lookup"):
        return {"status": "error", "error": "this block looks rates up; a sample of a real price is kept by the learning_engine block"}
    return look_up(given.get("item"), given.get("location"), given.get("unit"), given.get("project_type"), os.environ.get("LOCATION_FACTORS_PATH"))
