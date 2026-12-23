"""Construction Block v2 - reads what a construction text states.

The whole code is the block's own folder, ``block_registry/construction_v2/ksitetext``, which is what a product copies.
This class gives it the Store's way of being called: TextContent (from pdf_v2, ocr_v2 ...) or plain text in,
ConstructionAnalysis out.
"""

from datetime import datetime, timezone
from typing import Any, Dict

from app.core.schema_registry import ConstructionAnalysis, TextContent
from app.core.typed_block import TypedBlock
from block_registry.construction_v2.ksitetext import analyse


class ConstructionBlockV2(TypedBlock):
    """
    Input: TextContent (extracted document text) or a plain string.
    Output: ConstructionAnalysis:
      measurements          every quantity in the order written: type, value (or low and high), unit, item,
                            raw, context, and bound (at_most, at_least ...) where the text sets a limit
      quantities            the same ones by kind: {"volume": [{"item": "soil", "value": 120, "unit": "m3"}]}
      materials             the materials the text names
      not_read              figures that can be read more than one way, with the reason
      figures_without_unit  figures that carry no unit, with the words beside them
    and what the kind of document adds: clauses, obligations and the contract sum; methods and qa_qc; activities and
    milestones, with the activities whose duration was not read.
    """
    
    name = "construction_v2"
    version = "2.0"
    description = "Reads the quantities of a construction text, each with its unit and the words it belongs to, and the materials and terms it names"
    layer = 3
    tags = ["domain", "construction", "aec", "v2"]
    requires = []
    
    default_config = {
        "extract_measurements": True,
        "extract_quantities": True,
        "extract_materials": True
    }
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
                {"name": "measurements", "type": "array", "label": "Quantities as written"},
                {"name": "quantities", "type": "object", "label": "Quantities by kind"},
                {"name": "materials", "type": "array", "label": "Materials named"},
                {"name": "not_read", "type": "array", "label": "Figures not read, with the reason"},
                {"name": "figures_without_unit", "type": "array", "label": "Figures without a unit"},
                {"name": "confidence", "type": "percentage", "label": "Share of the figures that were read"}
            ]
        },
        "quick_actions": [
            {"icon": "📐", "label": "Read Quantities", "prompt": "Read every quantity in this text with its unit"},
            {"icon": "📊", "label": "List Materials", "prompt": "List the materials this text names"}
        ]
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Input: TextContent, or a plain string. Output: ConstructionAnalysis, or an error that says why nothing was read."""
        params = params or {}
        given = None if isinstance(input_data, dict) and not input_data else input_data
        result = analyse(
            given,
            params.get("analysis_type"),
            params.get("max_measurements", 1000),
            measurements=self.config.get("extract_measurements"),
            quantities=self.config.get("extract_quantities"),
            materials=self.config.get("extract_materials"),
            raw=bool(params.get("include_raw")),
        )
        result["metadata"]["extracted_at"] = datetime.now(timezone.utc).isoformat()
        return result
