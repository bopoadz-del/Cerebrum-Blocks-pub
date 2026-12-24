"""Neutral document parsing primitives: text, CSV, Markdown, JSON, XLSX, PDF.

``honesty`` is ``parsed`` when everything found in the document is in the text, ``partial`` when something is not (then
``metadata["missing"]`` says what and where), ``no_text`` when no text was found, and ``fallback`` when it was not read at all.
"""

from __future__ import annotations

import csv
import io
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


class ParseError(ValueError):
    """Raised when a document cannot be parsed."""


@dataclass
class Document:
    """Neutral parsed document."""

    text: str
    pages: List[str] = field(default_factory=list)
    metadata: Dict[str, Any] = field(default_factory=dict)
    chunks: List[str] = field(default_factory=list)
    honesty: str = "parsed"


def _chunk_text(text: str, max_chars: int = 512, overlap: int = 50) -> List[str]:
    """Sliding-window chunker."""
    if not text or not text.strip():
        return []
    if max_chars <= overlap:
        raise ValueError("max_chars must exceed overlap")
    text = text.strip()
    if len(text) <= max_chars:
        return [text]
    chunks: List[str] = []
    step = max_chars - overlap
    start = 0
    while start < len(text):
        end = min(start + max_chars, len(text))
        chunks.append(text[start:end].strip())
        if end >= len(text):
            break
        start += step
    return [c for c in chunks if c]


def _decode(content_bytes: bytes, missing: List[str]) -> str:
    """The text of UTF-8 bytes; what is no UTF-8 is counted in ``missing``."""
    try:
        return content_bytes.decode("utf-8-sig")
    except UnicodeDecodeError as exc:
        text = content_bytes.decode("utf-8-sig", errors="replace")
        lost = text.count("\ufffd") - content_bytes.count("\ufffd".encode())
        missing.append(f"{lost} characters are not UTF-8 and could not be read, the first at byte {exc.start}")
        return text


def _document(text: str, pages: List[str], metadata: Dict[str, Any], missing: List[str]) -> Document:
    if missing:
        metadata["missing"] = missing
    return Document(
        text=text,
        pages=pages,
        metadata=metadata,
        chunks=_chunk_text(text),
        honesty="no_text" if not text.strip() else "partial" if missing else "parsed",
    )


def _parse_text(content_bytes: bytes, filename: str) -> Document:
    missing: List[str] = []
    text = _decode(content_bytes, missing)
    return _document(text, [text], {"filename": filename, "type": "text"}, missing)


def _parse_csv(content_bytes: bytes, filename: str) -> Document:
    missing: List[str] = []
    text = _decode(content_bytes, missing)
    rows = list(csv.reader(io.StringIO(text)))
    try:
        list(csv.reader(io.StringIO(text), strict=True))
    except csv.Error as exc:
        missing.append(f"a quoted cell is not closed or not well formed, so rows may be cut or run together: {exc}")
    # A row that is not as wide as the header was cut or damaged; which of its cells is which cannot be known.
    odd = [number for number, row in enumerate(rows[1:], start=2) if row and len(row) != len(rows[0])]
    if odd:
        missing.append(f"{len(odd)} rows do not have the header's {len(rows[0])} cells (row {', '.join(map(str, odd[:20]))}"
                       f"{', ...' if len(odd) > 20 else ''}); the last one of a file that was cut looks like this")
    parsed_text = "\n".join(", ".join(_cell(cell) for cell in row) for row in rows)
    metadata = {
        "filename": filename,
        "type": "csv",
        "row_count": max(0, len(rows) - 1) if rows else 0,
        # False is allowed, and is also all that shows when a file was cut within its last cell.
        "last_line_ended": text.endswith(("\n", "\r")),
    }
    return _document(parsed_text, [parsed_text], metadata, missing)


def _cell(cell: str) -> str:
    """A cell that holds the separator stands in quotes, so that "1,000" stays one figure."""
    return '"' + cell.replace('"', '""') + '"' if "," in cell or "\n" in cell else cell


def _parse_json(content_bytes: bytes, filename: str) -> Document:
    missing: List[str] = []
    data = json.loads(_decode(content_bytes, missing))
    pretty = json.dumps(data, ensure_ascii=False, indent=2)
    return _document(pretty, [pretty], {"filename": filename, "type": "json"}, missing)


def _parse_xlsx(content_bytes: bytes, filename: str) -> Document:
    from openpyxl import load_workbook
    from openpyxl.utils import get_column_letter

    workbook = load_workbook(io.BytesIO(content_bytes), read_only=True, data_only=True)
    written = load_workbook(io.BytesIO(content_bytes), read_only=True)  # the same cells with their formulas
    all_lines: List[str] = []
    missing: List[str] = []
    not_worked_out: List[str] = []
    total_rows = 0
    for sheet, formulas in zip(workbook.worksheets, written.worksheets):
        rows = []
        for number, (row, as_written) in enumerate(zip(sheet.iter_rows(values_only=True), formulas.iter_rows(values_only=True)), start=1):
            rows.append([str(value) if value is not None else "" for value in row])
            for column, (value, formula) in enumerate(zip(row, as_written)):
                if value is None and formula is not None:  # a formula whose result was never saved in the file
                    rows[-1][column] = str(getattr(formula, "text", formula))
                    not_worked_out.append(f"{sheet.title}!{get_column_letter(column + 1)}{number}")
        if not any(any(row) for row in rows):
            continue
        header = rows[0]
        if len(rows) == 1:
            all_lines.append(f"[{sheet.title}] " + ", ".join(header))
        for cells in rows[1:]:
            total_rows += 1
            names = header + [get_column_letter(i + 1) for i in range(len(header), len(cells))]
            if any(cells):
                all_lines.append(f"[{sheet.title}] " + ", ".join(f"{name}={cell}" for name, cell in zip(names, cells)))
    if not_worked_out:
        missing.append(f"{len(not_worked_out)} formulas have no saved result and stand as written: {', '.join(not_worked_out[:20])}"
                       f"{', ...' if len(not_worked_out) > 20 else ''}")
    parsed_text = "\n".join(all_lines)
    return _document(parsed_text, [parsed_text], {"filename": filename, "type": "xlsx", "row_count": total_rows}, missing)


def _parse_pdf(content_bytes: bytes, filename: str) -> Document:
    try:
        from pypdf import PdfReader
    except ImportError:  # pragma: no cover - optional dependency
        raise ParseError("pypdf is not installed")

    reader = PdfReader(io.BytesIO(content_bytes))
    # One entry for each page, empty where it holds no text: pages[1] is the document's second page.
    pages = [(page.extract_text() or "").strip() for page in reader.pages]
    silent = [number for number, page_text in enumerate(pages, start=1) if not page_text]
    with_pictures = [number for number, page in enumerate(reader.pages, start=1) if _shows_pictures(page)]
    missing: List[str] = []
    if silent:
        missing.append(f"{len(silent)} of {len(pages)} pages hold no text that can be read (page {', '.join(map(str, silent))}); "
                       "a scanned page needs a reader of pictures")
    if b"%%EOF" not in content_bytes[-1024:]:
        missing.append("the file does not end as a PDF does, so it may be cut: pages may be missing")
    metadata = {"filename": filename, "type": "pdf", "page_count": len(pages), "pages_without_text": silent, "pages_with_pictures": with_pictures}
    return _document("\n\n".join(page for page in pages if page), pages, metadata, missing)


def _shows_pictures(page: Any) -> bool:
    resources = page.get("/Resources")
    drawn = resources.get_object().get("/XObject") if resources is not None else None
    return drawn is not None and any(part.get_object().get("/Subtype") == "/Image" for part in drawn.get_object().values())


_PARSER_MAP = {
    "text/plain": _parse_text,
    "text/csv": _parse_csv,
    "text/markdown": _parse_text,
    "application/json": _parse_json,
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": _parse_xlsx,
    "application/pdf": _parse_pdf,
}


def parse(
    content_bytes: bytes,
    mime_type: str,
    filename: str,
    extract_raw: bool = False,
) -> Document:
    """Parse content into a neutral Document; fail closed on unsupported types."""
    if content_bytes is None:
        raise ParseError("content_bytes is required")

    parser = _PARSER_MAP.get(mime_type)
    if parser is None:
        if extract_raw:
            return Document(
                text="",
                pages=[],
                metadata={"filename": filename, "type": mime_type, "error": "unsupported mime type"},
                chunks=[],
                honesty="fallback",
            )
        raise ParseError(f"unsupported mime type: {mime_type}")

    try:
        return parser(content_bytes, filename)
    except Exception as exc:
        if extract_raw:
            return Document(
                text="",
                pages=[],
                metadata={"filename": filename, "type": mime_type, "error": str(exc)},
                chunks=[],
                honesty="fallback",
            )
        raise
