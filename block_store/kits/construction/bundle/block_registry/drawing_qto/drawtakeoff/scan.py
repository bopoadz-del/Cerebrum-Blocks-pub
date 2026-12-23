"""Text of a page that is a picture, read by the tesseract program where it is installed."""

from __future__ import annotations

import logging
from typing import Any

from .checks import Refused

logger = logging.getLogger(__name__)

NO_TESSERACT = ("This page is a scan: a picture with no text and no lines in it. Reading it needs the tesseract program, which "
                "is not installed here.")
DPI = 150
#: A page is drawn at fewer dots per inch when it would hold more dots than this: a full A1 sheet at 150 is 17 million.
MOST_PIXELS = 6_000_000
LOWEST_DPI = 50


def dpi_for(width_pt: float, height_pt: float, dpi: int = DPI, most_pixels: int = MOST_PIXELS) -> int:
    """The dots per inch to draw a page at, so that its picture never holds more than ``most_pixels``."""
    pixels = max(width_pt, 1.0) / 72.0 * dpi * max(height_pt, 1.0) / 72.0 * dpi
    if pixels <= most_pixels:
        return dpi
    lower = int(dpi * (most_pixels / pixels) ** 0.5)
    if lower < LOWEST_DPI:
        raise Refused(f"The page is too large to read as a picture ({width_pt / 72:.0f} by {height_pt / 72:.0f} inches).")
    return lower


def available() -> bool:
    try:
        import pytesseract

        pytesseract.get_tesseract_version()
    except Exception as exc:  # the package or the program is missing, or the program does not start
        logger.info("a scan cannot be read here: %s", exc)
        return False
    return True


def text_of(page: Any, language: str = "eng") -> str:
    """What tesseract reads on the page. Refused, with the reason, when it cannot read."""
    if not available():
        raise Refused(NO_TESSERACT)
    import pytesseract
    from PIL import Image

    sheet = page.get_pixmap(dpi=dpi_for(page.rect.width, page.rect.height), alpha=False)
    picture = Image.frombytes("RGB" if sheet.n == 3 else "L", (sheet.width, sheet.height), sheet.samples)
    try:
        return pytesseract.image_to_string(picture, lang=language)
    except pytesseract.TesseractError as exc:
        raise Refused(f"tesseract could not read the page: {exc}") from exc
