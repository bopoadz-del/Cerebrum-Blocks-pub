"""Spec Analyzer Block: what a specification asks for, from a PDF or a text.

The whole code is the block's own folder, ``block_registry/spec_analyzer/kspecread``, which is what a product copies. This
class adds what the Store itself has: encrypted uploads, and the ocr block for a PDF without a text layer.
"""

import logging
from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.spec_analyzer.kspecread import (
    SAME,
    TAKES,
    answer,
    gather,
    no_text,
    read_pdf,
    wrong_input,
)

logger = logging.getLogger(__name__)


class SpecAnalyzerBlock(UniversalBlock):
    auto_validate = False
    name = "spec_analyzer"
    version = "1.0.0"
    description = "Reads a specification: strengths, grades, standards, materials and duties it asks for, and apart from them what it rules out"
    layer = 3
    tags = ["domain", "construction", "specs", "pdf", "compliance", "materials"]
    # Require the ocr block so scanned/image-only spec PDFs (no text layer)
    # still extract real content instead of silently returning empty lists.
    # When the text layer comes back below the threshold, _extract_text falls
    # back to OCR via the wired dep — mirroring document_engine.
    requires = ["ocr"]
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    default_config = {
        "max_pages": 100,
        # If PyMuPDF's text layer yields fewer than this many chars across
        # the whole sampled range, treat the PDF as image-only and OCR it.
        "ocr_fallback_min_chars": 200,
    }

    ui_schema = {
        "input": {
            "type": "file",
            "accept": [".pdf"],
            "placeholder": "Upload project specification PDF...",
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "grade_requirements", "type": "list", "label": "Grade Requirements"},
                {"name": "material_specs", "type": "list", "label": "Material Specs"},
                {"name": "compliance_flags", "type": "list", "label": "Compliance Flags"},
                {"name": "excluded", "type": "list", "label": "Ruled out"},
                {"name": "not_read", "type": "list", "label": "Not certain, with the reason"},
                {"name": "sections_found", "type": "number", "label": "Sections"},
            ],
        },
        "quick_actions": [
            {"icon": "", "label": "Extract Specs", "prompt": "Extract all material specifications and grade requirements"},
            {"icon": "", "label": "Check Compliance", "prompt": "Check specification for ASTM/ACI/SASO compliance requirements"},
            {"icon": "", "label": "Find Standards", "prompt": "List all referenced standards and codes"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        given, refusal = gather(input_data, params)
        if refusal:
            return refusal
        file_path, text = given.get("file_path"), given.get("text", "")
        max_pages = given.get("max_pages", self.config.get("max_pages", 100))
        wrong = wrong_input(file_path, text, max_pages)
        if wrong:
            return wrong
        if not file_path:
            return answer(text)
        try:
            from app.core.file_crypto import open_plaintext

            # an upload that was stored encrypted is read as it was; a plain file is read where it stands
            with open_plaintext(file_path) as plain_path:
                pages = read_pdf(plain_path, int(max_pages))
        except ImportError:
            return {"status": "error", "error": "pymupdf not installed. Run: pip install pymupdf"}
        except Exception as e:
            return {"status": "error", "error": f"PDF extraction failed: {e}"}

        text, said = pages["text"], "no OCR block is connected"
        if len(text.strip()) < int(self.config.get("ocr_fallback_min_chars", 200)):
            read, said = await self._by_ocr(file_path)
            if len(read) > len(text.strip()):
                text, pages = read, {**pages, "pages_without_text": []}
        if not text.strip():
            return no_text(pages["page_count"], said)
        return answer(text, pages)

    async def _by_ocr(self, file_path: str) -> tuple[str, str]:
        """(the text the ocr block reads, or "" and why there is none)."""
        ocr_block = self.get_dep("ocr")
        if ocr_block is None:
            return "", "no OCR block is connected"
        try:
            result = await ocr_block.process({"file_path": file_path})
        except Exception as exc:
            logger.warning("spec_analyzer: the ocr block failed: %s", exc)
            return "", f"OCR failed: {exc}"
        if result.get("error"):
            return "", f"OCR failed: {result['error']}"
        return (result.get("text") or "").strip(), "OCR read nothing either"
