"""PDF Block - Extract text from PDF files with Typed Schema"""

import logging
import os
import tempfile
from typing import Any, Dict, Optional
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


class PDFBlock(TypedBlock):
    """Extract text from PDF files with typed output"""
    
    name = "pdf"
    version = "2.0.0"
    description = "Extract text from PDF files"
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
        optional_fields=["pages", "filename", "status"],
        format_hints={"max_chars": 20000}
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

        # Optional Marker pass: the PDF text layer. A page without one
        # (scanned) falls through to this block's own chain, which OCRs.
        if params.get("use_marker") and kind == "pdf":
            marker_result = _try_marker(pdf_path)
            if marker_result is not None and not marker_result.get("pages_without_text"):
                return {
                    "status": "success",
                    "text": marker_result["text"][:200000],
                    "pages": marker_result["pages"],
                    "filename": os.path.basename(pdf_path),
                    "file_path": pdf_path,
                    "engine": marker_result.get("engine", "marker"),
                }

        # Excel workbooks (XLSX)
        if kind == "xlsx":
            try:
                import openpyxl
                from app.core.file_crypto import open_plaintext
                with open_plaintext(pdf_path) as plain_path:
                    wb = openpyxl.load_workbook(plain_path, read_only=True, data_only=True)
                parts = []
                for sheet_name in wb.sheetnames:
                    ws = wb[sheet_name]
                    parts.append(f"=== Sheet: {sheet_name} ===")
                    for row in ws.iter_rows(values_only=True):
                        row_text = '\t'.join(str(c) if c is not None else '' for c in row)
                        if row_text.strip():
                            parts.append(row_text)
                wb.close()
                text = '\n'.join(parts)
                return {
                    "status": "success",
                    "text": text[:200000],
                    "pages": len(wb.sheetnames) if hasattr(wb, 'sheetnames') else 1,
                    "filename": os.path.basename(pdf_path),
                    "file_path": pdf_path,
                    "engine": "openpyxl",
                }
            except Exception as e:
                return {"status": "error", "text": "", "pages": 0, "error": f"Excel read failed: {str(e)}"}

        # Word documents (DOCX)
        if kind == "docx":
            try:
                import docx as python_docx
                from app.core.file_crypto import open_plaintext
                with open_plaintext(pdf_path) as plain_path:
                    doc = python_docx.Document(plain_path)
                text = '\n'.join(p.text for p in doc.paragraphs if p.text.strip())
                return {
                    "status": "success",
                    "text": text[:200000],
                    "pages": 1,
                    "filename": os.path.basename(pdf_path),
                    "file_path": pdf_path,
                    "engine": "python-docx",
                }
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

        # 1. Try pdfplumber
        try:
            import pdfplumber
            from app.core.file_crypto import open_plaintext
            with open_plaintext(pdf_path) as plain_path:
                with pdfplumber.open(plain_path) as pdf:
                    buf = ""
                    for page in pdf.pages:
                        page_text = page.extract_text() or ""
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
                    buf = ""
                    for page in reader.pages:
                        page_text = page.extract_text() or ""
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
                    buf = ""
                    for page in doc:
                        buf += page.get_text()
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

        return {
            "status": "success",
            "text": text[:200000],
            "pages": pages,
            "filename": os.path.basename(pdf_path),
            "file_path": pdf_path,
            "engine": engine,
        }
    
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
