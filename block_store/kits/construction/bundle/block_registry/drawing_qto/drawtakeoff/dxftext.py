"""What a DXF drawing says in words: the texts of its model space and of each paper sheet, read as those of a PDF sheet are.

A title block in a DXF is mostly a placed block whose attributes are its fields: the tag, such as DRAWING_NO, is the label.
A text whose place cannot be told is still given.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Iterator
from typing import Any

from .cells import Rules
from .labels import FIELDS, LABEL, settle_sheet_no, told_field, valid
from .titleblock import read_page, together

#: A letter is about this much of its height wide.
_WIDE = 0.65
#: The letters of a sheet as large as this, in the units a page is read in: points.
_LETTER = 8.0


class _Sheet:
    """The texts of one layout in the form a page is read in: y runs down, and the letters are as large as on a plot."""

    ocr = False

    def __init__(self, texts: list[dict[str, Any]], lines: list[tuple[Any, Any]]) -> None:
        heights = sorted(t["height"] for t in texts) or [1.0]
        k = _LETTER / (heights[len(heights) // 2] or 1.0)
        points = [p for t in texts for p in t["corners"]] + [p for ab in lines for p in ab] or [(0.0, 0.0)]
        left, top = min(p[0] for p in points), max(p[1] for p in points)
        self.width, self.height = ((max(p[0] for p in points) - left) * k or 1.0), ((top - min(p[1] for p in points)) * k or 1.0)
        self.runs = []
        for i, t in enumerate(texts):
            xs, ys = [(p[0] - left) * k for p in t["corners"]], [(top - p[1]) * k for p in t["corners"]]
            self.runs.append({"id": i, "text": t["text"], "x0": min(xs), "x1": max(xs), "y0": min(ys), "y1": max(ys), "size": t["height"] * k, "way": t["way"]})
        self.rules = Rules((((a[0] - left) * k, (top - a[1]) * k), ((b[0] - left) * k, (top - b[1]) * k)) for a, b in lines)

    def place(self, box: Any) -> Any:
        return box


def _way(angle: float) -> str:
    turn = angle % 360.0
    near = round(turn / 90.0) % 4
    return ("level", "up", "over", "down")[near] if abs((turn + 45) % 90 - 45) <= 3 else "slant"


def _text(text: str, x: float, y: float, height: float, angle: float) -> dict[str, Any]:
    """A line of text that begins at x, y and runs that way."""
    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    long = len(text) * _WIDE * height
    corners = [(x + ux * a - uy * b, y + uy * a + ux * b) for a in (0.0, long) for b in (0.0, height)]
    return {"text": text, "height": height, "corners": corners, "way": _way(angle)}


def _lines_of(entity: Any) -> Iterator[dict[str, Any]]:
    """The lines of text of one entity. An entity without a place that can be read gives its words at the origin."""
    kind = entity.dxftype()
    if kind in ("TEXT", "ATTRIB"):
        text = entity.plain_text().strip()
        if text:
            start = entity.dxf.get("insert")
            align = entity.dxf.get("align_point")
            shift = {1: 0.5, 2: 1.0, 4: 0.5}.get(entity.dxf.get("halign", 0), 0.0)
            height, angle = float(entity.dxf.get("height", 1.0)) or 1.0, float(entity.dxf.get("rotation", 0.0))
            if shift and align is not None:
                back = shift * len(text) * _WIDE * height
                start = align - type(align)(math.cos(math.radians(angle)) * back, math.sin(math.radians(angle)) * back)
            at = entity.ocs().to_wcs(start)
            yield _text(text, at.x, at.y, height, angle)
        return
    if kind == "MTEXT":
        mtext, words = entity, entity.plain_text(split=True)
        height, at = float(entity.dxf.get("char_height", 1.0)) or 1.0, entity.dxf.insert
        angle, spot = float(entity.get_rotation()), int(entity.dxf.get("attachment_point", 1))
        spacing = float(mtext.dxf.get("line_spacing_factor", 1.0)) * 5 / 3
    else:  # MULTILEADER
        content = entity.context.mtext
        if content is None or not content.default_content:
            return
        from ezdxf.tools.text import fast_plain_mtext

        words, height = fast_plain_mtext(content.default_content, split=True), float(entity.context.char_height) or 1.0
        at, angle, spot, spacing = content.insert, math.degrees(content.rotation), 1, 5 / 3
    ux, uy = math.cos(math.radians(angle)), math.sin(math.radians(angle))
    down = {0: 0.0, 1: 0.5, 2: 1.0}[(spot - 1) // 3] * ((len(words) - 1) * spacing + 1) * height
    for n, line in enumerate(words):
        text = line.replace(_NO_BREAK, " ").strip()
        if not text:
            continue
        back = (0.0, 0.5, 1.0)[(spot - 1) % 3] * len(text) * _WIDE * height
        drop = height + n * spacing * height - down
        yield _text(text, at.x - ux * back + uy * drop, at.y - uy * back - ux * drop, height, angle)


#: A blank at which a line is not broken, as MTEXT writes it; ezdxf leaves it in the words.
_NO_BREAK = "\\~"
_TEXTS = ("TEXT", "MTEXT", "ATTRIB", "MULTILEADER", "MLEADER")


def _label_of(tag: str) -> str | None:
    """The field an attribute's tag names: DRAWING_NO, DRG-NUMBER, Title."""
    words = " ".join(re.split(r"[\s_\-.:]+", tag.upper())).strip()
    m = LABEL.fullmatch(words)
    return m.lastgroup if m else {"DRAWINGNO": "drawing_number", "DWGNO": "drawing_number", "DRGNO": "drawing_number", "SHEETNO": "sheet_no", "PLANNO": "document_no",
                                  "DOCUMENTNO": "document_no", "DOCNO": "document_no", "REVNO": "revision",
                                  "DRAWNBY": "drawn_by", "CHECKEDBY": "checked_by", "APPROVEDBY": "approved_by"}.get(words.replace(" ", ""))


def _cell(content: Any) -> str:
    """What a cell of a table says, without the codes of its letters: "{\\fArial|b1;BAR}" is BAR."""
    from ezdxf.tools.text import fast_plain_mtext

    return " ".join(fast_plain_mtext(str(content or "").replace(_NO_BREAK, " ")).split())


def _layout(name: str, walk: Any, number_pattern: re.Pattern | None, codes: dict[str, str]) -> dict[str, Any] | None:
    """One layout's words as a page, or None when it holds none. ``walk`` gives its entities, placed blocks opened."""
    texts: list[dict[str, Any]] = []
    lines: list[tuple[Any, Any]] = []
    tables: list[dict[str, Any]] = []
    unread = 0
    by_block: dict[int, list[tuple[str, str]]] = {}
    for entity, _, _ in walk:
        kind = entity.dxftype()
        try:
            if kind == "ATTRIB":
                if not entity.is_invisible and entity.plain_text().strip():
                    by_block.setdefault(walk.placing, []).append((entity.dxf.get("tag", ""), entity.plain_text().strip()))
                    texts += [{**t, "attribute_of": walk.placing} for t in _lines_of(entity)]
            elif kind in _TEXTS:
                texts += list(_lines_of(entity))
            elif kind == "ACAD_TABLE":
                from ezdxf.entities.acad_table import read_acad_table_content

                rows = [row for r in read_acad_table_content(entity) if any(row := [_cell(c) for c in r])]
                if rows:
                    tables.append({"layout": name, "header": rows[0] if len(rows) > 1 else [], "rows": rows[1:] or rows, "row_count": max(1, len(rows) - 1),
                                   "column_count": max(len(r) for r in rows)})
            elif kind == "LINE":
                lines.append((entity.dxf.start, entity.dxf.end))
            elif kind == "LWPOLYLINE" and not entity.has_arc:
                at = [entity.ocs().to_wcs((x, y, 0)) for x, y in entity.get_points("xy")]
                lines += zip(at, at[1:] + (at[:1] if entity.closed else []))
        except Exception:  # one broken text is counted and the rest is read
            unread += 1
    if not texts and not tables:
        return {"unread": unread, "layout": name} if unread else None
    # the attributes of a title block name their fields; a door's number does not
    blocks = {owner: held for owner, held in by_block.items() if len({f for tag, _ in held if (f := _label_of(tag))}) >= 2}
    sheet = _Sheet([t for t in texts if "attribute_of" not in t or t["attribute_of"] not in blocks], lines)
    page = read_page(sheet, sheet.rules, [], number_pattern, codes)
    page["_tables"] = tables
    fields: dict[str, Any] = {}
    tags: dict[str, str] = {}
    for held in blocks.values():
        for tag, text in held:
            field = _label_of(tag)
            value = valid(field, text) if field else None
            field = told_field(field, value) if value is not None else field
            if value is not None and field not in fields:
                fields[field] = value
                tags[field] = tag
                if value != " ".join(text.split()):
                    page["title_block_texts"].append(text)
            else:
                known = page["other_fields"].get(tag)
                page["other_fields"][tag] = text if known in (None, text) else [*(known if isinstance(known, list) else [known]), text]
    document, sheet_no = fields.get("document_no"), fields.get("sheet_no")
    settle_sheet_no(fields)
    if document is not None and fields.get("drawing_number") != document:
        page["other_values"]["document_number"] = [document]
    for field, tag in tags.items():
        page["labels"].setdefault({"sheet_no": "drawing_number" if sheet_no is not None and fields.get("drawing_number") == sheet_no else "sheet_number",
                                   "document_no": "document_number" if "document_number" in page["other_values"] else "drawing_number"}.get(field, field), []).append(tag)
    for field, value in fields.items():
        if page[field] not in (None, value):
            page["other_values"].setdefault(field, []).append(page[field])
        page[field], page["sources"][field] = value, "attribute"
    if fields.get("drawing_number") and codes and page["discipline"] is None:
        named = [codes[part] for part in re.split(r"[-_./\s]+", fields["drawing_number"].upper()) if part in codes]
        if named:
            page["discipline"], page["sources"]["discipline"] = named[0], "discipline_codes"
    page["layout"], page["unread"] = name, unread
    return page


def read(layouts: Iterable[tuple[str, Any]], number_pattern: re.Pattern | None = None,
         codes: dict[str, str] | None = None) -> dict[str, Any]:
    """The words of a drawing, layout by layout. ``layouts``: each name with its entities, placed blocks opened."""
    pages, errors = [], []
    codes = {k.strip().upper(): v.strip() for k, v in (codes or {}).items()}
    for name, walk in layouts:
        page = _layout(name, walk, number_pattern, codes)
        if page is None:
            continue
        if page["unread"]:
            errors.append(f"{page['unread']} texts of {name} could not be read.")
        if "sources" in page:
            pages.append({**page, "page": name})
    if not pages:
        return {"drawing": {}, "sheets": [], "tables": [], "text": "", "errors": errors}
    # the paper sheet with the most fields speaks for the drawing
    pages.sort(key=lambda p: -sum(p[f] is not None for f in FIELDS))
    for p in pages:
        for field in ("unread", "read_by_ocr"):
            p.pop(field, None)
    return {**together(pages, len(pages)), "errors": errors}
