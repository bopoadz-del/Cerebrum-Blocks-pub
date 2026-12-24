"""Quantities and facts from construction drawings, DXF and PDF, as a part of a product. No key and no network.

The whole code is in ``drawtakeoff/`` beside this file. Every answer is a dict with ``status``: "success", or "error" with
the reason in ``error``. A figure carries its unit in its name; what could not be measured is listed with the reason.

    plan = take_off("plan.dxf")                                    # lengths and areas in metres, blocks counted
    plan["total_area_m2"], plan["by_layer"], plan["blocks"], plan["not_measured"]
    sheet = take_off("sheet.pdf", "sheet", page=1, dimension_unit="mm")
    sheet["scale"]["status"], sheet["areas_m2"]                    # square metres only when the printed scale holds
    take_off("sheet.pdf", "title_block")["drawing_number"]
    take_off("sheet.pdf", "tables")["tables"]; take_off("sheet.pdf", "markups")["markups"]
    said = take_off("sheet.pdf")["drawing"]                        # every text of the sheet, each in one place
    said["notes"], said["cross_refs"], said["title_block_texts"], said["drawing_number_candidates"]

A scan is read by the tesseract program where it is installed, and refused with that reason where it is not. A DWG is
refused: export DXF or PDF.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from drawtakeoff import (
    ACTIONS,
    Refused,
    fields_from_text,
    gather,
    markups_on,
    tables_on,
    take_off,
)

__all__ = ["ACTIONS", "Refused", "fields_from_text", "markups_on", "run", "tables_on", "take_off"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` (or ``file_path``) is the drawing's path, ``action`` one of ``ACTIONS``, the rest its settings.
    What stands beside ``input`` is the product's word: where a request's input says otherwise the call is refused."""
    try:
        path, action, settings = gather(kwargs.pop("input", None), kwargs)
    except Refused as exc:
        return {"status": "error", "error": str(exc)}
    return take_off(path, action, **settings)
