"""VDC clash detection for the Store. The whole code is the block's own folder, ``block_registry/vdc_clash_detection/boxclash``;
this class gives it the Store's way of being called. Persistence: none. Each call is pure."""

from __future__ import annotations

from typing import Any

from app.core.universal_base import UniversalBlock
from block_registry.vdc_clash_detection.boxclash import detect, intersection

__all__ = ["VdcClashDetectionBlock", "intersection"]


class VdcClashDetectionBlock(UniversalBlock):
    """Clash and clearance check of boxes. Does not read a model file and does not invent clashes."""

    name = "vdc_clash_detection"
    version = "1.2.0"
    classification = "verified_executable"
    requires: list[str] = []
    layer = 2
    tags = ["vdc", "bim", "clash"]
    default_config: dict[str, Any] = {}
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [{"name": "action", "type": "select", "options": ["detect"], "default": "detect"}],
        "quick_actions": [],
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        data, refused = self.input_object(input_data, 'give {"elements": [{"id", "element_type", "discipline", "min", "max"}, ...]}')
        if refused:
            return {"status": "error", "error": refused}
        action = (params or {}).get("action") or data.get("action") or "detect"
        if action != "detect":
            return {"status": "error", "error": f"Unknown action: {action!r}. The only one is detect."}
        return detect(data.get("elements"))

    detect = staticmethod(detect)
