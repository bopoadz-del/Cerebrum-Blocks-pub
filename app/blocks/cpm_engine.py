"""CPM engine block: the critical path of a list of activities, and what follows from it.

The code is the primavera block's (``block_registry/primavera/kprimavera``, ``engine``); this class is the Store's door
to it. The working week, its holidays and the near-critical band are the caller's: none is assumed, and one that was
needed and not given is named under ``not_given``.
"""
from __future__ import annotations

from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.primavera.kprimavera.engine import answer


class CpmEngineBlock(UniversalBlock):
    auto_validate = False
    name = "cpm_engine"
    version = "1.0.0"
    description = (
        "Critical Path Method engine - ES/EF/LS/LF, "
        "total/free float, critical path, near-critical band, people on site by the busiest day, schedule "
        "compression, Primavera P6 XER parsing, look-ahead windowing and "
        "schedule Excel export. Circular-dependency detection refuses a "
        "cycle instead of computing nonsense; an unknown activity id is "
        "refused. The working week and the band are declared by the caller, never assumed. "
        "A list counts plain working days of one week; for work under way, date constraints or several "
        "calendars compute takes the text of the .xer. It runs on the primavera block's code. No AI, no network."
    )
    layer = 3
    tags: ClassVar[list[str]] = ["construction", "schedule", "cpm", "critical-path", "primavera"]
    requires: ClassVar[list[str]] = ["primavera"]

    default_config: ClassVar[dict[str, Any]] = {}

    ui_schema: ClassVar[dict[str, Any]] = {
        "input": {
            "type": "json",
            "placeholder": '{"action": "compute", "activities": [{"id": "A", "duration": 5, "predecessors": []}]}',
            "multiline": True,
        },
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        data = input_data if isinstance(input_data, dict) else {}
        # what the call says itself wins over the parameters beside it
        return answer({**(params or {}), **{k: v for k, v in data.items() if v is not None}})
