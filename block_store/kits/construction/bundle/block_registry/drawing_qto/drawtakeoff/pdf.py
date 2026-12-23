"""What a PDF drawing holds: its lines and closed shapes in page points, its texts with their places, its room sizes.

A page that is stored turned is given as it is seen: every place is on the page the reader looks at.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import fitz  # PyMuPDF

from . import scan
from .checks import Refused
from .outline import Edge, Ring, cubic, filled, line, near

#: Two ends this close, in points, are one point.
TOUCH = 0.01
#: Lines shorter than this, in points, are counted and not listed: the strokes of a hatch or of letters drawn as lines.
SHORTEST = 0.5
#: A page's drawing instructions beyond this size are not measured: each line becomes a record in memory.
MOST_PAGE_BYTES = 8_000_000
MOST_PAGES = 50
MOST_ROWS = 500
#: A page with less text than this is a plot whose letters are drawn, or a scan.
LITTLE_TEXT = 80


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
        yield doc
    finally:
        doc.close()


def page_of(doc: Any, number: int) -> Any:
    if number > doc.page_count:
        raise Refused(f"The PDF has {doc.page_count} page{'s' if doc.page_count != 1 else ''}; there is no page {number}.")
    return doc[number - 1]


def _spans(page: Any) -> Iterator[tuple[dict[str, Any], tuple[int, int]]]:
    """Every run of text with the way it runs, as the page is stored."""
    for block in page.get_text("dict").get("blocks", []):
        for text_line in block.get("lines", []):
            x, y = text_line.get("dir", (1.0, 0.0))
            way = ((1 if x > 0 else -1), 0) if abs(x) >= abs(y) else (0, (1 if y > 0 else -1))
            for span in text_line.get("spans", []):
                if span.get("text", "").strip():
                    yield span, way


def _placed(span: dict[str, Any], turn: Any) -> dict[str, Any]:
    box = fitz.Rect(span["bbox"]) * turn
    return {"text": span["text"], "x0": box.x0, "y0": box.y0, "x1": box.x1, "y1": box.y1, "size": float(span.get("size", 0.0))}


def spans(page: Any) -> list[dict[str, Any]]:
    """Every run of text on the page as it is seen, with its size and its box."""
    return [_placed(span, page.rotation_matrix) for span, _ in _spans(page)]


def _way_of_text(found: list[tuple[dict[str, Any], tuple[int, int]]]) -> tuple[int, int]:
    """The way most of the letters run on the stored page."""
    letters: dict[tuple[int, int], int] = {}
    for span, way in found:
        letters[way] = letters.get(way, 0) + len(span["text"])
    return max(letters, key=lambda w: letters[w]) if letters else (1, 0)


def upright_turn(page: Any) -> int:
    """The turn, in degrees, that a page must be stored with for most of its text to read from left to right."""
    return {(1, 0): 0, (0, -1): 90, (-1, 0): 180, (0, 1): 270}[_way_of_text(list(_spans(page)))]


def upright_spans(page: Any) -> tuple[list[dict[str, Any]], float, float]:
    """``(runs of text, width, height)`` of the page turned so that most of its text reads from left to right, however the
    sheet was stored: a title block is found by where it stands on the sheet a person reads."""
    found = list(_spans(page))
    way = _way_of_text(found)
    size = page.rect * page.derotation_matrix
    w, h = abs(size.width), abs(size.height)
    turn, seen = {(1, 0): (fitz.Matrix(1, 0, 0, 1, 0, 0), (w, h)), (0, -1): (fitz.Matrix(0, 1, -1, 0, h, 0), (h, w)),
                  (0, 1): (fitz.Matrix(0, -1, 1, 0, 0, w), (h, w)), (-1, 0): (fitz.Matrix(-1, 0, 0, -1, w, h), (w, h))}[way]
    return [_placed(span, turn) for span, _ in found], *seen


def is_picture(page: Any) -> bool:
    """The page holds a picture and hardly any text: a scan."""
    return bool(page.get_images()) and len(page.get_text().strip()) < LITTLE_TEXT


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
        self._seen = page.rotation_matrix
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
        seen = fitz.Point(point) * self._seen
        return (seen.x, seen.y)

    def _runs(self, path: dict[str, Any]) -> tuple[list[list[Edge]], list[list[Edge]]]:
        """``(open runs, closed outlines)`` of one path: its pieces joined where one goes on from the last."""
        runs: list[list[Edge]] = []
        rings: list[list[Edge]] = []
        for item in path["items"]:
            if item[0] == "re":
                r = item[1]
                corners = [self._at(p) for p in (r.tl, r.tr, r.br, r.bl)]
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


# A plan writes a room's size under its name: "BEDROOM 1  4.00 X 3.60". Metres are written with two decimals and product
# sizes in whole millimetres (a 600x600 tile), so the decimals tell a room from a tile.
_ROOM = re.compile(r"([A-Za-z][A-Za-z0-9 &/.\-]{1,30}?)[\s(]*(?<![\d.])(\d{1,2}\.\d{2})\s*m?\s*[Xx\u00d7]\s*(\d{1,2}\.\d{2})(?!\d)")
#: Smaller than a cupboard or larger than a hall is a grid mark, a level or a plot.
ROOM_LEAST_M, ROOM_MOST_M = 0.6, 60.0


def rooms(text: str) -> list[dict[str, Any]]:
    """The rooms whose sizes the drawing writes, in metres."""
    out = []
    for m in _ROOM.finditer(" ".join((text or "").split())):
        width, depth = float(m.group(2)), float(m.group(3))
        name = m.group(1).strip(" -.&/")
        if name and all(ROOM_LEAST_M <= v <= ROOM_MOST_M for v in (width, depth)):
            out.append({"name": name, "width_m": width, "depth_m": depth, "area_m2": round(width * depth, 2),
                        "perimeter_m": round(2 * (width + depth), 2)})
    return out


def measure(path: str, *, page: int | None = None, pdf_scale_factor: float | None = None, max_pages: int = MOST_PAGES,
            max_rows: int = MOST_ROWS, max_page_bytes: int = MOST_PAGE_BYTES, ocr: bool = True, ocr_language: str = "eng",
            whole_sheet: bool = False) -> dict[str, Any]:
    """Lengths and areas in page points, and rooms in metres, page by page. ``pdf_scale_factor`` is metres in one point.

    ``whole_sheet``: the caller reads the texts as well, so a page with text and no line is not refused here."""
    pages, lines, shapes, found_rooms, notes = [], [], [], [], []
    text_seen = False
    with opened(path) as doc:
        numbers = [page] if page is not None else range(1, min(doc.page_count, max_pages) + 1)
        for number in numbers:
            sheet = page_of(doc, number)
            drawn = PageShapes(sheet, max_page_bytes)
            text = sheet.get_text()
            text_seen = text_seen or bool(text.strip())
            here, source = rooms(text), "text"
            unread = ""
            if ocr and not here and len(text.strip()) < LITTLE_TEXT and (is_picture(sheet) or drawn.lines or drawn.shapes):
                try:
                    here, source = rooms(scan.text_of(sheet, ocr_language)), "ocr"
                except Refused as exc:
                    unread = str(exc) if is_picture(sheet) else (
                        "This page has hardly any text; letters that are drawn as lines can only be read by the tesseract "
                        "program, which is not installed here." if str(exc) == scan.NO_TESSERACT else str(exc))
            if drawn.too_dense:
                unread = (f"This page's drawing instructions are over {max_page_bytes:,} bytes, so its lines were not measured. "
                          "Give a higher max_page_bytes to measure them.")
            found_rooms += [{**room, "page": number, "source": source} for room in here]
            row = {"page": number, "width_pt": round(sheet.rect.width, 2), "height_pt": round(sheet.rect.height, 2),
                   "lines": len(drawn.lines), "length_pt": round(sum(x["_length"] for x in drawn.lines), 3),
                   "closed_shapes": len(drawn.shapes), "area_pt2": round(sum(s["_area"] for s in drawn.shapes), 3),
                   "rooms": len(here), "rows_cut_short": max(len(drawn.lines), len(drawn.shapes)) > max_rows,
                   "short_lines_not_listed": drawn.short, "shapes_crossing_themselves": drawn.crossed,
                   **({"not_read": unread} if unread else {})}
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
        "net_room_area_m2": round(sum((r["area_m2"] for r in found_rooms), 0.0), 2),
        "room_perimeter_m": round(sum((r["perimeter_m"] for r in found_rooms), 0.0), 2),
        "notes": [("Lengths and areas of a PDF are in page points (72 to an inch of paper). A sheet has its own scale: 'sheet' "
                   "checks the printed one and gives square metres, or give pdf_scale_factor, the metres in one point."),
                  "Total areas add every closed shape, also one drawn inside another. Room sizes are the ones the sheet writes."],
    }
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
