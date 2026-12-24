"""MCP adapter — expose every Cerebrum block as a tool to MCP-aware agents.

Two ways to use this:

1. Programmatic: `MCPAdapterBlock` is a UniversalBlock — `execute({"action": "list_tools"})`
   returns the synthesized tool catalog. Useful for debugging.

2. Server: the SSE endpoint `/mcp/sse` (see `app/routers/mcp.py`) wires this same
   catalog into an `mcp.server.Server` instance and serves it over Server-Sent
   Events so Claude Desktop / Copilot / any MCP client can discover the tools.
"""

import logging
from typing import Any, Dict, Tuple

from app.core.universal_base import UniversalBlock

_log = logging.getLogger(__name__)


class MCPAdapterBlock(UniversalBlock):
    name = "mcp_adapter"
    version = "1.0.0"
    description = "Expose Cerebrum blocks to MCP-aware agents (Claude, Copilot, Kimi, ...)"
    layer = 0
    tags = ["mcp", "agents", "infrastructure", "interop"]

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "list_tools"}'},
        "output": {"type": "json", "fields": [{"name": "tools", "type": "json", "label": "Tool catalog"}]},
        "quick_actions": [
            {"icon": "🛠", "label": "List exposed tools", "prompt": '{"action": "list_tools"}'},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, dict):
            return {"status": "error", "error": f"input must be an object with an action (got {type(input_data).__name__})"}
        action = params.get("action")
        if not action and isinstance(input_data, dict):
            action = input_data.get("action")
        action = action or "list_tools"

        if action == "list_tools":
            tools, not_loaded = self._catalog()
            if not tools:
                return {"status": "error", "error": f"none of the {len(not_loaded)} registered blocks could be loaded here: there is no tool to list", "not_loaded": not_loaded}
            return {"status": "success", "tools": tools, "count": len(tools), "not_loaded": not_loaded}

        if action == "describe":
            tool = params.get("tool") or (input_data or {}).get("tool")
            tools, not_loaded = self._catalog()
            entry = {t["name"]: t for t in tools}.get(tool)
            if isinstance(tool, str) and tool in not_loaded:
                return {"status": "error", "error": f"{tool} is registered and could not be loaded here: {not_loaded[tool]}"}
            if not entry:
                return {"status": "error", "error": f"Unknown tool: {tool}"}
            return {"status": "success", "tool": entry}

        return {"status": "error", "error": f"Unknown action: {action}"}

    @classmethod
    def _build_tool_catalog(cls) -> list:
        """The tools alone, without those that could not be loaded."""
        return cls._catalog()[0]

    @staticmethod
    def _catalog() -> Tuple[list, Dict[str, str]]:
        """Synthesize an MCP-style tool description from every registered block.

        The second part names each block that could not be loaded, and why: the
        registry's own ``items()`` passes over those without a word. We deliberately import lazily to avoid circular imports at module load.
        """
        from app.blocks import BLOCK_REGISTRY  # noqa: WPS433

        tools = []
        not_loaded: Dict[str, str] = {}
        for name in list(BLOCK_REGISTRY.keys()):
            if name == "mcp_adapter":  # don't expose ourselves
                continue
            try:
                block_class = BLOCK_REGISTRY[name]
            except Exception as exc:  # noqa: BLE001 - one block that does not load hides no other
                not_loaded[name] = f"{type(exc).__name__}: {exc}"[:200]
                continue
            description = getattr(block_class, "description", "") or f"Block: {name}"
            ui = getattr(block_class, "ui_schema", {}) or {}

            # MCP wants JSON Schema; we keep `input`/`params` loose so anything
            # goes through. For blocks/containers that expose get_actions(), also
            # advertise the action names as an enum so an MCP client can discover
            # e.g. that `construction` supports auto_pipeline, procurement_*, etc.
            properties = {
                "input": {"description": "Block input — string, dict, or chain output."},
                "params": {"type": "object", "description": "Optional block-specific parameters."},
            }
            try:
                instance = block_class()
                if hasattr(instance, "get_actions"):
                    actions = sorted(instance.get_actions().keys())
                    if actions:
                        properties["action"] = {
                            "type": "string",
                            "description": f"Action to run on the {name} block",
                            "enum": actions,
                        }
            except Exception as exc:
                # non-instantiable or no actions — keep the generic schema
                _log.debug(
                    "mcp_adapter: schema enrichment failed for %r: %s", name, exc
                )

            tools.append({
                "name": name,
                "description": description,
                "inputSchema": {"type": "object", "properties": properties},
                "ui_hint": ui,
            })
        return tools, not_loaded
