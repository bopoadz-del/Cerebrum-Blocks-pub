"""Marker PDF Block - PDF text-layer extraction to Markdown-compatible text.

The block reads the PDF's embedded text layer with ``pypdfium2`` and falls
back to PyMuPDF (``fitz``) when pypdfium2 is absent or cannot open the file.
Neither engine depends on Pillow.

It used to wrap ``marker-pdf``. Every marker-pdf release up to 2.0.0, and
the surya-ocr it requires (0.22.1), pins ``pillow<11``, so every product
that vendored this block shipped Pillow 10.4.0 and its published advisories.

What the block does NOT do: OCR. A page with no text layer (a scanned
image) yields no text. That is never silent: such pages are listed in
``pages_without_text``, a document where no page has text is an error, and
the error says OCR is not provided here.

A text longer than ``max_chars`` is cut and says so: ``truncated``, how long
the whole is, and the pages that are not whole in it. Which file is read is
the product's when it names one beside the input; one that only the request
names is opened in the product's folder alone (``files_dir`` beside the input,
LOCAL_DRIVE_ROOT or DATA_DIR).
"""

import logging
import os
import tempfile
import threading
from typing import Any, Callable, Dict, List, Optional, Tuple

from app.core.one_source import one_source
from app.core.product_says import NotOpened, in_folder
from app.core.typed_block import TypedBlock, Schema, ContentType

logger = logging.getLogger(__name__)


class _EngineMissing(Exception):
    """The engine's package is not installed."""


def _pages_pypdfium2(pdf_path: str) -> List[str]:
    try:
        import pypdfium2 as pdfium
    except ImportError as e:
        raise _EngineMissing(str(e)) from e
    doc = pdfium.PdfDocument(pdf_path)
    try:
        texts = []
        for index in range(len(doc)):
            page = doc[index]
            textpage = page.get_textpage()
            try:
                texts.append(textpage.get_text_range())
            finally:
                textpage.close()
                page.close()
        return texts
    finally:
        doc.close()


def _pages_pymupdf(pdf_path: str) -> List[str]:
    try:
        import fitz
    except ImportError as e:
        raise _EngineMissing(str(e)) from e
    with fitz.open(pdf_path) as doc:
        return [page.get_text() for page in doc]


#: Neither engine may be entered by two threads at once: the program itself dies of it. Whoever reads a PDF here waits.
_ONE_AT_A_TIME = threading.Lock()

#: Tried in order; the first engine that opens the file is the answer.
ENGINES: Tuple[Tuple[str, Callable[[str], List[str]]], ...] = (
    ("pypdfium2", _pages_pypdfium2),
    ("pymupdf", _pages_pymupdf),
)


def _normalise(text: str) -> str:
    return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()


def _try_marker(pdf_path: str) -> Optional[Dict[str, Any]]:
    """Extract the text layer of ``pdf_path``.

    Returns ``{"text", "pages", "engine", "pages_without_text"}`` from the
    first engine that opens the file, or ``None`` when no engine is installed
    or none can read it -- callers such as the ``pdf`` block fall through to
    their own parsers on ``None``. ``extract`` reports which of those it was.
    """
    result, _ = extract(pdf_path)
    return result


def extract(pdf_path: str) -> Tuple[Optional[Dict[str, Any]], str]:
    """``(result, "")`` on success, ``(None, reason)`` otherwise."""
    missing, failed = [], []
    for name, read_pages in ENGINES:
        try:
            with _ONE_AT_A_TIME:
                pages = [_normalise(t) for t in read_pages(pdf_path)]
        except _EngineMissing:
            missing.append(name)
            continue
        except Exception as e:  # a parser's own error type is engine-specific
            logger.warning("%s could not read %s: %s", name, pdf_path, e)
            failed.append(f"{name}: {e}")
            continue
        return (
            {
                "text": "\n\n".join(t for t in pages if t),
                "page_lengths": [len(t) for t in pages],
                "pages": len(pages),
                "engine": name,
                "pages_without_text": [i + 1 for i, t in enumerate(pages) if not t],
            },
            "",
        )
    if failed:
        return None, "PDF could not be read (" + "; ".join(failed) + ")"
    return None, (
        "no PDF engine installed (tried " + ", ".join(missing) + "). "
        "Install it with: pip install pypdfium2"
    )


#: Said wherever a page had no text layer, so the gap is never silent.
NO_OCR = (
    "this block reads the PDF text layer only and does not OCR scanned "
    "pages; route image-only pages to an OCR block"
)


class MarkerBlock(TypedBlock):
    """Extract Markdown-compatible text from the text layer of PDF files."""

    name = "marker"
    version = "1.0.0"
    description = (
        "PDF to Markdown-compatible text from the PDF text layer "
        "(pypdfium2, PyMuPDF fallback); no OCR"
    )
    layer = 3
    tags = ["domain", "documents", "pdf", "markdown", "typed"]
    requires = []

    default_config = {"max_chars": 200000}

    #: The names a source comes under: a file, an address or the file's own content.
    SOURCES = ("file_path", "path", "url", "content", "file", "pdf_bytes", "bytes")

    input_schema = Schema(
        content_type=ContentType.FILE,
        required_fields=["file_path"],
        optional_fields=["path", "url"],
        format_hints={"accept": [".pdf"]},
    )

    output_schema = Schema(
        content_type=ContentType.TEXT,
        required_fields=["text"],
        optional_fields=["pages", "filename", "status", "engine", "pages_without_text", "warnings", "truncated", "chars_total", "pages_not_whole"],
        format_hints={"max_chars": 200000},
    )

    ui_schema = {
        "input": {
            "type": "file",
            "accept": [".pdf"],
            "placeholder": "Upload PDF...",
            "multiline": False,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "text", "type": "text", "label": "Markdown"},
                {"name": "pages", "type": "number", "label": "Pages"},
            ],
        },
        "quick_actions": [
            {
                "icon": "📄",
                "label": "Extract Markdown",
                "prompt": "Convert this PDF to clean Markdown",
            },
            {
                "icon": "📊",
                "label": "Extract Tables",
                "prompt": "Extract all tables from this PDF as Markdown tables",
            },
        ],
    }

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        if isinstance(input_data, str) and not input_data.startswith("http"):  # a path alone is the file
            input_data = {"file_path": input_data}
        return await super().execute(input_data, params)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Extract the text layer of a PDF. A file written only to read a content or a download is taken away again."""
        made: List[str] = []
        try:
            out = await self._read(input_data, params or {}, made)
        finally:
            for path in made:
                try:
                    os.unlink(path)
                except OSError as e:
                    logger.warning("marker: %s could not be removed: %s", path, e)
        if made and "file_path" in out:
            del out["file_path"]
            inside = input_data if isinstance(input_data, dict) else {}
            out["filename"] = str((params or {}).get("filename") or inside.get("filename") or out["filename"])
        return out

    async def _read(self, input_data: Any, params: Dict, made: List[str]) -> Dict:
        inside = input_data if isinstance(input_data, dict) else {}
        max_chars = params.get("max_chars", inside.get("max_chars", self.config.get("max_chars", 200000)))
        if isinstance(max_chars, bool) or not isinstance(max_chars, int) or max_chars < 1:
            return {"status": "error", "text": "", "pages": 0, "error": "max_chars must be a whole number from 1"}
        ours = any(params.get(name) for name in self.SOURCES)
        input_data = one_source(input_data, params if ours else None, self.SOURCES)

        # Resolve URL input
        url = None
        if isinstance(input_data, dict):
            url = input_data.get("url")
            if not url:
                raw = input_data.get("text") or input_data.get("input") or ""
                if isinstance(raw, str) and raw.startswith("http"):
                    url = raw
        elif isinstance(input_data, str) and input_data.startswith("http"):
            url = input_data

        if url:
            import httpx

            try:
                from app.core.url_guard import validate_public_url
                url = validate_public_url(url)  # SSRF guard
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    response = await client.get(url, timeout=30)
                    response.raise_for_status()
                    suffix = ".pdf" if ".pdf" in url.lower() else ".tmp"
                    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as f:
                        f.write(response.content)
                        input_data = f.name
                        made.append(f.name)
            except Exception as e:
                return {
                    "status": "error",
                    "text": "",
                    "pages": 0,
                    "error": f"Download failed: {str(e)}",
                }

        pdf_path = self._get_pdf_path(input_data, made)
        if not pdf_path:
            return {"status": "error", "text": "", "pages": 0, "error": "No PDF provided"}
        if not ours and pdf_path not in made:  # a file that only the request names
            try:
                pdf_path = in_folder(pdf_path, params, self.config)
            except NotOpened as why:
                return {"status": "error", "text": "", "pages": 0, "error": str(why)}
        if not os.path.exists(pdf_path):
            return {
                "status": "error",
                "text": "",
                "pages": 0,
                "error": f"File not found: {pdf_path}",
            }

        result, reason = extract(pdf_path)
        if result is None:
            return {"status": "error", "text": "", "pages": 0, "error": reason}

        blank = result["pages_without_text"]
        if result["pages"] and len(blank) == result["pages"]:
            return {
                "status": "error",
                "text": "",
                "pages": result["pages"],
                "pages_without_text": blank,
                "engine": result["engine"],
                "error": f"no page has a text layer: {NO_OCR}",
            }

        out = {
            "status": "success",
            "text": result["text"][:max_chars],
            "pages": result["pages"],
            "filename": os.path.basename(pdf_path),
            "file_path": pdf_path,
            "engine": result["engine"],
            "pages_without_text": blank,
        }
        warnings = [f"pages {blank} have no text layer: {NO_OCR}"] if blank else []
        whole = len(result["text"])
        out["truncated"] = whole > max_chars
        if out["truncated"]:
            end, cut_pages = 0, []
            for number, length in enumerate(result["page_lengths"], 1):
                if length:
                    end += length
                    if end > max_chars:
                        cut_pages.append(number)
                    end += 2  # the empty line between two pages
            out.update(chars_total=whole, chars_returned=max_chars, pages_not_whole=cut_pages)
            warnings.append(f"the text is cut: {max_chars} of {whole} characters; pages {cut_pages[0]} to {cut_pages[-1]} are missing or not whole. Ask for more with max_chars")
        with open(pdf_path, "rb") as fh:
            fh.seek(max(0, os.path.getsize(pdf_path) - 2048))
            if b"%%EOF" not in fh.read():
                warnings.append("the file has no end mark: it may be cut, and pages may be missing")
        if warnings:
            out["warnings"] = warnings
        return out

    def _get_pdf_path(self, input_data: Any, made: Optional[List[str]] = None) -> str:
        """Extract PDF path from input, writing bytes to a temp file if needed."""
        made = [] if made is None else made
        if isinstance(input_data, bytes):
            with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                f.write(input_data)
                made.append(f.name)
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
                        made.append(f.name)
                        return f.name
            file_bytes = input_data.get("file") or input_data.get("pdf_bytes") or input_data.get("bytes")
            if isinstance(file_bytes, bytes):
                with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                    f.write(file_bytes)
                    made.append(f.name)
                    return f.name
            return input_data.get("file_path") or input_data.get("path") or input_data.get("url")
        return None
