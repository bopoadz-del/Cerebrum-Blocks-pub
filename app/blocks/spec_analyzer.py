"""Spec Analyzer Block: the facts of a specification, each with its sentence, from a text or a PDF.

The whole code is the block's own folder, ``block_registry/spec_analyzer/kspecread``, which is what a product copies. This
class adds what the Store itself has: encrypted uploads, and the ocr block for a PDF without a text layer. A file is named
by the Store's own code only, beside the input or as a ``pathlib.Path``; in the input it is refused.
"""

import logging
from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.spec_analyzer.kspecread import (
    PLACES,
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
    version = "2.0.0"
    description = "Gives every figure, grade, standard, date and duration of a specification with its unit, its sentence and the words that decide what it means; the meaning is for the reader"
    layer = 3
    tags = ["domain", "construction", "specs", "pdf", "compliance", "materials"]
    # Require the ocr block so scanned/image-only spec PDFs (no text layer)
    # still extract real content instead of silently returning empty lists.
    # When the text layer comes back below the threshold, _extract_text falls
    # back to OCR via the wired dep — mirroring document_engine.
    requires = ["ocr"]
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    places = PLACES
    default_config = {
        "max_pages": 100,
        # If PyMuPDF's text layer yields fewer than this many chars across
        # the whole sampled range, treat the PDF as image-only and OCR it.
        "ocr_fallback_min_chars": 200,
    }

    ui_schema = {
        "input": {
            "type": "text",
            "placeholder": "Paste the text of a specification, or chain it from a pdf or ocr block...",
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "facts", "type": "list", "label": "Facts, each with its sentence"},
                {"name": "not_read", "type": "list", "label": "Not certain, with the reason"},
                {"name": "standards_referenced", "type": "list", "label": "Standards the text names"},
                {"name": "named", "type": "list", "label": "Materials, papers and checks named"},
                {"name": "sections_found", "type": "number", "label": "Sections"},
            ],
        },
        "quick_actions": [
            {"icon": "", "label": "List Facts", "prompt": "List every figure, grade and standard with its sentence"},
            {"icon": "", "label": "Find Standards", "prompt": "List all standards and codes the text names"},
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
        if file_path is None:
            return answer(text)
        file_path = str(file_path)
        try:
            from app.core.file_crypto import open_plaintext

            # an upload that was stored encrypted is read as it was; a plain file is read where it stands
            with open_plaintext(file_path) as plain_path:
                pages = read_pdf(plain_path, int(max_pages))
        except ImportError:
            return {"status": "error", "error": "pymupdf not installed. Run: pip install pymupdf"}
        except Exception as e:
            return {"status": "error", "error": f"PDF extraction failed: {e}"}

        length, said = len("".join(pages["texts"]).strip()), "no OCR block is connected"
        if length < int(self.config.get("ocr_fallback_min_chars", 200)):
            read, said = await self._by_ocr(file_path)
            if len(read) > length:  # one text for all the pages: which page a word stands on is known only where it says so
                known = pages["page_count"] == 1 or "\f" in read
                return answer(None, {**pages, "texts": read.split("\f") if known else read, "pages_without_text": []})
        if not length:
            return no_text(pages["page_count"], said)
        return answer(None, pages)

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
