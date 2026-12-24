"""Construction Block v2 - the facts of a construction text, each with its sentence.

The whole code is the block's own folder, ``block_registry/construction_v2/ksitetext``, which is what a product copies.
This class gives it the Store's way of being called: TextContent (from pdf_v2, ocr_v2 ...) or plain text in,
ConstructionAnalysis out.
"""

from datetime import datetime, timezone
from typing import Any, Dict

from app.core.schema_registry import ConstructionAnalysis, TextContent
from app.core.typed_block import TypedBlock
from block_registry.construction_v2.ksitetext import TAKES, ask


class ConstructionBlockV2(TypedBlock):
    """
    Input: TextContent (extracted document text) or a plain string.
    Output: ConstructionAnalysis:
      facts                 every figure, grade, standard, date and duration in the order written: kind, value, unit, currency,
                            raw, its whole sentence, page, place, words_that_decide, and meaning "for the reader of the sentence"
      not_read              figures that can be read more than one way, with the reason and what they may be
      named                 materials, papers, clauses and parties the sentences name
      measurements          those of the facts that carry a unit, with their kind as type
      quantities            the same by kind: {"volume": [{"value": 120, "unit": "m3", "raw": "120 m3"}]}
      materials             the materials the text names
    and of a schedule its activities, each with the times written in its line. What a sentence means (asked for, forbidden, a
    limit, the contract sum) is not said: a product's language model or a person reads it from the sentence.
    """
    
    name = "construction_v2"
    version = "3.0"
    description = "Gives every figure, grade, standard, date and duration of a construction text with its unit, its sentence and the words that decide what it means; the meaning is for the reader"
    layer = 3
    tags = ["domain", "construction", "aec", "v2"]
    requires = []
    
    default_config = {
        "extract_measurements": True,
        "extract_quantities": True,
        "extract_materials": True
    }
    server_words = ()  # a word it does not know is refused, the server's too
    takes = TAKES
    call_config_keys = ("extract_measurements", "extract_quantities", "extract_materials")
    
    # Input: TextContent from pdf_v2, ocr_v2, etc.
    input_schema = TextContent
    
    # Output: ConstructionAnalysis
    output_schema = ConstructionAnalysis
    
    # Type declarations for orchestrator
    accepted_input_types = ["TextContent", "PDFContent"]
    produced_output_types = ["ConstructionAnalysis"]
    
    ui_schema = {
        "input": {
            "type": "text",
            "placeholder": "Paste construction document text or chain from PDF/OCR...",
            "multiline": True
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "facts", "type": "array", "label": "Facts, each with its sentence"},
                {"name": "measurements", "type": "array", "label": "Quantities as written"},
                {"name": "quantities", "type": "object", "label": "Quantities by kind"},
                {"name": "materials", "type": "array", "label": "Materials named"},
                {"name": "not_read", "type": "array", "label": "Figures not read, with the reason"},
                {"name": "confidence", "type": "percentage", "label": "Share of the figures that can be read in one way"}
            ]
        },
        "quick_actions": [
            {"icon": "📐", "label": "Read Quantities", "prompt": "Read every quantity in this text with its unit"},
            {"icon": "📊", "label": "List Materials", "prompt": "List the materials this text names"}
        ]
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Input: TextContent, or a plain string. Output: ConstructionAnalysis, or an error that says why nothing was read."""
        result = ask(input_data, params, {name: self.config.get(name) for name in self.default_config})
        result["metadata"]["extracted_at"] = datetime.now(timezone.utc).isoformat()
        return result
