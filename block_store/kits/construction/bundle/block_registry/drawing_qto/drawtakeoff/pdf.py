"""What a PDF drawing holds: its lines and closed shapes in page points, its texts with their places, its room sizes.

A page that is stored turned is given as it is seen: every place is on the page the reader looks at.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import pymupdf as fitz  # its old name prints a warning on standard output from 1.28.2 on

from . import scan
from .cells import GAP, LEAST_RULE, WAYS, cells_of, frame
from .checks import Refused, ends_with
from .outline import Edge, Ring, cubic, filled, line, near

#: Two ends this close, in points, are one point.
TOUCH = 0.01
#: Lines shorter than this, in points, are counted and not listed: the strokes of a hatch or of letters drawn as lines.
SHORTEST = 0.5
#: A page's drawing instructions beyond this size are not measured: each line becomes a record in memory.
MOST_PAGE_BYTES = 8_000_000
#: The ruled lines of a title block are looked for on a page up to this size, and among so many lines: read one by one they take
#: about two seconds for each 8,000,000 bytes and hardly more memory than the page's own text; among more lines each look takes long.
MOST_RULE_BYTES, MOST_RULES = 64_000_000, 200_000
MOST_PAGES = 50
MOST_ROWS = 500
#: A page with less text than this is a plot whose letters are drawn, or a scan.
LITTLE_TEXT = 80
#: A page with that little text and more drawing instructions than this, in bytes, has its letters drawn as lines.
DENSE = 20_000
#: A picture over this much of the page, with fewer letters typed on it than the second, is a scan with a stamp on it.
SCAN_SHARE, SCAN_TEXT = 0.6, 600
#: A picture over this much of a page that is no scan is named: words in it are not read.
PICTURE_SHARE = 0.25


@contextmanager
def opened(path: str) -> Iterator[Any]:
    try:
        doc = fitz.open(path, filetype="pdf")
    except Exception as exc:
        raise Refused("The file could not be read as a PDF.") from exc
    try:
        if not doc.is_pdf:
            raise Refused("The file could not be read as a PDF.")
        if doc.needs_pass:
            raise Refused("The PDF is locked with a password. Save it without one.")
        if doc.page_count == 0:
            raise Refused("The PDF has no pages.")
        if doc.is_repaired and not ends_with(path, b"%%EOF"):
            raise Refused("The PDF is cut short: its end is missing, so texts or lines of it can be missing too. Export or copy it "
                          "again.")
        yield doc
    finally:
        doc.close()


def page_of(doc: Any, number: int) -> Any:
    if number > doc.page_count:
        raise Refused(f"The PDF has {doc.page_count} page{'s' if doc.page_count != 1 else ''}; there is no page {number}.")
    return doc[number - 1]


#: AutoCAD plots its own drawn letters as lines and keeps what they say in a mark that carries this name.
DRAWN_LETTERS = "AutoCAD SHX Text"


def is_drawn_letters(mark: Any) -> bool:
    return (mark.info or {}).get("title") == DRAWN_LETTERS


def _way(x: float, y: float) -> tuple[int, int]:
    return ((1 if x > 0 else -1), 0) if abs(x) >= abs(y) else (0, (1 if y > 0 else -1))


def lift_marks(page: Any) -> tuple[list[tuple[str, Any]], int]:
    """Take the marks off an opened page, for what a reviewer drew and wrote on a plot is no part of the drawing.
    ``(what letters plotted as lines say, each with its box; how many marks were a person's)``."""
    letters, others = [], 0
    mark = page.first_annot
    while mark:
        if is_drawn_letters(mark):
            letters.append(((mark.info or {}).get("content") or "", fitz.Rect(mark.rect)))
        elif mark.type[1] != "Popup":
            others += 1
        mark = page.delete_annot(mark)
    return letters, others


def _spans(page: Any) -> list[dict[str, Any]]:
    """Every typed run of text with its box, its size and the way it runs, as the page is stored. ``slant``: it runs neither
    level nor upright."""
    out = []
    lines = (text_line for block in page.get_text("dict").get("blocks", []) for text_line in block.get("lines", []))
    for number, text_line in enumerate(lines):
        x, y = text_line.get("dir", (1.0, 0.0))
        for span in text_line.get("spans", []):
            if span.get("text", "").strip():
                out.append({"text": span["text"], "bbox": tuple(span["bbox"]), "size": float(span.get("size", 0.0)), "way": _way(x, y),
                            "slant": min(abs(x), abs(y)) > 0.05, "line": number})
    return out


def _drawn_letters(page: Any, letters: list[tuple[str, Any]], typed: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """What letters that were plotted as lines say, from the marks the CAD program left for them, each text once."""
    main = _way_of_text(typed) if typed else _way(*_turned_way((1.0, 0.0), page.derotation_matrix))
    held: dict[str, list[Any]] = {}
    for span in typed:
        held.setdefault("".join(span["text"].split()).upper(), []).append(fitz.Rect(span["bbox"]))
    out = []
    for said, box in letters:
        lines = [t.strip() for t in re.split(r"[\r\n]+", said) if t.strip()]
        for i, text in enumerate(lines):
            key = "".join(text.split()).upper()
            if any((box & other).get_area() > 0.5 * min(box.get_area(), other.get_area()) for other in held.get(key, ())):
                continue  # drawn twice in one place, or typed over
            held.setdefault(key, []).append(box)
            level = box.width >= box.height if main[1] == 0 else box.height >= box.width
            across = main if level or len(text) <= 2 else ((0, -1) if main[1] == 0 else (1, 0))
            n = len(lines)
            if across[1] == 0:
                k = i if across[0] > 0 else n - 1 - i
                part = (box.x0, box.y0 + box.height * k / n, box.x1, box.y0 + box.height * (k + 1) / n)
            else:
                k = i if across[1] < 0 else n - 1 - i
                part = (box.x0 + box.width * k / n, box.y0, box.x0 + box.width * (k + 1) / n, box.y1)
            high = part[3] - part[1] if across[1] == 0 else part[2] - part[0]
            out.append({"text": text, "bbox": part, "size": 0.75 * high, "way": across, "slant": False})
    return out


def _turned_way(way: tuple[float, float], turn: Any) -> tuple[float, float]:
    """A direction after a turn of the page."""
    return way[0] * turn.a + way[1] * turn.c, way[0] * turn.b + way[1] * turn.d


def _placed(span: dict[str, Any], turn: Any) -> dict[str, Any]:
    box = fitz.Rect(span["bbox"]) * turn
    way = _way(*_turned_way(span["way"], turn))
    return {"text": span["text"], "x0": box.x0, "y0": box.y0, "x1": box.x1, "y1": box.y1, "size": span["size"],
            "way": "slant" if span["slant"] else {(1, 0): "level", (0, -1): "up", (0, 1): "down", (-1, 0): "over"}[way],
            **{k: span[k] for k in ("sure", "line") if k in span}}


def spans(page: Any) -> list[dict[str, Any]]:
    """Every run of text on the page as it is seen, with its size and its box. The marks are taken off the page."""
    letters, _ = lift_marks(page)
    typed = _spans(page)
    return [_placed(span, page.rotation_matrix) for span in typed + _drawn_letters(page, letters, typed)]


def _way_of_text(found: list[dict[str, Any]]) -> tuple[int, int]:
    """The way most of the letters run on the stored page."""
    letters: dict[tuple[int, int], int] = {}
    for span in found:
        letters[span["way"]] = letters.get(span["way"], 0) + len(span["text"])
    return max(letters, key=lambda w: letters[w]) if letters else (1, 0)


def upright_turn(page: Any) -> int:
    """The turn, in degrees, that a page must be stored with for most of its text to read from left to right."""
    return {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}[_way_of_text(_spans(page))]


def picture_share(page: Any) -> float:
    """How much of the page its largest picture covers, 0 to 1."""
    whole = page.rect.get_area() or 1.0
    return max(((fitz.Rect(i["bbox"]) & page.rect).get_area() / whole for i in page.get_image_info()), default=0.0)


class Written:
    """All that is written on a page, turned so that most of it reads from left to right, however the sheet was stored: a
    title block is found by where it stands on the sheet a person reads.

    The marks are taken off the page: ``marks`` says how many were a reviewer's. A page that is a picture is read by tesseract. ``ocr`` says that it was, ``unread`` why it was not, or what of the page
    was not read."""

    def __init__(self, page: Any, *, ocr: bool = True, language: str = "eng") -> None:
        letters, self.marks = lift_marks(page)
        found = _spans(page)
        found += _drawn_letters(page, letters, found)
        chars = sum(len(s["text"].strip()) for s in found)
        self.typed = chars
        self.share = picture_share(page)
        self.ocr, self.unread, self.letters_drawn = False, "", False
        #: The ruled lines of a page that is a picture, on the page as it is seen.
        self.lines: list[tuple[Any, Any]] = []
        self.blank = not found and not page.get_images() and not page.get_contents()
        # a scan may carry a typed stamp or number; a plan on a photograph carries much more
        scanned = (self.share >= SCAN_SHARE and chars < SCAN_TEXT) or (chars < LITTLE_TEXT and bool(page.get_images()))
        self.letters_drawn = not scanned and not self.blank and (chars == 0 or (chars < LITTLE_TEXT and len(page.read_contents() or b"") > DENSE))
        if (scanned or self.letters_drawn) and not ocr:
            self.unread = "This page is a scan and was not read (ocr is off)." if scanned else (
                "This page has hardly any text: its letters may be drawn as lines, and they were not read (ocr is off).")
        elif scanned or self.letters_drawn:
            try:
                words, turn, self.lines = scan.words_of(page, language)
            except Refused as exc:
                self.unread = str(exc) if scanned or str(exc) != scan.NO_TESSERACT else (
                    "This page has hardly any text; letters that are drawn as lines can only be read by the tesseract program, "
                    "which is not installed here.")
            else:
                back, way = page.derotation_matrix, scan.quarter(turn)
                boxes = [fitz.Rect(s["bbox"]) for s in found]
                for word in words:
                    box = fitz.Rect(word["box"]) * back
                    middle = fitz.Point((box.x0 + box.x1) / 2, (box.y0 + box.y1) / 2)
                    if not any(middle in b for b in boxes):  # typed words are known already
                        found.append({"text": word["text"], "bbox": tuple(box), "size": word["size"], "slant": False, "sure": word["sure"],
                                      "way": _way(*_turned_way(way, back))})
                self.ocr = bool(words)
                if not words and not chars:
                    self.unread = "This page is a scan and no text could be read on it." if scanned else "No text could be read on this page."
        elif self.share >= PICTURE_SHARE:
            self.unread = (f"A picture covers {self.share:.0%} of this page. Words that are part of the picture were not read; the typed ones "
                           "were.")
        way = _way_of_text(found)
        size = page.rect * page.derotation_matrix
        w, h = abs(size.width), abs(size.height)
        turn, seen = {(1, 0): (fitz.Matrix(1, 0, 0, 1, 0, 0), (w, h)), (0, -1): (fitz.Matrix(0, 1, -1, 0, h, 0), (h, w)),
                      (0, 1): (fitz.Matrix(0, -1, 1, 0, 0, w), (h, w)), (-1, 0): (fitz.Matrix(-1, 0, 0, -1, w, h), (w, h))}[way]
        #: From the page as it is seen to the page turned to be read.
        self.from_seen = page.derotation_matrix * turn
        self.width, self.height = seen
        self.runs = [{**_placed(s, turn), "id": i} for i, s in enumerate(found)]

    @property
    def text(self) -> str:
        """The words line by line."""
        return "\n".join(c["text"] for way in WAYS for c in cells_of(frame(self.runs, way), 2.0, GAP))

    def place(self, box: Any) -> tuple[float, float, float, float]:
        """A box of the page as it is seen, on the page turned to be read."""
        out = fitz.Rect(box) * self.from_seen
        return out.x0, out.y0, out.x1, out.y1

    def point(self, at: Any) -> tuple[float, float]:
        """A point of the page as it is seen, on the page turned to be read."""
        out = fitz.Point(at) * self.from_seen
        return out.x, out.y


class Reader:
    """The pages of one drawing, each read once: a scan takes its time."""

    def __init__(self, ocr: bool = True, language: str = "eng") -> None:
        self.ocr, self.language = ocr, language
        self._pages: dict[int, Written] = {}

    def written(self, page: Any) -> Written:
        if page.number not in self._pages:
            self._pages[page.number] = Written(page, ocr=self.ocr, language=self.language)
        return self._pages[page.number]


def is_picture(page: Any) -> bool:
    """The page holds a picture and hardly any text: a scan."""
    return bool(page.get_images()) and len(page.get_text().strip()) < LITTLE_TEXT


def ruled_lines(page: Any, most_bytes: int = MOST_RULE_BYTES) -> tuple[list[tuple[Any, Any]], str]:
    """``(the level and upright straight lines of a page, each as its two ends; why they were not looked at)``: what a ruled
    cell is bounded by, whatever shape a line is a part of. Each stroke is looked at and let go, so a heavy page takes no memory."""
    if len(page.read_contents() or b"") > most_bytes:
        return [], (f"Its drawing instructions are over {most_bytes:,} bytes, so its ruled lines were not looked at: a title of several lines can "
                    "be cut short, and a field can lack its value. Give a higher max_page_bytes.")
    m, out = tuple(page.rotation_matrix), []

    def sides(*corners: Any) -> None:
        points = [(x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]) for x, y in corners]
        for a, b in zip(points, points[1:] + (points[:1] if len(points) > 2 else [])):
            x, y = abs(a[0] - b[0]), abs(a[1] - b[1])
            if len(out) <= MOST_RULES and ((y <= 0.5 and x >= LEAST_RULE) or (x <= 0.5 and y >= LEAST_RULE)):
                out.append((a, b))

    def stroke(path: dict[str, Any]) -> None:
        for kind, *what in path.get("items", ()):
            if kind == "l":
                sides(*what)
            elif kind == "re":
                x0, y0, x1, y1 = what[0]
                sides((x0, y0), (x1, y0), (x1, y1), (x0, y1))
            elif kind == "qu":
                upper_left, upper_right, lower_left, lower_right = what[0]
                sides(upper_left, upper_right, lower_right, lower_left)

    page.get_cdrawings(callback=stroke)
    if len(out) > MOST_RULES:
        return [], (f"It has more than {MOST_RULES:,} level and upright lines, so the ones of its title block were not looked for: a title of several "
                    "lines can be cut short, and a field can lack its value.")
    return out, ""


class PageShapes:
    """The open lines and the closed shapes a page draws, in points."""

    def __init__(self, page: Any, most_bytes: int = MOST_PAGE_BYTES) -> None:
        self.lines: list[dict[str, Any]] = []
        self.shapes: list[dict[str, Any]] = []
        self.short = 0
        self.crossed = 0
        self.too_dense = len(page.read_contents() or b"") > most_bytes
        if self.too_dense:
            return
        self._seen = tuple(page.rotation_matrix)
        waiting: list[Edge] = []  # an open line that the next stroke may go on
        pen: Any = None
        for path in page.get_drawings():
            runs, rings = self._runs(path)
            if path["type"] != "s":
                # a filled path closes itself, and an outline in an outline cuts a hole
                rings += [[*run, line(run[-1].end, run[0].start)] for run in runs if len(run) > 1 or not _straight(run)]
                alone = [run for run in runs if len(run) == 1 and _straight(run)]
                self._filled([Ring(r) for r in rings])
                for run in alone:
                    self._open(run)
                continue
            for ring in rings:
                self._closed(Ring(ring))
            style = (path.get("color"), path.get("width"), path.get("layer"))
            for run in runs:
                if waiting and style == pen and near(waiting[-1].end, run[0].start, TOUCH):
                    waiting += run
                else:
                    self._open(waiting)
                    waiting, pen = list(run), style
                if len(waiting) > 1 and near(waiting[-1].end, waiting[0].start, TOUCH):
                    self._closed(Ring(waiting))
                    waiting = []
        self._open(waiting)

    def _at(self, point: Any) -> tuple[float, float]:
        m, (x, y) = self._seen, point
        return (x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5])

    def _runs(self, path: dict[str, Any]) -> tuple[list[list[Edge]], list[list[Edge]]]:
        """``(open runs, closed outlines)`` of one path: its pieces joined where one goes on from the last."""
        runs: list[list[Edge]] = []
        rings: list[list[Edge]] = []
        for item in path["items"]:
            if item[0] == "re":
                r = item[1]
                corners = [self._at(p) for p in ((r.x0, r.y0), (r.x1, r.y0), (r.x1, r.y1), (r.x0, r.y1))]
                rings.append([line(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
                continue
            if item[0] == "qu":
                q = item[1]
                corners = [self._at(p) for p in (q.ul, q.ur, q.lr, q.ll)]
                rings.append([line(a, b) for a, b in zip(corners, corners[1:] + corners[:1])])
                continue
            points = [self._at(p) for p in item[1:]]
            edge = line(*points) if item[0] == "l" else cubic(*points)
            if runs and near(runs[-1][-1].end, edge.start, TOUCH) and not (
                    len(runs[-1]) > 1 and near(runs[-1][-1].end, runs[-1][0].start, TOUCH)):
                runs[-1].append(edge)
            else:
                runs.append([edge])
        if path.get("closePath") and runs and len(runs[-1]) > 1:
            runs[-1].append(line(runs[-1][-1].end, runs[-1][0].start))
        shut = [len(r) > 1 and near(r[-1].end, r[0].start, TOUCH) for r in runs]
        return [r for r, s in zip(runs, shut) if not s], rings + [r for r, s in zip(runs, shut) if s]

    def _open(self, run: list[Edge]) -> None:
        for edge in run:
            if edge.length < SHORTEST:
                self.short += 1
                continue
            self.lines.append({"type": "line" if len(edge.points) == 2 else "curve", "length_pt": round(edge.length, 3),
                               "start": _r(edge.start), "end": _r(edge.end), "_length": edge.length})

    def _filled(self, rings: list[Ring]) -> None:
        rings = [r for r in rings if not r.flat]
        if len(rings) == 1:
            self._closed(rings[0])
        elif rings:
            if any(r.crosses for r in rings):
                self.crossed += 1
                return
            area, holes = filled(rings)
            self._keep(max(rings, key=lambda r: r.area), area, holes, [p for r in rings for p in r.points])

    def _closed(self, ring: Ring) -> None:
        if ring.flat:
            return
        if ring.crosses:
            self.crossed += 1
            return
        self._keep(ring, ring.area, 0, ring.points)

    def _keep(self, ring: Ring, area: float, holes: int, points: list[Any]) -> None:
        xs, ys = [p[0] for p in points], [p[1] for p in points]
        box = [min(xs), min(ys), max(xs), max(ys)]
        width, height = box[2] - box[0], box[3] - box[1]
        if max(width, height) < SHORTEST:
            self.short += 1
            return
        corners = _corners(ring) if all(len(e.points) == 2 for e in ring.edges) else None
        is_box = holes == 0 and corners is not None and len(corners) == 4 and math.isclose(area, width * height, rel_tol=1e-4)
        self.shapes.append({
            "type": "rect" if is_box else "outline",
            **({"width_pt": round(width, 3), "height_pt": round(height, 3)} if is_box else {}),
            "area_pt2": round(area, 3), "perimeter_pt": round(ring.length, 3), "bbox_pt": _r(box),
            **({"holes": holes} if holes else {}),
            **({"corners_pt": [_r(c) for c in corners]} if corners and not is_box and len(corners) <= 60 else {}),
            "_area": area, "_corners": corners or []})


def _straight(run: list[Edge]) -> bool:
    return all(len(e.points) == 2 for e in run)


def _corners(ring: Ring) -> list[tuple[float, float]]:
    """The corners of a straight-sided outline: a point in the middle of a side is no corner."""
    points = ring.points
    out = []
    for i, p in enumerate(points):
        a, b = points[i - 1], points[(i + 1) % len(points)]
        turn = (p[0] - a[0]) * (b[1] - p[1]) - (p[1] - a[1]) * (b[0] - p[0])
        if abs(turn) > 1e-3 * math.dist(a, p) * math.dist(p, b):
            out.append(p)
    return out


def _r(values: Any) -> list[float]:
    return [round(v, 2) for v in values]


# A plan writes a room's size under its name: "BEDROOM 1  4.00 X 3.60". Metres are written with one or two decimals, after a
# point or a comma, and product sizes in whole millimetres (a 600x600 tile), so the decimals tell a room from a tile.
# The name is in whatever language the sheet is.
_SIZES = r"(?<![\d.,])(\d{1,2}[.,]\d{1,2})\s*m?\s*[Xx\u00d7]\s*(\d{1,2}[.,]\d{1,2})(?![\d.,]*\d)"
_ROOM = re.compile(r"((?<![^\W\d_])[^\W\d_][\w &/.'\u2019\-]{1,30}?)[\s(]*" + _SIZES)
_TWO_SIZES = re.compile(_SIZES)
#: Smaller than a cupboard or larger than a hall is a grid mark, a level or a plot.
ROOM_LEAST_M, ROOM_MOST_M = 0.6, 60.0


def rooms(text: str) -> list[dict[str, Any]]:
    """The rooms whose sizes the drawing writes, in metres."""
    return _rooms(text)[0]


def _rooms(text: str) -> tuple[list[dict[str, Any]], list[str]]:
    """``(rooms, sizes that were written in metres and taken for no room)``: one without a name, or too small or too large."""
    text = " ".join((text or "").split())
    out, taken = [], set()
    for m in _ROOM.finditer(text):
        width, depth = (float(m.group(i).replace(",", ".")) for i in (2, 3))
        name = m.group(1).strip(" -.&/")
        if name and all(ROOM_LEAST_M <= v <= ROOM_MOST_M for v in (width, depth)):
            taken.add(m.start(2))
            out.append({"name": name, "width_m": width, "depth_m": depth, "area_m2": round(width * depth, 2),
                        "perimeter_m": round(2 * (width + depth), 2)})
    return out, [m.group(0) for m in _TWO_SIZES.finditer(text) if m.start(1) not in taken]


def measure(path: str, *, page: int | None = None, pdf_scale_factor: float | None = None, max_pages: int = MOST_PAGES,
            max_rows: int = MOST_ROWS, max_page_bytes: int = MOST_PAGE_BYTES, ocr: bool = True, ocr_language: str = "eng",
            reader: Reader | None = None) -> dict[str, Any]:
    """Lengths and areas in page points, and rooms in metres, page by page. ``pdf_scale_factor`` is metres in one point.

    ``reader``: the caller reads the texts as well, from the same pages, so one with words and no line is not refused here."""
    pages, lines, shapes, found_rooms, notes, no_room = [], [], [], [], [], []
    text_seen, whole_sheet = False, reader is not None
    reader = reader or Reader(ocr, ocr_language)
    with opened(path) as doc:
        numbers = [page] if page is not None else range(1, min(doc.page_count, max_pages) + 1)
        for number in numbers:
            sheet = page_of(doc, number)
            written = reader.written(sheet)  # it takes the reviewers' marks off, so that they are not measured
            drawn = PageShapes(sheet, max_page_bytes)
            text = sheet.get_text() if not written.ocr else ""
            here, others = _rooms(text)
            source, unread = "text", written.unread
            if not here:  # letters drawn as lines, or a picture that was read
                here, others = _rooms(written.text)
                source = "ocr" if written.ocr else "text"
            text_seen = text_seen or bool(written.runs)
            no_room += others
            if drawn.too_dense:
                unread = (f"{unread} " if unread else "") + (f"This page's drawing instructions are over {max_page_bytes:,} bytes, so its lines were not measured. "
                          "Give a higher max_page_bytes to measure them.")
            found_rooms += [{**room, "page": number, "source": source} for room in here]
            row = {"page": number, "width_pt": round(sheet.rect.width, 2), "height_pt": round(sheet.rect.height, 2),
                   "lines": len(drawn.lines), "length_pt": round(sum(x["_length"] for x in drawn.lines), 3),
                   "closed_shapes": len(drawn.shapes), "area_pt2": round(sum(s["_area"] for s in drawn.shapes), 3),
                   "rooms": len(here), "rows_cut_short": max(len(drawn.lines), len(drawn.shapes)) > max_rows,
                   "short_lines_not_listed": drawn.short, "shapes_crossing_themselves": drawn.crossed,
                   **({"review_marks_not_measured": written.marks} if written.marks else {}), **({"not_read": unread} if unread else {})}
            pages.append(row)
            lines += [{"page": number, **x} for x in drawn.lines[:max_rows]]
            shapes += [{"page": number, **s} for s in sorted(drawn.shapes, key=lambda s: -s["_area"])[:max_rows]]
        total_pages = doc.page_count
    if not (any(p["lines"] or p["closed_shapes"] for p in pages) or found_rooms or (whole_sheet and text_seen)):
        raise Refused(next((p["not_read"] for p in pages if "not_read" in p),
                           "The drawing has nothing to measure: no line, no closed shape and no room size was found."))
    k = pdf_scale_factor
    out: dict[str, Any] = {
        "status": "success", "source_format": "pdf", "pages_in_file": total_pages, "pages": pages,
        "measurements_count": sum(p["lines"] for p in pages), "areas_count": sum(p["closed_shapes"] for p in pages),
        "measurements": [_scaled(x, k) for x in lines], "areas": [_scaled(s, k) for s in shapes],
        "total_length_pt": round(sum(p["length_pt"] for p in pages), 3),
        "total_area_pt2": round(sum(p["area_pt2"] for p in pages), 3),
        "rooms_count": len(found_rooms), "rooms": found_rooms,
        **({"sizes_that_are_no_room": sorted(set(no_room))} if no_room else {}),
        "net_room_area_m2": round(sum((r["area_m2"] for r in found_rooms), 0.0), 2),
        "room_perimeter_m": round(sum((r["perimeter_m"] for r in found_rooms), 0.0), 2),
        "notes": [("Lengths and areas of a PDF are in page points (72 to an inch of paper). A sheet has its own scale: 'sheet' "
                   "checks the printed one and gives square metres, or give pdf_scale_factor, the metres in one point."),
                  "Total areas add every closed shape, also one drawn inside another. Room sizes are the ones the sheet writes."],
    }
    if no_room:
        notes.append("Sizes written in metres that were not taken for a room, for they have no name or are too small or too large for one, are "
                     "listed in sizes_that_are_no_room.")
    if any(r["source"] == "ocr" for r in found_rooms):
        notes.append("Rooms with source 'ocr' were read from a picture of the page: check them against the sheet.")
    if page is None and total_pages > max_pages:
        notes.append(f"Only the first {max_pages} of {total_pages} pages were read.")
    out["notes"] += notes
    if k is not None:
        out["pdf_scale_factor"] = k
        out["total_length_m"] = round(out["total_length_pt"] * k, 3)
        out["total_area_m2"] = round(out["total_area_pt2"] * k * k, 3)
    return out


def _scaled(row: dict[str, Any], metres_per_pt: float | None) -> dict[str, Any]:
    out = {k: v for k, v in row.items() if not k.startswith("_")}
    if metres_per_pt is not None:
        if "_length" in row:
            out["length_m"] = round(row["_length"] * metres_per_pt, 4)
        if "_area" in row:
            out["area_m2"] = round(row["_area"] * metres_per_pt ** 2, 4)
    return out
