"""The ruled tables of a PDF drawing (bar, door and window schedules, legends) and the marks reviewers put on it."""

from __future__ import annotations

import os
from typing import Any

import pymupdf as fitz

from .checks import Refused
from .pdf import is_drawn_letters, is_picture, opened, page_of, upright_turn

os.environ.setdefault("PYMUPDF_SUGGEST_LAYOUT_ANALYZER", "0")  # the library else prints an advertisement

# Words that stand at the head of a schedule, and what such a table mostly is. A hint for whoever reads the answer: nothing
# here acts on it, and a table without such words is given like any other.
_HINTS = (
    ("rebar_schedule", ("BAR MARK", "BAR SCHEDULE", "REBAR", "BAR BENDING", "BBS")),
    ("door_schedule", ("DOOR SCHEDULE", "DOOR TYPE", "DOOR NO", "DOOR REF")),
    ("window_schedule", ("WINDOW SCHEDULE", "WINDOW TYPE", "WINDOW NO", "WINDOW REF")),
    ("finishes_schedule", ("FINISH SCHEDULE", "FINISHES SCHEDULE", "ROOM FINISH", "FLOOR FINISH")),
    ("revision_history", ("REVISION", "REV DATE", "REV. DATE", "AMENDMENT")),
    ("legend", ("LEGEND", "SYMBOL")),
    ("quantities", ("QUANTITY", "QTY")),
)


def kind_hint(header: list[str], rows: list[list[str]]) -> str | None:
    words = " ".join(header or (rows[0] if rows else [])).upper()
    return next((kind for kind, heads in _HINTS if any(h in words for h in heads)), None)


def tables_on(page: Any) -> list[dict[str, Any]]:
    """Each ruled table of a page with its header and rows, cell by cell as they are written."""
    out = []
    turned, seen = page.rotation, page.rotation_matrix
    page.set_rotation(upright_turn(page))  # a sheet stored on its side has its rows on their side
    try:
        found = [(table.extract(), fitz.Rect(table.bbox) * page.derotation_matrix * seen) for table in page.find_tables().tables]
    finally:
        page.set_rotation(turned)
    for index, (cells, box) in enumerate(found):
        rows = [[" ".join(str(cell).split()) if cell is not None else "" for cell in row] for row in cells]
        rows = [row for row in rows if any(row)]
        if not rows:
            continue
        header, body = (rows[0], rows[1:]) if len(rows) > 1 else ([], rows)
        out.append({"page": page.number + 1, "table_index": index, "bbox": [round(v, 2) for v in box], "header": header,
                    "rows": body, "row_count": len(body), "column_count": max(len(r) for r in rows),
                    "kind_hint": kind_hint(header, body)})
    return out


def markups_on(page: Any) -> list[dict[str, Any]]:
    """Each mark put on a page after it was plotted: a comment, a cloud, a stamp, with who made it and when."""
    out = []
    for mark in page.annots() or ():
        if is_drawn_letters(mark):
            continue  # what the sheet itself says in letters plotted as lines, not a reviewer's mark
        info = mark.info or {}
        box = fitz.Rect(mark.rect) * page.rotation_matrix
        content = (info.get("content") or "").strip()
        shown = " ".join(mark.get_text().split())  # a stamp shows words that it does not hold as its comment
        out.append({"page": page.number + 1, "type": mark.type[1], "content": content or None,
                    **({"shown": shown} if shown and "".join(shown.split()) not in "".join(content.split()) else {}),
                    "author": (info.get("title") or "").strip() or None, "subject": (info.get("subject") or "").strip() or None,
                    "modified": info.get("modDate") or None, "rect": [round(v, 2) for v in box]})
    return out


def tables(path: str, *, page: int | None = None) -> dict[str, Any]:
    with opened(path) as doc:
        pages = [page_of(doc, page)] if page is not None else list(doc)
        scans = [p.number + 1 for p in pages if is_picture(p)]
        if len(scans) == len(pages):
            raise Refused("The drawing is a scan: a picture with no lines and no text in it, so no table can be read from it.")
        found = [t for p in pages if p.number + 1 not in scans for t in tables_on(p)]
    return {"status": "success", "tables_count": len(found), "tables": found, "pages_read": len(pages) - len(scans),
            **({"pages_not_read": scans, "note": "The pages not read are scans."} if scans else {}),
            **({"note": "No ruled table was found on the pages that were read."} if not found and not scans else {})}


def markups(path: str, *, page: int | None = None) -> dict[str, Any]:
    with opened(path) as doc:
        pages = [page_of(doc, page)] if page is not None else list(doc)
        found = [m for p in pages for m in markups_on(p)]
    return {"status": "success", "markups_count": len(found), "markups": found, "pages_read": len(pages),
            **({"note": "The pages hold no markup."} if not found else {})}
