"""
Reasoning Engine Container
Exact variance analysis of a bill against benchmarks or drawing quantities, worked by the Store's sympy_reasoning block.

Actions:
  reason          → the analysis, under "reasoning"
  sympy_reason    → the block's own answer
  health_check    → whether the block is there
  list_actions    → this list

It does not validate sources, score credibility, forecast or keep evidence: the Store holds no block for those.
"""

from typing import Any, Dict

from app.core.universal_base import UniversalContainer

_BLOCK = "sympy_reasoning"


class ReasoningEngineContainer(UniversalContainer):
    name = "reasoning_engine"
    version = "2.0.0"
    description = "Exact variance analysis of a bill against benchmarks or drawing quantities, with recommendations, by the sympy_reasoning block"
    layer = 3
    tags = ["container", "reasoning", "variance", "construction"]
    requires = [_BLOCK]

    default_config: Dict[str, Any] = {}

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"action": "reason", "boq_data": [...], "drawing_data": {}, "historical_benchmarks": {}}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [{"name": "reasoning", "type": "json", "label": "Reasoning"}],
        },
        "quick_actions": [
            {"icon": "🧠", "label": "Compare a bill", "prompt": "Compare this bill with the benchmarks or the drawing quantities"},
        ],
    }

    async def route(self, action: str, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        action = data.get("action") or params.get("action") or action
        handlers = {
            "reason": self._reason,
            "sympy_reason": self._sympy_reason,
            "health_check": self._health_check,
            "list_actions": self._list_actions,
        }
        handler = handlers.get(action) if isinstance(action, str) else None
        if not handler:
            return {"status": "error", "error": f"Unknown reasoning action: '{action}'", "available_actions": list(handlers)}
        return await handler(data, params)

    async def _reason(self, data: Dict, params: Dict) -> Dict:
        items = data.get("boq_data")
        if not isinstance(items, list) or not items or not all(isinstance(i, dict) for i in items):
            return {"status": "error", "error": "nothing to reason about: give boq_data, a list of items, with historical_benchmarks or drawing_data"}
        worked = await self._sympy_reason(data, params)
        if worked.get("status") == "error":
            return worked
        return {"status": worked.get("status"), "reasoning": worked}

    async def _sympy_reason(self, data: Dict, params: Dict) -> Dict:
        from app.blocks import get_block
        cls = get_block(_BLOCK)
        if not cls:
            return {"status": "error", "error": f"the Store holds no block '{_BLOCK}'"}
        # "action" named what this container does; the block has none
        given, settings = ({k: v for k, v in (source or {}).items() if k != "action"} for source in (data, params))
        return await cls().process(given, settings)

    async def _health_check(self, data: Dict, params: Dict) -> Dict:
        from app.blocks import get_block
        sub = {b: ("registered" if get_block(b) else "missing") for b in self.requires}
        return {
            "status": "success",
            "container": self.name,
            "version": self.version,
            "sub_blocks": sub,
            "all_blocks_registered": all(v == "registered" for v in sub.values()),
        }

    async def _list_actions(self, data: Dict, params: Dict) -> Dict:
        return {"status": "success", "actions": {"reasoning": ["reason", "sympy_reason"], "meta": ["health_check", "list_actions"]}}
