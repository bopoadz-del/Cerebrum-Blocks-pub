"""PDF Block - Extract text from PDF files with Typed Schema

The whole text is answered, or the answer says what is missing: a cut file is refused, a page without text is named, a text
shortened to the ``max_chars`` the call asks for says how long it was. A file is opened where the product names it, or in the
product's folder when only the request names it.
"""

import logging
import os
import re
import tempfile
from decimal import Decimal
from typing import Any, Dict, Optional
from app.core.one_call import NotOneCall
from app.core.product_says import NotOpened, in_folder, product_source
from app.core.typed_block import TypedBlock, Schema, ContentType

logger = logging.getLogger(__name__)


def _try_marker(pdf_path: str) -> Optional[Dict[str, Any]]:
    """Extract the PDF text layer with the ``marker`` block's engines.

    Returns ``{"text", "pages", "engine", ...}`` on success, or ``None`` when
    the marker block is not present or cannot read the file, so the PDF
    block falls through to its own parsers. Opted into via
    ``params={"use_marker": true}``. The marker block no longer imports
    marker-pdf (which pins pillow<11); see app/blocks/marker.py.
    """
    try:
        from app.blocks.marker import _try_marker as extract_text_layer
    except ImportError as e:
        logger.info("marker block not present: %s", e)
        return None
    return extract_text_layer(pdf_path)


def _try_ocr_fallback(
    pdf_path: str,
    original_text: str,
    max_pages: int = 30,
    dpi: int = 200,
    time_budget_s: float = 60.0,
) -> Optional[str]:
    """Rasterise a scanned PDF and OCR each page until we beat the original
    text-extraction result, hit ``max_pages``, or burn ``time_budget_s``.

    Returns the OCR'd text only if it has more non-whitespace content than
    ``original_text``; otherwise ``None`` (signalling to the caller to keep
    the original result). Returns ``None`` on any import/runtime failure —
    OCR is best-effort, never required.
    """
    try:
        import io
        import time

        import fitz  # PyMuPDF
        import pytesseract
        from PIL import Image
    except ImportError as e:  # pragma: no cover - exercised via monkeypatch
        logger.warning("OCR fallback skipped: %s", e)
        return None

    started = time.perf_counter()
    try:
        # Decrypt-to-temp when the stored file is encrypted at rest;
        # open_plaintext is a no-op for plaintext / legacy files.
        from app.core.file_crypto import open_plaintext
        with open_plaintext(pdf_path) as plain_path:
            doc = fitz.open(plain_path)
    except Exception as e:
        logger.warning("OCR fallback could not open %s: %s", pdf_path, e)
        return None

    try:
        ocr_pages = []
        for i, page in enumerate(doc):
            if i >= max_pages:
                break
            if time.perf_counter() - started > time_budget_s:
                logger.warning("OCR fallback hit time budget at page %d", i)
                break
            try:
                pix = page.get_pixmap(dpi=dpi)
                img = Image.open(io.BytesIO(pix.tobytes("png")))
                page_text = pytesseract.image_to_string(img, timeout=10) or ""
            except Exception as e:
                logger.warning("OCR failed on page %d: %s", i, e)
                continue
            if page_text.strip():
                ocr_pages.append(f"\n--- page {i + 1} ---\n{page_text}")
        out = "".join(ocr_pages)
        if len(out.strip()) > len(original_text.strip()):
            return out
        return None
    finally:
        doc.close()


_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
_ZIP_MAGIC = b"PK\x03\x04"


def _sniff_document(path: str):
    """Decide what a file is from its bytes, never from its name.

    Returns ``(kind, None)`` with kind one of ``pdf`` / ``docx`` / ``xlsx``,
    or ``(None, problem)``. PDF: ``%PDF-`` within the first 1024 bytes (the
    ISO 32000 tolerance for leading junk). DOCX/XLSX: a zip carrying the
    part that makes it one. Anything else is refused by name instead of
    being handed to parsers that may "succeed" on arbitrary text.
    """
    import zipfile

    from app.core.file_crypto import open_plaintext

    try:
        with open_plaintext(path) as plain_path:
            with open(plain_path, "rb") as fh:
                head = fh.read(1024)
            if not head:
                return None, "File is empty"
            if b"%PDF-" in head:
                return "pdf", None
            if head.startswith(_ZIP_MAGIC):
                try:
                    with zipfile.ZipFile(plain_path) as zf:
                        names = set(zf.namelist())
                except zipfile.BadZipFile:
                    return None, "Not a PDF: corrupt zip archive"
                if "word/document.xml" in names:
                    return "docx", None
                if "xl/workbook.xml" in names:
                    return "xlsx", None
                return None, "Not a PDF: a zip archive that is not a .docx or .xlsx document"
            if head.startswith(_OLE2_MAGIC):
                return None, (
                    "Legacy binary Office files (.doc/.xls) are not supported; "
                    "save as .docx/.xlsx or PDF"
                )
    except OSError as e:
        return None, f"Cannot read file: {e}"
    return None, "Not a PDF: content does not start with %PDF-"


def _is_cut(path: str) -> bool:
    """A whole PDF ends with its end-of-file mark (ISO 32000 7.5.5); a little may follow it."""
    from app.core.file_crypto import open_plaintext

    with open_plaintext(path) as plain_path:
        with open(plain_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - 4096))
            return b"%%EOF" not in fh.read()


_FORMAT_MARK = re.compile(r'\[\$([^\]\-]*)(?:-[^\]]*)?\]|"([^"]*)"|([$€£¥])')


def _as_shown(cell: Any) -> str:
    """A cell with what its format says of the number: 100 in the format "AED" #,##0 is AED 100, and 0.155 as 0.0% is 15.5%."""
    value = cell.value
    if value is None:
        return ""
    shown = getattr(cell, "number_format", None)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not isinstance(shown, str):
        return str(value)
    shown = shown.split(";")[0]
    if "%" in _FORMAT_MARK.sub("", shown):
        return f"{(Decimal(str(value)) * 100).normalize():f}%"
    digits = re.search(r"[0#?]", _FORMAT_MARK.sub(lambda m: " " * len(m.group(0)), shown))
    before = after = ""
    for mark in _FORMAT_MARK.finditer(shown):
        said = next((g for g in mark.groups() if g and g.strip(" -()")), "").strip()
        if said and digits and mark.start() > digits.start():
            after += f" {said}"
        elif said:
            before += f"{said} "
    return f"{before}{value}{after}"


_WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
_WORD_MARKS = {_WORD + "tab": "\t", _WORD + "br": "\n", _WORD + "cr": "\n", _WORD + "noBreakHyphen": "-"}
#: Not text of the page: settings, what was moved away, and the second copy of a text box that Word keeps for old programs.
_WORD_NOT_TEXT = (_WORD + "pPr", _WORD + "rPr", _WORD + "moveFrom", "{http://schemas.openxmlformats.org/markup-compatibility/2006}Fallback")
#: What a Word file holds beside its body: a part's name, and how it is headed in the text.
_WORD_PARTS = (("header", "Page header"), ("footer", "Page footer"), ("footnotes", "Footnotes"), ("endnotes", "Endnotes"), ("comments", "Comments"))


def _word_lines(element: Any, doc: Any) -> list:
    """The lines of a Word element in their order: paragraphs, table rows (cells with tabs between), text boxes and content controls."""
    from docx.table import Table

    lines: list = []
    for child in element.iterchildren():
        if child.tag in _WORD_NOT_TEXT or not isinstance(child.tag, str):
            continue
        if child.tag == _WORD + "p":
            words, boxes, todo = [], [], [child]
            while todo:
                inner = todo.pop()
                if inner.tag == _WORD + "t":
                    words.append(inner.text or "")
                elif inner.tag in _WORD_MARKS:
                    words.append(_WORD_MARKS[inner.tag])
                elif inner.tag == _WORD + "txbxContent":
                    boxes.append(inner)
                elif inner.tag not in _WORD_NOT_TEXT:
                    todo.extend(reversed(inner))
            lines.append("".join(words))
            for box in boxes:
                lines.extend(_word_lines(box, doc))
        elif child.tag == _WORD + "tbl":
            for row in Table(child, doc).rows:
                cells: list = []
                for cell in row.cells:
                    if not cells or cell._tc is not cells[-1]._tc:  # a merged cell is one
                        cells.append(cell)
                lines.append("\t".join(" ".join(" ".join(_word_lines(cell._tc, doc)).split()) for cell in cells))
        else:
            lines.extend(_word_lines(child, doc))
    return lines


def _word_text(doc: Any) -> str:
    """The body, and what stands beside it: page headers, footers, notes and comments, each under its name."""
    from docx.oxml import parse_xml  # its own parser: a table is read by python-docx, which knows no other element

    beside: Dict[str, list] = {}
    for part in doc.part.package.iter_parts():
        name = os.path.basename(str(part.partname)).split(".")[0].rstrip("0123456789")
        if str(part.partname).startswith("/word/") and str(part.partname).endswith(".xml") and name in dict(_WORD_PARTS):
            text = "\n".join(line for line in _word_lines(parse_xml(part.blob), doc) if line.strip())
            if text and text not in beside.setdefault(name, []):  # each section may repeat the same header
                beside[name].append(text)
    parts = [line for line in _word_lines(doc.element.body, doc) if line.strip()]
    for name, heading in _WORD_PARTS:
        if beside.get(name):
            parts += [f"=== {heading} ===", *beside[name]]
    return "\n".join(parts)


def _without_result(path: str, sheets: list) -> str:
    """The cells that hold a formula and no stored result: a program wrote the file and nothing has calculated it yet."""
    import zipfile
    from xml.etree.ElementTree import iterparse

    found = []
    with zipfile.ZipFile(path) as book:
        for name, inside in sheets:
            with book.open(inside) as source:
                for _, element in iterparse(source):
                    tag = element.tag.rsplit("}", 1)[-1]
                    if tag == "c":
                        held = {child.tag.rsplit("}", 1)[-1]: child.text for child in element}
                        if "f" in held and not held.get("v") and not (element.get("t") == "str" and "v" in held):  # an empty text is a result
                            found.append(f"{name}!{element.get('r')}" + (f" (={held['f'][:40]})" if held["f"] else ""))
                    if tag == "row":
                        element.clear()
    if not found:
        return ""
    return (f"{len(found)} cell(s) hold a formula and no stored result, so they are empty in the text: "
            + ", ".join(found[:20]) + (f" and {len(found) - 20} more" if len(found) > 20 else ""))


class PDFBlock(TypedBlock):
    """Extract text from PDF files with typed output"""
    
    name = "pdf"
    version = "2.0.0"
    description = (
        "Extract the whole text of a PDF, Word or Excel file, tables included; a cut file is refused, and pages without "
        "text are named"
    )
    layer = 3
    tags = ["domain", "documents", "pdf", "typed"]
    requires = []
    
    MAX_DOWNLOAD_BYTES = 50 * 1024 * 1024
    
    # Type schemas for chain validation
    input_schema = Schema(
        content_type=ContentType.FILE,
        required_fields=["file_path"],
        optional_fields=["path", "url"],
        format_hints={"accept": [".pdf"]}
    )
    
    output_schema = Schema(
        content_type=ContentType.PDF,
        required_fields=["text"],
        optional_fields=["pages", "filename", "status", "total_chars", "incomplete", "pages_without_text"],
        format_hints={}
    )
    
    ui_schema = {
        "input": {
            "type": "file",
            "accept": [".pdf"],
            "placeholder": "Upload PDF...",
            "multiline": False
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "text", "type": "text", "label": "Text"},
                {"name": "pages", "type": "number", "label": "Pages"}
            ]
        },
        "quick_actions": [
            {"icon": "📄", "label": "Extract Text", "prompt": "Extract all text from this PDF"},
            {"icon": "📊", "label": "Extract Tables", "prompt": "Extract all tables from this PDF as structured data"},
            {"icon": "📝", "label": "Summarize", "prompt": "Summarize the key points of this document"}
        ]
    }
    
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Extract text from PDF"""
        params = params or {}
        try:
            mine = product_source(input_data, params, ("url", "file_path", "path", "content", "file", "pdf_bytes", "bytes", "text", "input"))
        except NotOneCall as exc:
            return {"status": "error", "text": "", "pages": 0, "error": str(exc)}
        if mine:
            input_data = {**(input_data if isinstance(input_data, dict) else {}), **{k: v for k, v in params.items() if k == "filename"}, **mine}
        max_chars = params.get("max_chars")
        if max_chars is None and isinstance(input_data, dict):
            max_chars = input_data.get("max_chars")
        if max_chars is not None and (isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1):
            return {"status": "error", "text": "", "pages": 0, "error": "max_chars must be a positive whole number"}

        def whole(answer: Dict, *missing: str) -> Dict:
            """The answer, with what it leaves out told in it."""
            missing = [m for m in missing if m]
            total = len(answer["text"])
            if max_chars is not None and total > max_chars:
                answer["text"] = answer["text"][:max_chars]
                missing.append(f"the first {max_chars} of {total} characters (max_chars)")
            return {**answer, "total_chars": total, **({"incomplete": "; ".join(missing)} if missing else {})}

        # If input is a URL, download it first
        url = None
        if isinstance(input_data, dict):
            url = input_data.get("url")
            # InputAdapter wraps bare strings as {"text": "..."} — check for URL there
            if not url:
                raw = input_data.get("text") or input_data.get("input") or ""
                if isinstance(raw, str) and raw.startswith(("http://", "https://")):
                    url = raw
        elif isinstance(input_data, str) and input_data.startswith(("http://", "https://")):
            url = input_data
        if url is not None and not isinstance(url, str):
            return {"status": "error", "text": "", "pages": 0, "error": "url must be a string"}
        
        if url:
            import httpx
            try:
                from app.core.url_guard import validate_public_url
                url = validate_public_url(url)  # SSRF guard
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    response = await client.get(url, timeout=30)
                    response.raise_for_status()
                    if len(response.content) > self.MAX_DOWNLOAD_BYTES:
                        raise ValueError(
                            f"document larger than {self.MAX_DOWNLOAD_BYTES // (1024 * 1024)} MB"
                        )
                    suffix = ".pdf" if ".pdf" in url.lower() else ".tmp"
                    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
                        f.write(response.content)
                        input_data = f.name
            except Exception as e:
                return {"status": "error", "text": "", "pages": 0, "error": f"Download failed: {str(e)}"}
        
        # Get PDF path (handles bytes, strings, dicts)
        pdf_path = self._get_pdf_path(input_data)
        named = input_data if isinstance(input_data, str) else (input_data.get("file_path") or input_data.get("path")) if isinstance(input_data, dict) else None
        if isinstance(pdf_path, str) and pdf_path == named and not mine and not url:
            try:
                pdf_path = in_folder(pdf_path, params, self.config)
            except NotOpened as exc:
                return {"status": "error", "text": "", "pages": 0, "error": str(exc)}
        if not pdf_path:
            return {"status": "error", "text": "", "pages": 0, "error": "No PDF provided"}
        if not isinstance(pdf_path, str):
            return {"status": "error", "text": "", "pages": 0,
                    "error": f"file_path must be a string (got {type(pdf_path).__name__})"}

        if not os.path.exists(pdf_path):
            return {"status": "error", "text": "", "pages": 0, "error": f"File not found: {pdf_path}"}
        if not os.path.isfile(pdf_path):
            return {"status": "error", "text": "", "pages": 0, "error": f"Not a file: {pdf_path}"}

        # What the file IS comes from its content; the extension is a name.
        kind, problem = _sniff_document(pdf_path)
        if problem:
            return {"status": "error", "text": "", "pages": 0, "error": problem,
                    "filename": os.path.basename(pdf_path)}

        cut = ""
        if kind == "pdf" and _is_cut(pdf_path):
            cut = "the file is cut: it has no end-of-file mark, and what is missing, or how many pages, cannot be told"
            if params.get("allow_partial") is not True:
                return {"status": "error", "text": "", "pages": 0, "filename": os.path.basename(pdf_path),
                        "error": f"{cut}. To read what is there, say allow_partial: true beside the input"}

        # Optional Marker pass: the PDF text layer. A page without one
        # (scanned) falls through to this block's own chain, which OCRs.
        if params.get("use_marker") and kind == "pdf":
            marker_result = _try_marker(pdf_path)
            if marker_result is not None and not marker_result.get("pages_without_text"):
                return whole({
                    "status": "success",
                    "text": marker_result["text"],
                    "pages": marker_result["pages"],
                    "filename": os.path.basename(pdf_path),
                    "file_path": pdf_path,
                    "engine": marker_result.get("engine", "marker"),
                }, cut)

        # Excel workbooks (XLSX)
        if kind == "xlsx":
            try:
                import openpyxl
                from app.core.file_crypto import open_plaintext
                with open_plaintext(pdf_path) as plain_path:
                    wb = openpyxl.load_workbook(plain_path, read_only=True, data_only=True)
                    not_calculated = _without_result(plain_path, [(ws.title, ws._worksheet_path) for ws in wb.worksheets])
                parts = []
                for sheet_name in wb.sheetnames:
                    ws = wb[sheet_name]
                    parts.append(f"=== Sheet: {sheet_name} ===")
                    for row in ws.iter_rows():
                        row_text = '\t'.join(_as_shown(c) for c in row)
                        if row_text.strip():
                            parts.append(row_text)
                wb.close()
                text = '\n'.join(parts)
                return whole({
                    "status": "success",
                    "text": text,
                    "pages": len(wb.sheetnames) if hasattr(wb, 'sheetnames') else 1,
                    "filename": os.path.basename(pdf_path),
                    "file_path": pdf_path,
                    "engine": "openpyxl",
                }, not_calculated)
            except Exception as e:
                return {"status": "error", "text": "", "pages": 0, "error": f"Excel read failed: {str(e)}"}

        # Word documents (DOCX)
        if kind == "docx":
            try:
                import docx as python_docx
                from app.core.file_crypto import open_plaintext
                with open_plaintext(pdf_path) as plain_path:
                    doc = python_docx.Document(plain_path)
                return whole({
                    "status": "success",
                    "text": _word_text(doc),
                    "pages": 1,
                    "filename": os.path.basename(pdf_path),
                    "file_path": pdf_path,
                    "engine": "python-docx",
                })
            except ImportError:
                return {"status": "error", "text": "", "pages": 0,
                        "error": "python-docx is not installed; cannot read .docx"}
            except Exception as e:
                return {"status": "error", "text": "", "pages": 0, "error": f"Word read failed: {str(e)}"}

        # Try real PDF libraries in order: pdfplumber, pypdf, PyMuPDF.
        # On success, fall through to the OCR-fallback gate below instead
        # of returning early — a vector/scanned PDF will extract cleanly
        # but produce almost no characters per page, and we want to retry
        # with tesseract before we hand the user a near-empty result.
        last_error = None
        text = None
        pages = 0
        engine = None
        empty = []  # the pages, counted from 1, that gave no text

        # 1. Try pdfplumber
        try:
            import pdfplumber
            from app.core.file_crypto import open_plaintext
            with open_plaintext(pdf_path) as plain_path:
                with pdfplumber.open(plain_path) as pdf:
                    buf = ""
                    for number, page in enumerate(pdf.pages, start=1):
                        page_text = page.extract_text() or ""
                        if not page_text.strip():
                            empty.append(number)
                        buf += page_text + "\n"
                    text = buf
                    pages = len(pdf.pages)
                    engine = "pdfplumber"
        except ImportError:
            last_error = "pdfplumber not installed"
        except Exception as e:
            last_error = f"pdfplumber failed: {str(e)}"

        # 2. Try pypdf
        if text is None:
            try:
                from pypdf import PdfReader
                from app.core.file_crypto import open_plaintext
                with open_plaintext(pdf_path) as plain_path:
                    reader = PdfReader(plain_path)
                    buf, empty = "", []
                    for number, page in enumerate(reader.pages, start=1):
                        page_text = page.extract_text() or ""
                        if not page_text.strip():
                            empty.append(number)
                        buf += page_text + "\n"
                    text = buf
                    pages = len(reader.pages)
                    engine = "pypdf"
            except ImportError:
                last_error = "pypdf not installed"
            except Exception as e:
                last_error = f"pypdf failed: {str(e)}"

        # 3. Try PyMuPDF fallback
        if text is None:
            try:
                import fitz  # PyMuPDF
                from app.core.file_crypto import open_plaintext
                with open_plaintext(pdf_path) as plain_path:
                    doc = fitz.open(plain_path)
                    buf, empty = "", []
                    for number, page in enumerate(doc, start=1):
                        page_text = page.get_text()
                        if not page_text.strip():
                            empty.append(number)
                        buf += page_text
                    text = buf
                    pages = len(doc)
                    doc.close()
                    engine = "PyMuPDF"
            except ImportError:
                last_error = "PyMuPDF not installed"
            except Exception as e:
                last_error = f"PyMuPDF failed: {str(e)}"

        if text is None:
            return {
                "status": "error",
                "text": "",
                "pages": 0,
                "error": f"No PDF parser could read the file: {last_error}",
            }

        # OCR fallback gate: only fires for actual .pdf files when the
        # text-density-per-page is suspiciously low. The 100-char/page
        # threshold is the minimum where a real document stops looking
        # like a scan or a vector-only drawing.
        if kind == "pdf":
            text_density = len(text.strip()) / max(pages, 1)
            if text_density < 100:
                ocr_text = _try_ocr_fallback(pdf_path, text)
                if ocr_text is not None:
                    if len(text.strip()) == 0:
                        engine = "OCR-only"
                    else:
                        engine = f"{engine} + OCR"
                    text = ocr_text
                    read = {int(n) for n in re.findall(r"^--- page (\d+) ---$", ocr_text, re.MULTILINE)}
                    if read:
                        empty = [n for n in range(1, pages + 1) if n not in read]

        return whole({
            "status": "success",
            "text": text,
            "pages": pages,
            "filename": os.path.basename(pdf_path),
            "file_path": pdf_path,
            "engine": engine,
            **({"pages_without_text": empty} if empty else {}),
        }, cut, f"{len(empty)} of {pages} pages gave no text (see pages_without_text)" if empty else "")
    
    def _get_pdf_path(self, input_data: Any) -> str:
        """Extract PDF path from input, writing bytes to a temp file if needed."""
        if isinstance(input_data, bytes):
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                f.write(input_data)
                return f.name
        if isinstance(input_data, str):
            return input_data
        if isinstance(input_data, dict):
            # Contract (F-10c-a / F4): the Factory sends content (base64) +
            # filename, never an EFS path the Store task cannot mount.
            content = input_data.get("content")
            if isinstance(content, str) and content:
                import base64

                try:
                    raw = base64.b64decode(content)
                except Exception:  # noqa: BLE001 -- not base64, fall through
                    raw = None
                if raw:
                    filename = str(input_data.get("filename") or "")
                    suffix = os.path.splitext(filename)[1] or ".pdf"
                    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
                        f.write(raw)
                        return f.name
            # Check for explicit file bytes inside dict
            file_bytes = input_data.get("file") or input_data.get("pdf_bytes") or input_data.get("bytes")
            if isinstance(file_bytes, bytes):
                with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                    f.write(file_bytes)
                    return f.name
            return input_data.get("file_path") or input_data.get("path") or input_data.get("url")
        return None
