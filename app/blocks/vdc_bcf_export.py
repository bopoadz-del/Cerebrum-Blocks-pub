"""VDC BCF export for the Store. The whole code is the block's own folder, ``block_registry/vdc_bcf_export/bcfwrite``; this class
gives it the Store's way of being called."""

from __future__ import annotations

from app.core.universal_base import UniversalBlock
from block_registry.vdc_bcf_export.bcfwrite import PLACES, TAKES, ask, export


class VdcBcfExportBlock(UniversalBlock):
    """Write a BCF 2.1 zip from clash dicts."""

    name = "vdc_bcf_export"
    version = "1.2.0"
    classification = "verified_executable"
    requires = []
    layer = 2
    tags = ["vdc", "bim", "bcf"]
    default_config = {}
    server_words = ()  # a word it does not know is refused, the server's too
    takes = TAKES
    places = PLACES
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [{"name": "action", "type": "select", "options": ["export"], "default": "export"}],
        "quick_actions": [],
    }

    async def process(self, input_data, params=None):
        data, refused = self.input_object(input_data, 'give {"clashes": [...], "output_path": "issues.bcfzip"}')
        if refused:
            return {"status": "error", "error": refused}
        return ask(data, params)

    export = staticmethod(export)
