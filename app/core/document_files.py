"""One document form written as Word, Excel or PDF.

The form is a title and parts in order: heading, paragraph, bullets, table, figures (name, value, unit, source). It is read
once, by ``read``; the three writers get the same thing. Nothing is cut: what does not fit a page or a cell is wrapped, goes
on over the next page, or is refused by name. Each text runs in the direction of its first letter, a table in that of the
document. The PDF carries its fonts (Noto, inside PyMuPDF), so Arabic and Hebrew stand as they are written on any reader.
PyMuPDF is under the AGPL: a product that is sold needs its licence, as for the blocks that read a PDF with it.

In the PDF joined Arabic letters are shapes of the font: they show rightly, but text copied out of it can hold other signs.
"""

from __future__ import annotations

import html
import io
import math
import re
import unicodedata
from collections.abc import Callable, Iterable
from decimal import Decimal
from typing import Any

CONTENT_TYPES = {
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}
#: What each part holds.
PARTS = {
    "heading": ("text", "level"),
    "paragraph": ("text",),
    "bullets": ("items",),
    "table": ("rows", "headers", "title", "source"),
    "figures": ("items",),
}
FIGURE = ("name", "value", "unit", "source")
LEVELS = 6
#: Points: an A4 page, its margin, the size of the text. A width in "em" is one of the size of the text.
PAGE, MARGIN, SIZE = (595.0, 842.0), 50.0, 10.0
#: The narrowest a column may be. More columns than a page across holds of these are refused.
NARROWEST = 3.0
#: A width is reckoned, not measured: this much is added, for bold letters and wide ones.
SPARE = 1.1
#: What a cell of Excel holds, and the digits a number of it keeps.
CELL_LIMIT, DIGITS = 32767, 15

_RIGHT = {"R", "AL"}
_NOT_TEXT = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff\ufffe\uffff]")


# -- reading the form -----------------------------------------------------------------------------------------------------------

def read(title: Any, content: Any, direction: Any = None) -> dict[str, Any]:
    """The document, every value checked. ValueError names the place of what is wrong."""
    taken = [0]

    def text(value: Any, where: str) -> str:
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"{where} must be text that is not empty")
        clean, n = _NOT_TEXT.subn("", value.replace("\r\n", "\n").replace("\r", "\n"))
        taken[0] += n
        return clean

    def cell(value: Any, where: str) -> Any:
        if value is None or isinstance(value, (bool, int)):
            return value
        if isinstance(value, float):
            if not math.isfinite(value):
                raise ValueError(f"{where} is not a number")
            return value
        if isinstance(value, str):
            return text(value, where) if value.strip() else ""
        raise ValueError(f"{where} must be text, a number, true, false or empty, not {type(value).__name__}")

    title = text(title, "title")
    if direction not in (None, "ltr", "rtl"):
        raise ValueError("direction must be ltr or rtl")
    if not isinstance(content, list) or not content:
        raise ValueError("content must be a list of parts that is not empty")
    parts = []
    for n, part in enumerate(content):
        where = f"content[{n}]"
        if not isinstance(part, dict) or not isinstance(part.get("type"), str) or part["type"] not in PARTS:
            raise ValueError(f"{where} must be an object whose type is one of {', '.join(PARTS)}")
        kind = part["type"]
        if odd := [name for name in part if name not in ("type", *PARTS[kind])]:
            raise ValueError(f"{where}: a {kind} has no field {str(odd[0])[:40]!r}; it takes {', '.join(PARTS[kind])}")
        one: dict[str, Any] = {"type": kind}
        if kind in ("heading", "paragraph"):
            one["text"] = text(part.get("text"), f"{where}.text")
            if kind == "heading":
                one["level"] = 1 if part.get("level") is None else part["level"]
                if isinstance(one["level"], bool) or not isinstance(one["level"], int) or not 1 <= one["level"] <= LEVELS:
                    raise ValueError(f"{where}.level must be a whole number from 1 to {LEVELS}")
        elif kind == "table":
            one.update(_table(part, where, cell, text))
        else:
            items = part.get("items")
            if not isinstance(items, list) or not items:
                raise ValueError(f"{where}.items must be a list that is not empty")
            one["items"] = [_figure(item, f"{where}.items[{i}]", cell, text) if kind == "figures" else text(item, f"{where}.items[{i}]")
                            for i, item in enumerate(items)]
        parts.append(one)
    letters = [unicodedata.bidirectional(c) for t in (title, *(t for part in parts for t in _texts(part))) for c in t]
    rtl = direction == "rtl" if direction else sum(b in _RIGHT for b in letters) > letters.count("L")
    return {"title": title, "parts": parts, "rtl": rtl, "characters_taken_out": taken[0]}


def _table(part: dict[str, Any], where: str, cell: Callable, text: Callable) -> dict[str, Any]:
    headers, rows = part.get("headers"), part.get("rows")
    if headers is not None and (not isinstance(headers, list) or not headers):
        raise ValueError(f"{where}.headers must be a list that is not empty")
    if not isinstance(rows, list) or not rows or not all(isinstance(row, list) for row in rows):
        raise ValueError(f"{where}.rows must be a list of lists that is not empty")
    wide = len(headers) if headers else max(map(len, rows))
    if not wide:
        raise ValueError(f"{where}.rows hold no cell")
    for r, row in enumerate(rows):
        if len(row) > wide:
            raise ValueError(f"{where}.rows[{r}] has {len(row)} cells and the table {wide} columns")
    return {
        "headers": [cell(value, f"{where}.headers[{c}]") for c, value in enumerate(headers)] if headers else None,
        "rows": [[cell(value, f"{where}.rows[{r}][{c}]") for c, value in enumerate(row)] + [None] * (wide - len(row)) for r, row in enumerate(rows)],
        "short_rows": [r for r, row in enumerate(rows) if len(row) < wide],
        **{name: text(part[name], f"{where}.{name}") for name in ("title", "source") if part.get(name) is not None},
    }


def _figure(item: Any, where: str, cell: Callable, text: Callable) -> dict[str, Any]:
    if not isinstance(item, dict) or any(name not in FIGURE for name in item):
        raise ValueError(f"{where} must be an object of {', '.join(FIGURE)}")
    if item.get("source") is None:
        raise ValueError(f"{where}: the figure {str(item.get('name'))[:60]!r} has no source; say where it comes from")
    value = cell(item.get("value"), f"{where}.value")
    if value is None or value == "" or isinstance(value, bool):
        raise ValueError(f"{where}.value must be a number or text")
    unit = item.get("unit")
    return {"name": text(item.get("name"), f"{where}.name"), "value": value, "unit": text(unit, f"{where}.unit") if unit is not None else "",
            "source": text(item["source"], f"{where}.source")}


def _texts(part: dict[str, Any]) -> Iterable[str]:
    values = [part.get(name) for name in ("text", "title", "source")]
    for item in part.get("items") or ():
        values += item.values() if isinstance(item, dict) else [item]
    for row in _rows(part) if part["type"] == "table" else ():
        values += row
    return (value for value in values if isinstance(value, str))


def _rows(table: dict[str, Any]) -> list[list[Any]]:
    return ([table["headers"]] if table["headers"] else []) + table["rows"]


# -- what the writers share --------------------------------------------------------------------------------------------------------

def shown(value: Any) -> str:
    """A value as text: every digit that was given, no exponent and no grouping put in."""
    if value is None:
        return ""
    return format(Decimal(repr(value)), "f") if isinstance(value, float) else str(value)


def is_rtl(text: str, otherwise: bool = False) -> bool:
    """The direction of a text is that of its first letter (Unicode Bidirectional Algorithm, P2 and P3)."""
    first = next((b for b in map(unicodedata.bidirectional, text) if b == "L" or b in _RIGHT), None)
    return otherwise if first is None else first in _RIGHT


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def em(text: str) -> float:
    """About how wide a text is on one line."""
    wide = 0.0
    for c in text:
        if unicodedata.category(c) not in ("Mn", "Cf"):
            wide += 1.0 if unicodedata.east_asian_width(c) in "WF" else 0.7 if c.isupper() or c in "mw%@" else 0.3 if c in " .,:;'|!iljtf()[]/-" else 0.56
    return wide


def _longest(value: Any, by_word: bool) -> float:
    text = shown(value)
    return max((em(piece) for piece in (text.split() if by_word else text.split("\n"))), default=0.0) * SPARE


def _words(table: dict[str, Any], pad: float) -> list[float]:
    """The width each column needs for its longest word."""
    return [max(NARROWEST, max(_longest(value, True) for value in column) + pad) for column in zip(*_rows(table))]


def column_widths(table: dict[str, Any], room: float, pad: float = 1.0) -> list[float]:
    """Widths in em by what stands in the columns. Each is as wide as its longest line where the room allows it, else at least as
    wide as its longest word and the rest shared out, the smallest needs first; where even that is too much, all give way alike and words are broken."""
    word = _words(table, pad)
    line = [max(least, max(_longest(value, False) for value in column) + pad) for least, column in zip(word, zip(*_rows(table)))]
    if sum(line) <= room:
        return line
    if sum(word) >= room:
        spare, need = room - NARROWEST * len(word), sum(word) - NARROWEST * len(word)
        return [NARROWEST + (w - NARROWEST) * spare / need if need else room / len(word) for w in word]
    out, spare = list(word), room - sum(word)
    for left, i in enumerate(sorted(range(len(word)), key=lambda i: line[i] - word[i]), start=-len(word)):
        more = min(line[i] - word[i], spare / -left)  # who needs little gets it; one long text does not starve the others
        out[i] += more
        spare -= more
    return out


def _page(document: dict[str, Any]) -> tuple[float, float]:
    """Upright, or across where the words of a table need it."""
    tables = [part for part in document["parts"] if part["type"] == "table"]
    upright, across = ((side - 2 * MARGIN) / SIZE for side in PAGE)
    for table in tables:
        if len(table["rows"][0]) * NARROWEST > across:
            raise ValueError(f"a table of {len(table['rows'][0])} columns does not fit a page, which holds {int(across // NARROWEST)}: ask for xlsx")
    return (PAGE[1], PAGE[0]) if any(sum(_words(table, 1.0)) > upright for table in tables) else PAGE


def _figure_line(figure: dict[str, Any]) -> str:
    return f"{figure['name']}: {' '.join(filter(None, (shown(figure['value']), figure['unit'])))} [{figure['source']}]"


# -- Word -------------------------------------------------------------------------------------------------------------------------

def to_docx(document: dict[str, Any]) -> bytes:
    from docx import Document
    from docx.enum.section import WD_ORIENT
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn
    from docx.shared import Pt

    doc, rtl = Document(), document["rtl"]
    width, height = _page(document)
    section = doc.sections[0]
    section.orientation = WD_ORIENT.LANDSCAPE if width > height else WD_ORIENT.PORTRAIT
    section.page_width, section.page_height = Pt(width), Pt(height)
    section.left_margin = section.right_margin = section.top_margin = section.bottom_margin = Pt(MARGIN)
    doc.core_properties.title = document["title"][:255]  # what the property holds; the whole title stands in the document
    doc.core_properties.author = doc.core_properties.comments = ""

    def mark(name: str, **values: str) -> Any:
        element = OxmlElement(name)
        for key, value in values.items():
            element.set(qn(f"w:{key}"), value)
        return element

    def put(paragraph: Any, text: str, bold: bool = False, end: bool = False) -> None:
        right = is_rtl(text, rtl)
        if end:
            # in a paragraph that runs from the right, Word reads "right" as its end: the left
            paragraph.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        if right:
            paragraph._p.get_or_add_pPr().insert_element_before(
                mark("w:bidi"), "w:adjustRightInd", "w:snapToGrid", "w:spacing", "w:ind", "w:contextualSpacing", "w:mirrorIndents", "w:suppressOverlap",
                "w:jc", "w:textDirection", "w:textAlignment", "w:textboxTightWrap", "w:outlineLvl", "w:divId", "w:cnfStyle", "w:rPr", "w:sectPr", "w:pPrChange")
        for piece, from_right in _pieces(text, right):
            run = paragraph.add_run(piece)
            if bold:
                run.bold = run.font.cs_bold = True
            if from_right:
                run.font.rtl = True

    put(doc.add_heading(level=0), document["title"])
    for part in document["parts"]:
        if part["type"] == "heading":
            put(doc.add_heading(level=part["level"]), part["text"])
        elif part["type"] == "paragraph":
            put(doc.add_paragraph(), part["text"])
        elif part["type"] == "table":
            if part.get("title"):
                title = doc.add_paragraph()
                title.paragraph_format.keep_with_next = True
                put(title, part["title"], bold=True)
            rows = _rows(part)
            table = doc.add_table(rows=len(rows), cols=len(rows[0]), style="Table Grid")
            table.autofit = False
            if rtl:
                table._tbl.tblPr.insert_element_before(
                    mark("w:bidiVisual"), "w:tblStyleRowBandSize", "w:tblStyleColBandSize", "w:tblW", "w:jc", "w:tblCellSpacing", "w:tblInd", "w:tblBorders",
                    "w:shd", "w:tblLayout", "w:tblCellMar", "w:tblLook")
            widths = [Pt(w * SIZE) for w in column_widths(part, (width - 2 * MARGIN) / SIZE, 1.8)]
            for column, w in zip(table.columns, widths):
                column.width = w
            for r, (row, values) in enumerate(zip(table.rows, rows)):
                header = r == 0 and part["headers"] is not None
                if header:
                    row._tr.get_or_add_trPr().append(mark("w:tblHeader"))
                for cell, value, w in zip(row.cells, values, widths):
                    cell.width = w
                    if header:
                        cell._tc.get_or_add_tcPr().append(mark("w:shd", val="clear", color="auto", fill="E7E7E7"))
                    paragraph = cell.paragraphs[0]
                    paragraph.paragraph_format.space_after = Pt(0)
                    put(paragraph, shown(value), bold=header, end=_is_number(value) and not header)
            put(doc.add_paragraph(), f"[{part['source']}]" if part.get("source") else "")
        else:
            for item in part["items"]:
                put(doc.add_paragraph(style="List Bullet"), _figure_line(item) if part["type"] == "figures" else item)
    out = io.BytesIO()
    doc.save(out)
    return out.getvalue()


def _pieces(text: str, right: bool) -> list[tuple[str, bool]]:
    """A text cut where its direction changes. A space or a sign goes with both its neighbours where they agree, else with the
    whole text."""
    kinds = [True if (b := unicodedata.bidirectional(c)) in _RIGHT or b == "AN" else False if b in ("L", "EN") else None for c in text]
    following, after = [right] * len(text), right
    for i in range(len(text) - 1, -1, -1):
        after = after if kinds[i] is None else kinds[i]
        following[i] = after
    out: list[tuple[str, bool]] = []
    before = right
    for c, kind, after in zip(text, kinds, following):
        here = kind if kind is not None else before if before == after else right
        before = before if kind is None else kind
        if out and out[-1][1] == here:
            out[-1] = (out[-1][0] + c, here)
        else:
            out.append((c, here))
    return out


# -- Excel ------------------------------------------------------------------------------------------------------------------------

def to_xlsx(document: dict[str, Any]) -> bytes:
    """The text on the first sheet, each table on a sheet of its own with its headers in the first row. Numbers stay numbers. A text
    stays a text whatever it begins with: "=..." of somebody else must not run in the reader's program."""
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter

    book, rtl = Workbook(), document["rtl"]
    names: set[str] = set()
    first, bold, grey = book.active, Font(bold=True), PatternFill("solid", fgColor="E7E7E7")

    def sheet_name(wanted: str) -> str:
        base = re.sub(r"[\[\]:*?/\\\n\t]", " ", wanted).strip().strip("'").strip() or "Sheet"
        name, n = base[:31].strip(), 1
        while name.casefold() in names or name.casefold() == "history":  # Excel keeps that one for itself
            n += 1
            name = f"{base[:30 - len(str(n))].strip()} {n}"
        names.add(name.casefold())
        return name

    def fill(cell: Any, value: Any, where: str, font: Any = None, background: Any = None) -> None:
        if isinstance(value, int) and not isinstance(value, bool) and len(str(abs(value))) > DIGITS:
            value = str(value)  # Excel would put noughts in place of its last digits
        if isinstance(value, str) and len(value) > CELL_LIMIT:
            raise ValueError(f"{where}: a text of {len(value)} characters does not fit in a cell, which holds {CELL_LIMIT}; ask for docx or pdf")
        cell.value = value
        if isinstance(value, str):
            cell.data_type = "s"
            cell.quotePrefix = value.startswith(("=", "+", "-", "@"))
            cell.alignment = Alignment(wrap_text=True, vertical="top", readingOrder=2 if is_rtl(value, rtl) else 1)
        else:
            cell.alignment = Alignment(vertical="top")
        if font:
            cell.font = font
        if background:
            cell.fill = background

    first.title = sheet_name(document["title"])
    first.sheet_view.rightToLeft = rtl
    lines: list[tuple[list[Any], Any]] = [([document["title"]], Font(bold=True, size=16))]
    for part in document["parts"]:
        if part["type"] == "heading":
            lines += [([], None), ([part["text"]], Font(bold=True, size=max(11, 15 - part["level"])))]
        elif part["type"] == "paragraph":
            lines.append(([part["text"]], None))
        elif part["type"] == "bullets":
            lines += [([f"\u2022 {item}"], None) for item in part["items"]]
        elif part["type"] == "figures":
            lines += [([item["name"], item["value"], item["unit"] or None, item["source"]], None) for item in part["items"]]
        else:
            title = part.get("title") or f"Table {len(book.sheetnames)}"
            sheet = book.create_sheet(sheet_name(title))
            sheet.sheet_view.rightToLeft = rtl
            lines.append(([f"{title} \u2192 {sheet.title}", None, None, part.get("source")], None))
            rows = _rows(part)
            for r, row in enumerate(rows, start=1):
                header = r == 1 and part["headers"] is not None
                for c, value in enumerate(row, start=1):
                    fill(sheet.cell(r, c), value, f"table {title[:60]!r}, row {r}, column {c}", bold if header else None, grey if header else None)
            for c, column in enumerate(zip(*rows), start=1):
                sheet.column_dimensions[get_column_letter(c)].width = _characters(column, 60)
            if part["headers"]:
                sheet.freeze_panes = "A2"
    for r, (values, font) in enumerate(lines, start=1):
        for c, value in enumerate(values, start=1):
            fill(first.cell(r, c), value, f"row {r} of the first sheet", font)
    for c in range(1, 5):
        first.column_dimensions[get_column_letter(c)].width = _characters([values[c - 1] for values, _ in lines if len(values) >= c], 90 if c == 1 else 50)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _characters(column: Iterable[Any], most: float) -> float:
    """A width of Excel: how many digits stand side by side."""
    return round(min(most, max(8.0, max((_longest(value, False) for value in column), default=0.0) / 0.56 + 2)), 1)


# -- PDF --------------------------------------------------------------------------------------------------------------------------

def to_pdf(document: dict[str, Any]) -> bytes:
    import fitz

    return _Pdf(fitz, document).written()


class _Pdf:
    CSS = f"body {{ margin: 0; }} p {{ font-family: sans-serif; font-size: {SIZE}pt; line-height: 1.3; margin: 0; }}"
    CELL = 4.0  # points between a cell's edge and its text

    def __init__(self, fitz: Any, document: dict[str, Any]):
        self.fitz, self.document, self.rtl = fitz, document, document["rtl"]
        self.width, self.height = _page(document)
        self.left, self.right, self.bottom = MARGIN, self.width - MARGIN, self.height - MARGIN
        self.out = io.BytesIO()
        self.writer = fitz.DocumentWriter(self.out)
        self.boxes: list[tuple[int, Any, bool]] = []  # page, rectangle, grey
        self.pages = 0
        self.turn()

    def turn(self) -> None:
        if self.pages:
            self.writer.end_page()
        self.device = self.writer.begin_page(self.fitz.Rect(0, 0, self.width, self.height))
        self.pages += 1
        self.y = MARGIN

    def story(self, text: str, room: float, size: float = SIZE, bold: bool = False, end: bool = False) -> Any:
        right = is_rtl(text, self.rtl)
        body = "<br/>".join(html.escape(self.breakable(line, room / size)) or "&nbsp;" for line in text.split("\n"))
        align = "right" if end else "left"  # in a text that runs from the right, "right" is its end here: the left
        return self.fitz.Story(f'<p dir="{"rtl" if right else "ltr"}" style="font-size:{size}pt;text-align:{align}">{f"<b>{body}</b>" if bold else body}</p>',
                               user_css=self.CSS)

    @staticmethod
    def breakable(line: str, room: float) -> str:
        """A word that is wider than its place is broken where the place ends; joined letters stay joined."""
        def pieces(word: re.Match) -> str:
            if em(word[0]) * SPARE <= room:
                return word[0]
            out, wide = [""], 0.0
            for c in word[0]:
                wide += em(c) * SPARE
                if wide > room and out[-1]:
                    out.append("")
                    wide = em(c) * SPARE
                out[-1] += c
            return ("\u200d\u200b\u200d" if is_rtl(word[0]) else "\u200b").join(out)
        return re.sub(r"\S+", pieces, line)

    def height_of(self, story: Any, room: float) -> float:
        _, filled = story.place(self.fitz.Rect(0, 0, room, 1_000_000))
        story.reset()
        return filled[3]

    def text(self, text: str, size: float = SIZE, bold: bool = False, before: float = 0, after: float = 5, stay: float = 0) -> None:
        """A text over as many pages as it needs. ``stay``: the room that must be left under it, for what it stands over."""
        story = self.story(text, self.right - self.left, size, bold)
        self.y += before if self.y > MARGIN else 0
        if self.y + min(self.height_of(story, self.right - self.left), 2.6 * size) + stay > self.bottom:
            self.turn()
        self.flow([(story, self.left, self.right)])
        self.y += after

    def flow(self, stories: list[tuple[Any, float, float]], box: Callable[[float, float], None] | None = None, again: Callable[[], None] | None = None) -> None:
        """Stories side by side from here on, over as many pages as they need."""
        waiting, stuck = list(stories), False
        while True:
            top = low = self.y
            left_over = []
            for story, left, right in waiting:
                more, filled = story.place(self.fitz.Rect(left, top, right, self.bottom))
                story.draw(self.device)
                low = max(low, min(filled[3], self.bottom))
                if more:
                    left_over.append((story, left, right))
            if box:
                box(top, low)
            self.y, waiting = low, left_over
            if not waiting:
                return
            if low == top and stuck:
                raise ValueError("a part of the document does not fit a page")
            stuck = low == top
            self.turn()
            if again:
                again()

    def table(self, part: dict[str, Any]) -> None:
        widths = [w * SIZE for w in column_widths(part, (self.right - self.left) / SIZE)]
        edges = [self.left + sum(widths[:i]) for i in range(len(widths) + 1)]
        if self.rtl:
            edges = [self.right - (edge - self.left) for edge in edges]
        columns = [(min(a, b), max(a, b)) for a, b in zip(edges, edges[1:])]
        page = self.bottom - MARGIN

        def row(values: list[Any], header: bool) -> None:
            stories = [(self.story(shown(value), b - a - 2 * self.CELL, bold=header, end=_is_number(value) and not header), a + self.CELL, b - self.CELL)
                       for n, (value, (a, b)) in enumerate(zip(values, columns)) if n == 0 or shown(value)]  # an empty row is one line high
            tall = max(self.height_of(story, b - a) for story, a, b in stories) + 2 * self.CELL
            # a row stays whole where it fits a page; a taller one starts here if some lines of it do
            if self.y + (tall if tall < page / 2 else 40) > self.bottom:
                self.turn()
                if not header:
                    head()

            def box(top: float, low: float) -> None:
                self.boxes.extend((self.pages - 1, self.fitz.Rect(a, top - self.CELL, b, low + self.CELL), header) for a, b in columns)

            def again() -> None:
                if not header:
                    head()
                self.y += self.CELL

            self.y += self.CELL
            self.bottom -= self.CELL
            self.flow(stories, box, again)
            self.bottom += self.CELL
            self.y += self.CELL

        def head() -> None:
            if part["headers"]:
                row(part["headers"], True)

        if part.get("title"):
            self.text(part["title"], bold=True, before=6, after=3, stay=60)
        head()
        for values in part["rows"]:
            row(values, False)
        self.y += 4
        if part.get("source"):
            self.text(f"[{part['source']}]", size=SIZE - 1.5)
        self.y += 4

    def bullet(self, text: str) -> None:
        if self.y + 2.6 * SIZE > self.bottom:
            self.turn()
        inset, left, right = 14.0, self.left, self.right
        dot, body = ((right - inset, right), (left, right - inset)) if is_rtl(text, self.rtl) else ((left, left + inset), (left + inset, right))
        self.flow([(self.story(text, body[1] - body[0]), *body), (self.fitz.Story("<p>\u2022</p>", user_css=self.CSS), dot[0] + 5, dot[1])])
        self.y += 3

    def written(self) -> bytes:
        self.text(self.document["title"], size=20, bold=True, after=10)
        for part in self.document["parts"]:
            if part["type"] == "heading":
                self.text(part["text"], size=max(SIZE, 17 - 1.5 * part["level"]), bold=True, before=8, stay=40)
            elif part["type"] == "paragraph":
                self.text(part["text"])
            elif part["type"] == "table":
                self.table(part)
            else:
                for item in part["items"]:
                    self.bullet(_figure_line(item) if part["type"] == "figures" else item)
                self.y += 3
        self.writer.end_page()
        self.writer.close()
        with self.fitz.open("pdf", self.out.getvalue()) as pdf:
            for number, page in enumerate(pdf):
                shape = page.new_shape()
                for grey, fill in ((False, None), (True, (0.9, 0.9, 0.9))):
                    if boxes := [box for at, box, shaded in self.boxes if (at, shaded) == (number, grey)]:
                        for box in boxes:
                            shape.draw_rect(box)
                        shape.finish(color=(0.6, 0.6, 0.6), fill=fill, width=0.5)
                shape.commit(overlay=False)
            if self.pages > 1:
                for page in pdf:
                    page.insert_text((self.width / 2 - 10, self.height - MARGIN / 2), f"{page.number + 1} / {self.pages}", fontsize=8)
            pdf.set_metadata({"title": self.document["title"]})
            pdf.subset_fonts()
            return pdf.tobytes(garbage=3, deflate=True)


WRITERS: dict[str, Callable[[dict[str, Any]], bytes]] = {"docx": to_docx, "xlsx": to_xlsx, "pdf": to_pdf}
