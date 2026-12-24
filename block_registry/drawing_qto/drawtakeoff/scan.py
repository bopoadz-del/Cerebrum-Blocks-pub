"""The words of a page that is a picture, each with its place, read by the tesseract program where it is installed.

A large sheet is read in parts, so that its letters are large enough to be read and its picture never fills the memory.
"""

from __future__ import annotations

import logging
import math
import os
import shutil
from typing import Any

import numpy

from .checks import Refused

logger = logging.getLogger(__name__)

NO_TESSERACT = ("This page is a scan: a picture with no text and no lines in it. Reading it needs the tesseract program, which "
                "is not installed here.")
#: A small sheet is read at this many dots per inch, a large one at the second: letters of 2 mm are then 16 dots high.
DPI, LARGE_DPI = 300, 200
#: The picture of one part never holds more dots than this.
MOST_PIXELS = 12_000_000
#: A page of more parts than this is read at fewer dots per inch, but never at fewer than the lowest.
MOST_PARTS = 9
LOWEST_DPI = 100
#: Parts overlap by this many points, so that a word at an edge is whole in one of them.
OVERLAP = 60.0
#: Tesseract gives each word how sure it is, 0 to 100. Below the first a mark without a letter or a figure is a stroke of the
#: drawing; below the second a word is a doubt, and is given as one.
NOTHING, UNSURE = 20.0, 55.0
#: Signs that stand between words; any other mark without a letter or a figure is a stroke.
_SIGNS = frozenset({"&", "-", "\u2013", "+", "/", "=", "%", ":", "@", "\u00b1", "\u00d8"})


def _pixels(width_pt: float, height_pt: float, dpi: float) -> float:
    return max(width_pt, 1.0) * max(height_pt, 1.0) * (dpi / 72.0) ** 2


def dpi_for(width_pt: float, height_pt: float) -> int:
    """The dots per inch a page is read at. Refused when a page is so large that its letters could not be read."""
    if _pixels(width_pt, height_pt, DPI) <= MOST_PIXELS:
        return DPI
    dpi = min(LARGE_DPI, int(LARGE_DPI * (MOST_PIXELS * MOST_PARTS * 0.8 / _pixels(width_pt, height_pt, LARGE_DPI)) ** 0.5))
    if dpi < LOWEST_DPI:
        raise Refused(f"The page is too large to read as a picture ({width_pt / 72:.0f} by {height_pt / 72:.0f} inches).")
    return dpi


def parts_of(width_pt: float, height_pt: float, dpi: int) -> list[tuple[float, float, float, float]]:
    """The page in parts that hold no more than the most dots each, without the overlap."""
    across = down = 1
    while _pixels(width_pt / across + 2 * OVERLAP * (across > 1), height_pt / down + 2 * OVERLAP * (down > 1), dpi) > MOST_PIXELS:
        if width_pt / across >= height_pt / down:
            across += 1
        else:
            down += 1
    w, h = width_pt / across, height_pt / down
    return [(i * w, j * h, (i + 1) * w, (j + 1) * h) for j in range(down) for i in range(across)]


def _program() -> Any:
    """pytesseract, told where the program is; Windows installs it outside the search path."""
    import pytesseract

    if shutil.which(pytesseract.pytesseract.tesseract_cmd) is None:
        for root in (os.environ.get("ProgramFiles"), os.environ.get("LOCALAPPDATA")):
            for place in (("Tesseract-OCR",), ("Programs", "Tesseract-OCR")):
                found = os.path.join(root, *place, "tesseract.exe") if root else ""
                if found and os.path.isfile(found):
                    pytesseract.pytesseract.tesseract_cmd = found
                    return pytesseract
    return pytesseract


def available() -> bool:
    try:
        _program().get_tesseract_version()
    except Exception as exc:  # the package or the program is missing, or the program does not start
        logger.info("a scan cannot be read here: %s", exc)
        return False
    return True


def _word(text: str) -> str:
    """The word without the ruled line beside it, which is read as a bar or as half a bracket."""
    text = text.strip().strip("|")
    for a, b in ("[]", "{}"):
        if text.count(a) != text.count(b):
            text = text.strip(a + b)
    return text.strip("|")


def ruled(picture: Any, least: int, thick: int) -> list[tuple[tuple[int, int], tuple[int, int]]]:
    """The level and upright dark lines of a grey picture that are ``least`` dots long or longer, by their ends. A dark patch
    thicker than ``thick`` is no line."""
    dark = numpy.asarray(picture) < 176  # a thin line is drawn grey
    out: list[tuple[tuple[int, int], tuple[int, int]]] = []
    for level, field in ((True, dark), (False, dark.T)):
        edge = numpy.diff(numpy.pad(field, ((0, 0), (1, 1))).astype(numpy.int8), axis=1)
        rows, starts = numpy.nonzero(edge == 1)
        ends = numpy.nonzero(edge == -1)[1]
        long = ends - starts >= least
        open_lines: list[list[int]] = []  # row it began on, last row, start, end
        for row, start, end in zip(rows[long].tolist(), starts[long].tolist(), ends[long].tolist()):
            for held in open_lines:
                if row - held[1] <= 2 and start < held[3] and end > held[2]:  # the next row of the same line
                    held[1], held[2], held[3] = row, min(start, held[2]), max(end, held[3])
                    break
            else:
                open_lines = [h for h in open_lines if row - h[1] <= 2 or not _keep(out, h, thick, level)]
                open_lines.append([row, row, start, end])
        for held in open_lines:
            _keep(out, held, thick, level)
    return out


def _keep(out: list[Any], held: list[int], thick: int, level: bool) -> bool:
    if held[1] - held[0] < thick:
        middle = (held[0] + held[1]) // 2
        out.append(((held[2], middle), (held[3], middle)) if level else ((middle, held[2]), (middle, held[3])))
    return True


def _words(page: Any, language: str, turn: int, lines: list[Any] | None = None) -> list[dict[str, Any]]:
    """What tesseract reads on the page as it is seen, or turned by some quarter turns. Boxes are on the page as seen. The
    ruled lines of the picture are put in ``lines``."""
    import pymupdf as fitz
    from PIL import Image

    tesseract = _program()
    width, height = page.rect.width, page.rect.height
    dpi = dpi_for(width, height)
    out: list[dict[str, Any]] = []
    for x0, y0, x1, y1 in parts_of(width, height, dpi):
        clip = fitz.Rect(x0 - OVERLAP, y0 - OVERLAP, x1 + OVERLAP, y1 + OVERLAP) & page.rect
        picture = page.get_pixmap(dpi=dpi, clip=clip, colorspace=fitz.csGRAY, alpha=False)
        image = Image.frombytes("L", (picture.width, picture.height), picture.samples)
        k = 72.0 / dpi
        if lines is not None:
            lines += [tuple((clip.x0 + x * k, clip.y0 + y * k) for x, y in ends) for ends in ruled(image, int(24 / k), int(4 / k))]
        if turn:
            image = image.rotate(90 * turn, expand=True)  # counter-clockwise
        try:
            # 11: words wherever they stand, as on a drawing, and not columns of a book
            read = tesseract.image_to_data(image, lang=language, config=f"--psm 11 --dpi {dpi}", output_type=tesseract.Output.DICT)
        except tesseract.TesseractError as exc:
            raise Refused(f"tesseract could not read the page: {exc}") from exc
        rows: dict[tuple[int, int, int], tuple[float, float]] = {}
        for i, text in enumerate(read["text"]):
            if text.strip() and float(read["conf"][i]) >= 0:
                key = (read["block_num"][i], read["par_num"][i], read["line_num"][i])
                top, low = float(read["top"][i]), float(read["top"][i] + read["height"][i])
                rows[key] = (min(top, rows[key][0]), max(low, rows[key][1])) if key in rows else (top, low)
        for i, text in enumerate(read["text"]):
            sure = float(read["conf"][i])
            text = _word(text)
            if not text or sure < 0 or (sure < NOTHING and not any(c.isalnum() for c in text)):
                continue
            if not any(c.isalnum() for c in text) and text not in _SIGNS:
                sure = min(sure, UNSURE - 1)  # a stroke of the drawing
            left, right = float(read["left"][i]), float(read["left"][i] + read["width"][i])
            top, low = rows[read["block_num"][i], read["par_num"][i], read["line_num"][i]]  # letters of one line stand on one line
            corners = [_back(x, y, image.width, image.height, turn) for x, y in ((left, top), (right, low))]
            xs, ys = [clip.x0 + c[0] * k for c in corners], [clip.y0 + c[1] * k for c in corners]
            box = (min(xs), min(ys), max(xs), max(ys))
            # each part answers for the words whose middle is in it
            if x0 <= (box[0] + box[2]) / 2 < x1 and y0 <= (box[1] + box[3]) / 2 < y1:
                out.append({"text": text, "box": box, "size": 0.75 * (low - top) * k, "sure": sure})
    return out


def _back(x: float, y: float, width: float, height: float, turn: int) -> tuple[float, float]:
    """A dot of the turned picture on the picture before it was turned; ``width`` and ``height`` are the turned one's."""
    return {0: (x, y), 1: (height - y, x), 2: (width - x, height - y), 3: (y, width - x)}[turn]


def _good(words: list[dict[str, Any]]) -> int:
    return sum(1 for w in words if w["sure"] >= 70 and sum(c.isalpha() for c in w["text"]) >= 3)


def words_of(page: Any, language: str = "eng") -> tuple[list[dict[str, Any]], int, list[Any]]:
    """``(words, quarter turns, ruled lines)``: each word with its text, box, size and how sure it is; how the picture had to
    be turned to be read; and the lines its cells are ruled with. Refused, with the reason, when it cannot be read."""
    if not available():
        raise Refused(NO_TESSERACT)
    lines: list[Any] = []
    best, turned = _words(page, language, 0, lines), 0
    if _good(best) < 5:  # hardly a word: a sheet that was scanned on its side
        for turn in (3, 1, 2):
            other = _words(page, language, turn)
            if _good(other) > max(2 * _good(best), 2):
                best, turned = other, turn
            if _good(best) >= 5:
                break
    return best, turned, lines


def quarter(turn: int) -> tuple[float, float]:
    """The way the letters run on the page as it is seen, when its picture had to be turned so far counter-clockwise."""
    angle = math.radians(90 * turn)
    return round(math.cos(angle)), round(math.sin(angle))
