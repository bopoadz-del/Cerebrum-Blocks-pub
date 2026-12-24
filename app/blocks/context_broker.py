"""Context Broker Block - Shared session state across blocks"""

from contextlib import nullcontext
from typing import Any, Dict
from app.core.kept import kept
from app.core.universal_base import UniversalBlock

import logging

logger = logging.getLogger(__name__)


class ContextBrokerBlock(UniversalBlock):
    """Centralized session management and context coordination."""

    name = "context_broker"
    version = "1.0.0"
    description = "Session state shared across blocks, kept by the memory block"
    layer = 0
    tags = ["infrastructure", "memory", "session", "core"]
    requires = ["memory"]

    default_config = {
        "default_ttl": 3600
    }
    one_call = True
    call_config_keys = ("default_ttl",)

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "get_context", "session_id": "user_123"}',
            "multiline": False
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "memory", "type": "json", "label": "Memory"},
                {"name": "context", "type": "json", "label": "Context"}
            ]
        },
        "quick_actions": [
            {"icon": "🧠", "label": "Get Context", "prompt": '{"action":"get_context","session_id":"user_123"}'},
            {"icon": "💾", "label": "Save Context", "prompt": '{"action":"set_context","session_id":"user_123","data":{}}'}
        ]
    }

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._registry = {}
        self._instance_cache = {}
        self._create_block_fn = None
        self._memory_fn = None

    def set_platform(self, registry, instance_cache, create_block_fn, memory_fn=None):
        self._registry = registry
        self._instance_cache = instance_cache
        self._create_block_fn = create_block_fn
        self._memory_fn = memory_fn

    ACTIONS = {
        "get_context": "get", "get": "get",
        "set_context": "set", "set": "set",
        "merge_context": "merge", "merge": "merge",
        "clear_context": "clear", "clear": "clear",
    }

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    @staticmethod
    def _ctx_key(session_id: str) -> str:
        return f"ctx:{session_id}:memory"

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params if isinstance(params, dict) else {}
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, dict):
            return self._refuse(
                f"input must be an object (got {type(input_data).__name__})"
            )
        fields = {**input_data, **{k: v for k, v in params.items() if v is not None}}
        action = self.ACTIONS.get(fields.get("action"))
        if action is None:
            return self._refuse(
                f"Unknown action: {fields.get('action')!r}. Valid actions: "
                + ", ".join(sorted(self.ACTIONS))
            )
        session_id = fields.get("session_id")
        if not isinstance(session_id, str) or not session_id.strip():
            return self._refuse("session_id required (a non-empty string)")
        memory = await self._get_memory_block()
        if memory is None:
            return self._refuse("Memory block not available")
        # A session is read, changed and written back: held as one, so that two callers at once both keep what they said.
        holder = getattr(memory, "_backing", memory)
        try:
            async with kept(holder) if isinstance(holder, UniversalBlock) else nullcontext(None) as in_a_file:
                if action == "get":
                    told = await self._get_context(memory, session_id)
                elif action == "set":
                    told = await self._set_context(memory, session_id, fields)
                elif action == "merge":
                    told = await self._merge_context(memory, session_id, fields)
                else:
                    told = await self._clear_context(memory, session_id)
        except RuntimeError as exc:
            return self._refuse(str(exc))
        if in_a_file is False:
            told = {**told, "kept": "in memory only: gone when this program ends or the block is made anew; name a file with DATA_DIR"}
        return told

    @staticmethod
    async def _mem(memory, payload: Dict[str, Any]) -> Dict[str, Any]:
        envelope = await memory.execute(payload)
        if not isinstance(envelope, dict) or envelope.get("status") == "error":
            said = envelope.get("result") if isinstance(envelope, dict) else None
            raise RuntimeError(f"the memory block did not take it: {said.get('error') if isinstance(said, dict) else said}")
        result = envelope.get("result", envelope)
        return result if isinstance(result, dict) else {}

    async def _load(self, memory, session_id: str) -> Dict[str, Any]:
        got = await self._mem(memory, {"action": "get", "key": self._ctx_key(session_id)})
        value = got.get("value") if got.get("hit") else None
        return dict(value) if isinstance(value, dict) else {}

    def _ttl(self, fields: Dict[str, Any]):
        ttl = fields.get("ttl", self.config.get("default_ttl", 3600))
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or ttl < 0:
            raise RuntimeError("ttl must be a non-negative number of seconds")
        return ttl

    async def _save(self, memory, session_id: str, context: Dict[str, Any], ttl) -> None:
        await self._mem(memory, {"action": "set", "key": self._ctx_key(session_id),
                                 "value": context, "ttl": ttl})

    async def _get_context(self, memory, session_id: str) -> Dict:
        mem_data = await self._load(memory, session_id)
        return {
            "status": "success",
            "session_id": session_id,
            "memory": mem_data,
            "context": {"session_id": session_id, "memory": mem_data},
        }

    async def _set_context(self, memory, session_id: str, fields: Dict) -> Dict:
        key = fields.get("key")
        if not isinstance(key, str) or not key:
            return self._refuse("key required (a non-empty string)")
        if "value" not in fields:
            return self._refuse("value required")
        ttl = self._ttl(fields)
        context = await self._load(memory, session_id)
        context[key] = fields["value"]
        await self._save(memory, session_id, context, ttl)
        return {"status": "success", "stored": True, "session_id": session_id,
                "key": key, "memory": context}

    async def _merge_context(self, memory, session_id: str, fields: Dict) -> Dict:
        updates = fields.get("updates")
        if not isinstance(updates, dict):
            return self._refuse("updates required (an object of key/value pairs)")
        ttl = self._ttl(fields)
        context = await self._load(memory, session_id)
        context.update(updates)
        await self._save(memory, session_id, context, ttl)
        return {"status": "success", "merged": True, "session_id": session_id,
                "memory": context}

    async def _clear_context(self, memory, session_id: str) -> Dict:
        result = await self._mem(memory, {"action": "delete", "key": self._ctx_key(session_id)})
        return {"status": "success", "cleared": bool(result.get("deleted")),
                "session_id": session_id, "memory": {}}

    async def _get_memory_block(self):
        memory = self.get_dep("memory")
        if memory:
            return memory
        if self._memory_fn:
            try:
                return self._memory_fn()
            except Exception as e:
                logger.warning("context_broker: platform memory unavailable, resolving the "
                               "memory block instead: %s: %s", type(e).__name__, e)
        return self.resolve_block("memory")
