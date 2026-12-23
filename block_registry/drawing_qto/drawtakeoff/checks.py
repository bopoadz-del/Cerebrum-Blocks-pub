"""What a call may hold. A wrong value is refused with a reason, never guessed into a right one."""

from __future__ import annotations

import math
import os
from typing import Any

DWG_NOT_SUPPORTED = "DWG is not supported. Export DXF or PDF from your CAD software."
READS = (".dxf", ".pdf")


class Refused(ValueError):
    """The call cannot be answered; the message is for the person who asked."""

    def __init__(self, reason: str, **facts: Any) -> None:
        super().__init__(reason)
        #: What was found out before the refusal, so the caller can put the call right.
        self.facts = facts


def drawing_file(path: Any) -> tuple[str, str]:
    """``(path, extension)`` of a drawing that can be read."""
    if isinstance(path, os.PathLike):
        path = os.fspath(path)
    if path is None or (isinstance(path, str) and not path.strip()):
        raise Refused("No file_path was given. Give the path of a DXF or PDF drawing.")
    if not isinstance(path, str):
        raise Refused(f"file_path must be the path of a DXF or PDF drawing, not {_said(path)}.")
    path = path.strip()
    ext = os.path.splitext(path)[1].lower()
    # refused by its format, before the file is looked for
    if ext == ".dwg":
        raise Refused(DWG_NOT_SUPPORTED, format="dwg", client_error_status=415)
    if "\0" in path or not os.path.isfile(path):
        raise Refused(f"File not found: {path!r}")
    if ext not in READS:
        raise Refused(f"Unsupported format: {ext or 'no extension'}. Give a .dxf or a .pdf drawing.")
    if os.path.getsize(path) == 0:
        raise Refused("The file is empty.")
    return path, ext


def ends_with(path: str, mark: bytes, within: int = 4096) -> bool:
    """The file still has the mark its format ends with. A file cut short has lost it, and what is left would pass for the
    whole drawing."""
    with open(path, "rb") as file:
        file.seek(max(0, os.path.getsize(path) - within))
        return mark in file.read()


def number(value: Any, name: str, *, above: float | None = None, least: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise Refused(f"{name} must be a number, not {_said(value)}.")
    if above is not None and value <= above:
        raise Refused(f"{name} must be more than {above:g}, not {value:g}.")
    if least is not None and value < least:
        raise Refused(f"{name} must be {least:g} or more, not {value:g}.")
    return float(value)


def whole(value: Any, name: str, least: int = 1) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise Refused(f"{name} must be a whole number, not {_said(value)}.")
    if value < least:
        raise Refused(f"{name} must be {least} or more, not {value}.")
    return value


def names(value: Any, name: str) -> list[str]:
    if not isinstance(value, (list, tuple)) or not all(isinstance(v, str) and v.strip() for v in value):
        raise Refused(f"{name} must be a list of names, not {_said(value)}.")
    return [v.strip() for v in value]


def one_of(value: Any, name: str, allowed: Any) -> str:
    said = value.strip().lower() if isinstance(value, str) else value
    if not isinstance(said, str) or said not in allowed:
        raise Refused(f"{name} must be one of {', '.join(allowed)}, not {_said(value)}.")
    return said


def zone(value: Any) -> list[float] | None:
    """Four numbers in page points, or None when no zone was given."""
    if value is None:
        return None
    if not isinstance(value, (list, tuple)) or len(value) != 4:
        raise Refused("zone must be four numbers [x0, y0, x1, y1] in page points.")
    x0, y0, x1, y1 = (number(v, "each number of zone") for v in value)
    if x1 <= x0 or y1 <= y0:
        raise Refused("zone must have x1 more than x0 and y1 more than y0.")
    return [x0, y0, x1, y1]


def _said(value: Any) -> str:
    if value is None:
        return "nothing"
    text = repr(value)
    return text if len(text) <= 60 else f"a {type(value).__name__}"
