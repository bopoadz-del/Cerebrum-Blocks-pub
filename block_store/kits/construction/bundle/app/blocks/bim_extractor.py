"""BIM Extractor Block for the Store. The whole code is the block's own folder, ``block_registry/bim_extractor/ifcread``; this
class gives it the Store's way of being called."""

from __future__ import annotations

from typing import Any

from app.core.file_crypto import open_plaintext
from app.core.universal_base import UniversalBlock
from block_registry.bim_extractor.ifcread import SETTINGS, extract


class BIMExtractorBlock(UniversalBlock):
    auto_validate = False
    name = "bim_extractor"
    version = "1.3.0"
    description = "Extract building elements, quantities, and clash report from IFC BIM models"
    layer = 3
    tags = ["domain", "construction", "bim", "ifc", "quantities", "clash"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too

    default_config = dict(SETTINGS)

    ui_schema = {
        "input": {
            "type": "file",
            "accept": [".ifc"],
            "placeholder": "Upload IFC BIM model (.rvt/.nwd: export to IFC first)...",
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "building_elements", "type": "list", "label": "Elements"},
                {"name": "quantities", "type": "json", "label": "Quantities"},
                {"name": "clash_report", "type": "json", "label": "Clashes"},
                {"name": "element_count", "type": "number", "label": "Total Elements"},
            ],
        },
        "quick_actions": [
            {"icon": "", "label": "Extract All", "prompt": "Extract all building elements and quantities"},
            {"icon": "", "label": "Clash Detection", "prompt": "Run clash detection on this BIM model"},
            {"icon": "", "label": "Quantities", "prompt": "Extract material quantities for cost estimation"},
        ],
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        given = params or {}
        body = input_data
        if isinstance(input_data, dict):
            body = next((input_data[k] for k in ("file", "bytes", "file_path", "path", "text", "input") if input_data.get(k) is not None), None)
        if body is None:
            body = given.get("file_path")
        settings = {k: given.get(k, self.config.get(k, v)) for k, v in SETTINGS.items()}
        # the Store may keep uploads encrypted; the block itself reads plain files
        return extract(body, element_types=given.get("element_types"), location=given.get("location"), plain=open_plaintext, **settings)
