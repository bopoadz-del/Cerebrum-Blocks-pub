"""Primavera Parser Block - Parse Oracle Primavera P6 XER schedule files

The code is the primavera block's (``block_registry/primavera/kprimavera``, ``parser``); this class is the Store's door
to it, and opens files the Store keeps encrypted.
"""

from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.primavera.kprimavera.parser import DEFAULTS, PATHS, PLACES, TAKES, answer


class PrimaveraParserBlock(UniversalBlock):
    auto_validate = False
    name = "primavera_parser"
    version = "1.0.0"
    description = "Parse Primavera P6 .xer schedule files: critical path, low-float activities, milestones, resource definitions"
    layer = 3
    tags: ClassVar[list[str]] = ["domain", "construction", "schedule", "primavera", "xer", "cpm"]
    requires: ClassVar[list[str]] = ["primavera"]
    server_words: ClassVar[tuple[str, ...]] = ()  # a word it does not know is refused, the server's too
    takes: ClassVar[tuple[str, ...]] = (*TAKES, *PATHS)
    places: ClassVar[dict[str, str]] = dict.fromkeys(PATHS, PLACES["file_path"])

    default_config: ClassVar[dict[str, Any]] = dict(DEFAULTS)

    ui_schema: ClassVar[dict[str, Any]] = {
        "input": {
            "type": "file",
            "accept": [".xer"],
            "placeholder": "Upload Primavera P6 .xer schedule file...",
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "activity_count", "type": "number", "label": "Activities"},
                {"name": "critical_path", "type": "list", "label": "Critical Path"},
                {"name": "low_float_activities", "type": "list", "label": "Low-Float Activities"},
                {"name": "milestones", "type": "list", "label": "Milestones"},
                {"name": "schedule_data", "type": "json", "label": "Schedule Summary"},
            ],
        },
        "quick_actions": [
            {"icon": "️", "label": "Low-Float Activities", "prompt": "Show activities with total float at or below the threshold"},
            {"icon": "", "label": "Milestones", "prompt": "List all project milestones"},
            {"icon": "", "label": "Resource Definitions", "prompt": "Show resource definitions from the RSRC table"},
        ],
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        from app.core.file_crypto import read_document

        return answer(input_data, params, self.config, read_document)
