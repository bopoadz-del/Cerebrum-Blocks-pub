"""PDF Block v2 - Extract text from PDF files using TypedBlock

This is the v2 implementation using the TypedBlock system with schema validation.
"""

import logging
import os
from typing import Any, Dict

from app.core.files_root import OutsideTheFolder, in_the_folder
from app.core.one_call import one_call
from app.core.typed_block import TypedBlock
from app.core.schema_registry import TextContent


logger = logging.getLogger(__name__)


class PDFBlockV2(TypedBlock):
    """Extract text from PDF files - v2 with schema support"""
    
    name = "pdf_v2"
    version = "2.0"
    description = (
        "Extract the text of a PDF, from a file under the folder the product opens to requests (LOCAL_DRIVE_ROOT, else "
        "DATA_DIR) or from a public address. The answer says which pages and how many characters are missing from it, "
        "which pages hold no text, and that a damaged file was mended. Tables are not read as tables"
    )
    call_config_keys = ("max_pages", "text_limit")
    layer = 3
    tags = ["domain", "documents", "pdf", "v2"]
    # OCR is wired so image-only / scanned PDFs (CAD drawings, photocopied
    # specs) still produce real text instead of silently returning "". Same
    # pattern as document_engine — fall back when the PyMuPDF text layer is
    # below `ocr_fallback_min_chars`.
    requires = ["ocr"]

    default_config = {
        "max_pages": 100,
        "text_limit": 20000,
        "ocr_fallback_min_chars": 200,
    }
    
    # Input: file path or dict with file info
    input_schema = {
        "type": "object",
        "properties": {
            "file_path": {"type": "string"},
            "path": {"type": "string"},
            "url": {"type": "string"}
        },
        "anyOf": [
            {"required": ["file_path"]},
            {"required": ["path"]},
            {"required": ["url"]}
        ]
    }
    
    # Output: TextContent schema
    output_schema = TextContent
    
    # Type declarations for orchestrator
    accepted_input_types = ["PDFContent", "FileContent"]
    produced_output_types = ["TextContent"]
    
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
                {"name": "pages", "type": "number", "label": "Pages"},
                {"name": "source", "type": "string", "label": "Source"}
            ]
        }
    }
    
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Extract text from PDF and return TextContent format"""
        beside = {k: v for k, v in (params or {}).items() if k != "input"}
        if isinstance(input_data, dict):
            input_data = one_call(input_data, beside, same=[("file_path", "path", "url")])
        elif input_data is None:
            input_data = beside
        elif self._get_pdf_path(beside) not in (None, input_data):
            return self._error_response("a file is said beside the input and differently in it")
        limits = {}
        for name in ("max_pages", "text_limit"):
            limits[name] = (input_data.get(name) if isinstance(input_data, dict) else None) or beside.get(name) or self.config.get(name)
            if isinstance(limits[name], bool) or not isinstance(limits[name], int) or limits[name] < 1:
                return self._error_response(f"{name} must be a whole number above 0")

        # Download from URL if needed
        pdf_path = self._get_pdf_path(input_data)
        if not pdf_path or not isinstance(pdf_path, str):
            return self._error_response("No PDF provided")
        name_given, fetched = os.path.basename(pdf_path), None

        if pdf_path.startswith("http://") or pdf_path.startswith("https://"):
            import httpx, tempfile
            try:
                from app.core.url_guard import validate_public_url
                pdf_path = validate_public_url(pdf_path)  # SSRF guard
                async with httpx.AsyncClient(follow_redirects=False) as client:
                    resp = await client.get(pdf_path, timeout=30)
                    resp.raise_for_status()
                    with tempfile.NamedTemporaryFile(delete=False, suffix=".pdf") as f:
                        f.write(resp.content)
                        pdf_path = fetched = f.name
            except Exception as e:
                return self._error_response(f"Download failed: {str(e)}")
        else:
            try:
                pdf_path = str(in_the_folder(pdf_path))
            except OutsideTheFolder as e:
                return self._error_response(str(e))

        if not os.path.exists(pdf_path):
            return self._error_response(f"File not found: {name_given}")
        
        # Extract using PyMuPDF
        try:
            import fitz  # PyMuPDF

            doc = fitz.open(pdf_path, filetype="pdf")
            if doc.needs_pass:
                return self._error_response("the PDF is locked with a password")
            pages, damaged = len(doc), bool(doc.is_repaired)
            texts = [page.get_text() for _, page in zip(range(limits["max_pages"]), doc)]
            doc.close()
            text = "".join(texts)
            blank = [i + 1 for i, t in enumerate(texts) if not t.strip()]

            # OCR fallback for image-only / scanned PDFs (zero text layer).
            # When the text layer is below threshold, render → OCR → use that
            # text. Mirrors document_engine. Without this, drawings come out
            # as empty `text` and any downstream block (LLM, spec_analyzer,
            # boq_processor) gets nothing.
            source = "pdf"
            min_chars = int(self.config.get("ocr_fallback_min_chars", 200))
            if len(text.strip()) < min_chars:
                ocr_block = self.get_dep("ocr")
                if ocr_block is not None:
                    try:
                        ocr_result = await ocr_block.process({"file_path": pdf_path}) or {}
                        ocr_text = (ocr_result.get("text") or "").strip()
                        if len(ocr_text) > len(text.strip()):
                            text = ocr_text
                            source = "pdf+ocr"
                    except Exception:
                        # OCR is best-effort — if it fails, return whatever
                        # PyMuPDF gave us; an empty text is refused below.
                        logger.warning("pdf_v2: the ocr block failed", exc_info=True)
            if not text.strip():
                return self._error_response(f"no text on the {len(texts)} pages read: they are pictures, and no OCR read them")

            left_out = []
            if pages > len(texts):
                left_out.append(f"pages {len(texts) + 1} to {pages} of {pages}")
            if len(text) > limits["text_limit"]:
                left_out.append(f"{len(text) - limits['text_limit']} of the {len(text)} characters read")
            warnings = ["the file is damaged and was mended while reading: content may be missing"] if damaged else []
            if blank and source == "pdf":
                warnings.append(f"no text on page{'s' if len(blank) > 1 else ''} {', '.join(map(str, blank))}: a picture, or empty")
            # Return TextContent format
            return {
                "status": "success",
                "text": text[:limits["text_limit"]],
                "source": source,
                "pages": pages,
                "pages_read": len(texts),
                "truncated": bool(left_out),
                "left_out": left_out,
                "warnings": warnings,
                "metadata": {
                    "filename": name_given,
                    "total_pages": pages,
                    "extracted_at": self._timestamp()
                }
            }
            
        except ImportError:
            return self._error_response("PyMuPDF not installed")
        except Exception as e:
            said = str(e).replace(repr(pdf_path)[1:-1], name_given).replace(pdf_path, name_given)
            return self._error_response(f"PDF extraction failed: {said}")
        finally:
            if fetched:
                os.unlink(fetched)

    def _get_pdf_path(self, input_data: Any) -> str:
        """Extract PDF path from input"""
        if isinstance(input_data, str):
            return input_data
        elif isinstance(input_data, dict):
            return input_data.get("file_path") or input_data.get("path") or input_data.get("url")
        return None
    
    def _error_response(self, message: str) -> Dict:
        """Return standardized error response"""
        return {
            "status": "error",
            "error": message,
            "text": "",
            "source": "pdf",
            "pages": 0,
            "metadata": {
                "error": message,
                "extracted_at": self._timestamp()
            }
        }
    
    def _timestamp(self) -> str:
        """Get current ISO timestamp"""
        from datetime import datetime, timezone
        return datetime.now(timezone.utc).isoformat()
