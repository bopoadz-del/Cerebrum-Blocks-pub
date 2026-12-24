"""BIM Block for the Store. The whole code is ``block_registry/bim/ifcmodels``, on the code of bim_extractor and drawing_qto;
this class gives it the Store's way of being called."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from app.core.file_crypto import open_plaintext
from app.core.universal_base import UniversalBlock
from block_registry.bim.ifcmodels import (
    ACTIONS,
    PLACES,
    SAME,
    SUPPORTED_FORMATS,
    TAKES,
    ModelError,
    answer,
    gather,
    refusal,
)


class BIMBlock(UniversalBlock):
    """IFC models: parse, list elements, find what stands in a box, compare two versions, index a folder."""

    auto_validate = False
    name = "bim"
    version = "1.3.0"
    description = ("Read IFC models: their elements by type, the elements in a box, the elements added and removed between two versions, and "
                   "the models of a folder")
    requires = ["bim_extractor", "drawing_qto"]
    layer = 6  # Domain layer
    tags = ["construction", "bim", "cad", "domain"]
    default_config = {}
    server_words = ()  # a word it does not know is refused, the server's too
    takes = ("action", *(name for names in (*TAKES.values(), *SAME) for name in names))

    places = {**PLACES, **dict.fromkeys(SAME[0], "")}
    ACTIONS = ACTIONS
    SUPPORTED_FORMATS = SUPPORTED_FORMATS

    ui_schema = {
        "input": {"type": "file", "accept": [".ifc", ".pdf"], "placeholder": "IFC path or folder payload", "multiline": False},
        "output": {"type": "json", "fields": [{"name": "result", "type": "json", "label": "Result"}]},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS), "default": "parse_ifc"}],
        "quick_actions": [],
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            action, data = gather(input_data, params)
        except ModelError as exc:
            return refusal(exc)
        if action != "process_pdf":
            return answer(action, data, plain=open_plaintext)
        # a drawing goes to the drawing_qto block as this server holds it, with its own gate and its own way to its files
        reader = self.resolve_block("drawing_qto")
        if reader is None:
            return {"status": "error", "error": "A PDF drawing is read by the drawing_qto block, which is not switched on here."}
        asked: list[Any] = []
        refused = answer(action, data, read_drawing=lambda path: asked.append(path) or {})
        return await reader.process(None, {"action": "read", "file_path": Path(asked[0]) if isinstance(asked[0], str) else asked[0]}) if asked else refused
