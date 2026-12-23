"""BIM Block for the Store. The whole code is ``block_registry/bim/ifcmodels``, on the code of bim_extractor and drawing_qto;
this class gives it the Store's way of being called."""

from __future__ import annotations

from typing import Any

from app.core.file_crypto import open_plaintext
from app.core.universal_base import UniversalBlock
from block_registry.bim.ifcmodels import ACTIONS, SUPPORTED_FORMATS, answer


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

    ACTIONS = ACTIONS
    SUPPORTED_FORMATS = SUPPORTED_FORMATS

    ui_schema = {
        "input": {"type": "file", "accept": [".ifc", ".pdf"], "placeholder": "IFC path or folder payload", "multiline": False},
        "output": {"type": "json", "fields": [{"name": "result", "type": "json", "label": "Result"}]},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS), "default": "parse_ifc"}],
        "quick_actions": [],
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        params = params or {}
        if isinstance(input_data, str):
            data: dict[str, Any] = {**params, "file_path": input_data}
        elif isinstance(input_data, dict) or input_data is None:
            data = {**params, **(input_data or {})}
        else:
            return {"status": "error", "error": f"The input must be a model's path or an object with file_path, not {input_data!r}."}
        action = params.get("action") or data.get("action")
        if action != "process_pdf":
            return answer(action, data, plain=open_plaintext)
        # a drawing goes to the drawing_qto block as this server holds it, with its own gate and its own way to its files
        reader = self.resolve_block("drawing_qto")
        if reader is None:
            return {"status": "error", "error": "A PDF drawing is read by the drawing_qto block, which is not switched on here."}
        asked: list[Any] = []
        refused = answer(action, data, read_drawing=lambda path: asked.append(path) or {})
        return await reader.process({"file_path": asked[0]}, {"action": "read"}) if asked else refused
