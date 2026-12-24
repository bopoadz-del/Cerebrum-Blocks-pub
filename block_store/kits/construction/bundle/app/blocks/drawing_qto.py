"""Drawing take-off for the Store. The whole code is the block's own folder, ``block_registry/drawing_qto/drawtakeoff``;
this class gives it the Store's way of being called."""

from __future__ import annotations

import os
from typing import Any

from app.core.file_crypto import open_plaintext
from app.core.universal_base import UniversalBlock
from block_registry.drawing_qto.drawtakeoff import (
    ACTIONS,
    PATHS,
    PLACES,
    TAKES,
    Refused,
    fields_from_text,
    gather,
    markups_on,
    tables_on,
    take_off,
)


class DrawingQTOBlock(UniversalBlock):
    name = "drawing_qto"
    version = "2.1.0"
    description = ("Read a DXF or PDF drawing: lengths, areas and block counts, a sheet's scale checked against its own "
                   "dimensions, its title block, ruled tables and markups")
    layer = 3
    tags = ["domain", "construction", "drawing", "qto", "dxf", "pdf", "quantities"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *PATHS)
    places = dict.fromkeys(PATHS, PLACES["file_path"])

    default_config = {"unit_scale": 1.0, "area_layer_filter": [], "min_area_m2": 0.01}

    ui_schema = {
        "input": {"type": "file", "accept": [".dxf", ".pdf"], "placeholder": "Upload a DXF or PDF drawing..."},
        "output": {
            "type": "table",
            "fields": [
                {"name": "measurements", "type": "list", "label": "Lengths"},
                {"name": "areas", "type": "list", "label": "Areas"},
                {"name": "blocks", "type": "list", "label": "Blocks counted"},
                {"name": "by_layer", "type": "list", "label": "Totals by layer"},
                {"name": "total_length_m", "type": "number", "unit": "m", "label": "Total length"},
                {"name": "total_area_m2", "type": "number", "unit": "m\u00b2", "label": "Total area"},
            ],
        },
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS), "default": "read"}],
        "quick_actions": [
            {"icon": "", "label": "Full take-off", "prompt": "Extract all quantities from this drawing"},
            {"icon": "", "label": "Title block", "prompt": "Read the title block of this drawing"},
            {"icon": "", "label": "Schedules", "prompt": "Read the tables on this drawing"},
        ],
    }

    async def process(self, input_data: Any, params: dict = None) -> dict:
        try:
            path, action, settings = gather(input_data, params)
        except Refused as exc:
            return {"status": "error", "error": str(exc)}
        if isinstance(path, str) and path.strip().lower().endswith(".dxf") and action in (None, "read", "measure"):
            settings = {**{k: v for k in self.default_config if (v := self.config.get(k)) is not None}, **settings}
        if not isinstance(path, str) or not os.path.isfile(path):
            return take_off(path, action, **settings)
        # the Store may keep uploads encrypted; the block itself reads plain files
        with open_plaintext(path) as plain:
            return take_off(plain, action, **settings)

    # What the construction container reads from a page it has open.
    tables_on = staticmethod(tables_on)
    markups_on = staticmethod(markups_on)
    fields_from_text = staticmethod(fields_from_text)
