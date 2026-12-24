"""Primavera block: schedules from .xer and P6 XML files.

The code is the block's own folder, ``block_registry/primavera/kprimavera``, so a product that copies the folder has all
of it. This class is the Store's door to it: the same actions and the same answers.
"""

from __future__ import annotations

from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.primavera.kprimavera import ACTIONS, ask
from block_registry.primavera.kprimavera.actions import PLACES


class PrimaveraBlock(UniversalBlock):
    auto_validate = False
    name = "primavera"
    version = "1.0.0"
    description = (
        "Primavera schedules from files: reads .xer and P6 XML, works out the critical path with float and a "
        "near-critical band, a look-ahead, people on site, what moved between a baseline and an update, builds a "
        "schedule from rows and writes Excel."
    )
    layer = 3
    tags: ClassVar[list[str]] = ["domain", "construction", "schedule", "primavera", "xer", "cpm"]
    requires: ClassVar[list[str]] = []
    server_words: ClassVar[tuple[str, ...]] = ()  # a word it does not know is refused, the server's too
    takes: ClassVar[tuple[str, ...]] = ("action", *dict.fromkeys(name for _, names in ACTIONS.values() for name in names))

    default_config: ClassVar[dict[str, Any]] = {}
    places: ClassVar[dict[str, str]] = PLACES

    ui_schema: ClassVar[dict[str, Any]] = {
        "input": {"type": "file", "accept": [".xer", ".xml"], "placeholder": "A Primavera .xer or P6 XML export"},
        "output": {"type": "json", "fields": [
            {"name": "status", "type": "string", "label": "Status"},
            {"name": "critical_path", "type": "list", "label": "Critical path"},
            {"name": "activities", "type": "list", "label": "Activities"},
        ]},
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        """``action`` and that action's inputs, in ``input_data`` or in ``params``; where the two differ it is refused. A
        refusal carries ``error``."""
        out = ask(input_data, params)
        return out if out["status"] == "ok" else self._refused(out)

    @staticmethod
    def _refused(out: dict[str, Any]) -> dict[str, Any]:
        return {**out, "success": False, "error": out["reason"]}
