"""Quantities and facts from construction drawings (DXF and PDF), read by code and never guessed.

    from drawtakeoff import take_off

    take_off("plan.dxf")                                             # lengths, areas, blocks counted
    take_off("sheet.pdf", "sheet", page=1, dimension_unit="mm")      # square metres, when the sheet's scale holds
    take_off("sheet.pdf", "title_block")                             # number, title, revision, scale ...

Every answer is a dict with ``status``: "success", or "error" with the reason in ``error``.
"""

from __future__ import annotations

import re
from typing import Any

from . import checks, dxf, dxftext, pdf, sheet, tables, titleblock
from .checks import DWG_NOT_SUPPORTED, Refused
from .onecall import NotOneCall, one_call
from .tables import markups_on, tables_on
from .titleblock import fields_from_text

__all__ = ["ACTIONS", "DWG_NOT_SUPPORTED", "PATHS", "PLACES", "TAKES", "Refused", "fields_from_text", "gather", "markups_on", "tables_on", "take_off"]

_DXF = ("drawing_unit", "unit_scale", "area_layer_filter", "min_area_m2", "height_m", "max_rows")
_PDF = ("page", "pdf_scale_factor", "max_pages", "max_rows", "max_page_bytes", "ocr", "ocr_language")
_WORDS = ("page", "number_pattern", "discipline_codes", "ocr", "ocr_language")
_READ = ("page", "number_pattern", "discipline_codes", "max_page_bytes")
#: Each action and the settings it takes.
ACTIONS: dict[str, tuple[str, ...]] = {
    "read": tuple(dict.fromkeys((*_DXF, *_PDF, *_WORDS))),
    "measure": tuple(dict.fromkeys((*_DXF, *_PDF))),
    "sheet": ("page", "dimension_unit", "zone", "dimensions", "max_page_bytes"),
    "title_block": (*_WORDS, "max_page_bytes"),
    "tables": ("page",),
    "markups": ("page",),
}


#: The drawing's path goes by several names: a Store that is handed a bare text puts it under ``text``.
PATHS = ("file_path", "text", "input", "url")
#: What only the program can say.
PLACES = {"file_path": ""}
TAKES = ("action", "file_path", *dict.fromkeys(name for names in ACTIONS.values() for name in names))


def gather(inside: Any, beside: Any) -> tuple[Any, Any, dict[str, Any]]:
    """``(path, action, settings)`` of a call. ``inside`` is the input, a path or an object, and may be what a request sent;
    ``beside`` is what the product says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, dict):
        inside = {"file_path": inside}
    try:
        given = one_call(inside, beside, TAKES, (PATHS,), PLACES)
    except NotOneCall as exc:
        raise Refused(f"{exc}.") from None
    return given.pop("file_path", None), given.pop("action", None), given


def _setting(name: str, value: Any) -> Any:
    """One setting, checked. None is the same as not given."""
    if name in ("page", "max_rows", "max_pages", "max_page_bytes"):
        return checks.whole(value, name)
    if name in ("unit_scale", "pdf_scale_factor", "height_m"):
        return checks.number(value, name, above=0)
    if name == "min_area_m2":
        return checks.number(value, name, least=0)
    if name in ("drawing_unit", "dimension_unit"):
        return checks.one_of(value, name, dxf.UNITS if name == "drawing_unit" else sheet.MM_PER_UNIT)
    if name == "zone":
        return checks.zone(value)
    if name in ("area_layer_filter", "dimensions"):
        out = checks.names(value, name)
        if name == "dimensions" and not out:
            raise Refused("dimensions is an empty list. Name the texts that are dimensions, or leave it out.")
        return out
    if name == "ocr":
        if not isinstance(value, bool):
            raise Refused("ocr must be true or false.")
        return value
    if name == "ocr_language":
        if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z_]+(?:\+[A-Za-z_]+)*", value):
            raise Refused("ocr_language must be a language code of tesseract, such as eng or eng+ara.")
        return value
    if name == "number_pattern":
        try:
            return re.compile(value)
        except (TypeError, re.error) as exc:
            raise Refused(f"number_pattern must be a regular expression for the drawing numbers: {exc}.") from exc
    if not isinstance(value, dict) or not value or not all(isinstance(v, str) and v.strip() for kv in value.items() for v in kv):
        raise Refused(f"{name} must name each code: {{\"<code>\": \"<discipline>\"}}.")
    return value


def take_off(file_path: Any, action: str | None = None, **settings: Any) -> dict[str, Any]:
    """Read one drawing. ``action``: "read" (all a drawing gives, and what is done when none is named), "measure", "sheet",
    "title_block", "tables" or "markups"; ``ACTIONS`` names the settings each one takes."""
    try:
        action = "read" if action is None else action
        if not isinstance(action, str) or action not in ACTIONS:
            raise Refused(f"action must be one of {', '.join(ACTIONS)}, not {action!r}.")
        path, ext = checks.drawing_file(file_path)
        given = {k: v for k, v in settings.items() if v is not None}
        if unknown := sorted(set(given) - set(ACTIONS[action])):
            raise Refused(f"{action} has no setting {', '.join(unknown)}. It takes {', '.join(ACTIONS[action])}.")
        given = {k: _setting(k, v) for k, v in given.items()}
        if ext == ".dxf":
            return {"action": action, **_dxf(path, action, given)}
        if action in ("read", "measure"):
            _none_of(given, set(_DXF) - set(_PDF), "a DXF")
        if action == "read":
            reader = pdf.Reader(given.get("ocr", True), given.get("ocr_language", "eng"))
            out = pdf.measure(path, reader=reader, **{k: v for k, v in given.items() if k in _PDF})
            try:
                out.update(titleblock.read(path, reader=reader, **{k: v for k, v in given.items() if k in _READ}))
            except Refused as exc:  # lines were measured and no words could be read
                out.update(drawing={}, sheets=[], tables=[], markups=tables.markups(path, page=given.get("page"))["markups"], text="", errors=[str(exc)])
            return {"action": action, **out}
        do = {"measure": pdf.measure, "sheet": sheet.sheet, "title_block": titleblock.title_block, "tables": tables.tables,
              "markups": tables.markups}[action]
        return {"action": action, **do(path, **given)}
    except Refused as exc:
        return {**exc.facts, "status": "error", "error": str(exc)}


def _dxf(path: str, action: str, given: dict[str, Any]) -> dict[str, Any]:
    """A DXF drawing: what it measures, and what it says."""
    if action in ("sheet", "markups"):
        raise Refused(f"{action} reads a PDF sheet; this is a DXF. Use read, measure, title_block or tables.")
    _none_of(given, set(_PDF) - set(_DXF), "a PDF")
    words = {"number_pattern": given.pop("number_pattern", None), "codes": given.pop("discipline_codes", None)}
    if action == "measure":
        return dxf.measure(path, **given)
    opened = dxf.read(path)
    said = dxftext.read(dxf.layouts(opened[0]), **words)
    if action == "title_block":
        if not said["sheets"]:
            raise Refused("The drawing holds no text, so it has no title block to read.")
        return titleblock.one_title_block(said["sheets"][0], " ".join(said["errors"]))
    if action == "tables":
        return {"status": "success", "tables_count": len(said["tables"]), "tables": said["tables"],
                **({} if said["tables"] else {"note": "The drawing holds no table. One that is drawn as lines and texts is not put together from a DXF: its texts "
                                                      "are among the notes of read."})}
    try:
        return {**dxf.measure(path, opened=opened, with_words=bool(said["sheets"] or said["tables"]), **given), **said}
    except Refused as exc:  # its sizes cannot be told; what it says can
        exc.facts.update({k: said[k] for k in ("drawing", "sheets", "tables") if said[k]})
        raise


def _none_of(given: dict[str, Any], others: set[str], what: str) -> None:
    if wrong := sorted(set(given) & others):
        raise Refused(f"{', '.join(wrong)} is a setting for {what}, and this drawing is not one.")
