"""Agent State Sync — vector-clock deltas with conflict archiving, ported
from <private-repo> ``agent/memory.py`` (MemoryDelta / SyncConflict schema).

SQLite is not ported. The store block ports the sync SEMANTICS: deltas
carry (key, origin, vector_clock, operation); a delta applies when its
clock dominates the stored one; incomparable clocks on the same key are
archived as conflicts, never silently dropped.
"""
from __future__ import annotations

import time
from typing import Any, Dict, List

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "agent_state_sync", "status": status, "result": result, "error": error, "detail": detail}


def _dominates(a: Dict[str, int], b: Dict[str, int]) -> bool:
    """a dominates b iff a >= b on every origin and > on at least one."""
    origins = set(a) | set(b)
    strictly = False
    for o in origins:
        if a.get(o, 0) < b.get(o, 0):
            return False
        if a.get(o, 0) > b.get(o, 0):
            strictly = True
    return strictly


class AgentStateSyncBlock(UniversalBlock):
    """Vector-clock state sync with conflict archive."""

    name = "agent_state_sync"
    version = "1.0.0"
    description = (
        "Agent state sync ported from <private-repo> agent/memory.py: deltas carry "
        "(key, origin, vector_clock, operation); a delta applies when its clock "
        "dominates the stored one; incomparable clocks on the same key are "
        "archived as conflicts, never silently dropped; an older one is counted as "
        "stale. The state is kept in one file under DATA_DIR."
    )
    layer = 3
    tags = ["agent", "state-sync", "vector-clock", "<private-repo>"]
    requires = []

    default_config = {}
    keeps = ("_state", "_conflicts")

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "apply", "deltas": [{"key": "k", "value": "v", "origin": "a1", "vector_clock": {"a1": 1}, "operation": "put"}]}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._state: Dict[str, Dict[str, Any]] = {}
        self._conflicts: List[Dict[str, Any]] = []

    async def process(self, input_data, params=None):
        if input_data is not None and not isinstance(input_data, dict) or input_data is None and not params:
            return _envelope(
                "error",
                error=f"input must be an object (got {type(input_data).__name__})",
            )
        payload = one_call(input_data, params)
        action = str(payload.get("action", "apply")).lower()
        try:
            if action == "apply":
                deltas = payload.get("deltas")
                if not isinstance(deltas, list) or not deltas:
                    return _envelope("error", error="apply requires a non-empty 'deltas' list")
                return self._apply(deltas)
            if action == "get":
                key = str(payload.get("key", ""))
                if not key.strip():
                    return _envelope("error", error="get requires a non-empty 'key'")
                return _envelope("ok", {"value": self._state.get(key)})
            if action == "conflicts":
                return _envelope("ok", {"conflicts": list(self._conflicts), "count": len(self._conflicts)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["apply", "get", "conflicts"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        """This block's own envelope, with the shared base, and what it keeps, around the call."""
        answer = (await super().execute(input_data, params))["result"]
        if isinstance(answer, dict) and "block_id" in answer:
            note = answer.pop("kept", None)
            if note and isinstance(answer.get("result"), dict):
                answer["result"] = {**answer["result"], "kept": note}
            return answer
        why = answer if isinstance(answer, dict) else {}
        return _envelope("error", error=str(why.get("error") or "the call failed"), detail={"kind": why.get("error_kind")})

    def _apply(self, deltas: List[Dict[str, Any]]) -> Dict[str, Any]:
        # All of them are looked at first: a call that is refused has changed nothing.
        read = []
        for n, delta in enumerate(deltas, 1):
            if not isinstance(delta, dict) or not str(delta.get("key") or "") or not isinstance(delta.get("vector_clock"), dict) or not delta["vector_clock"]:
                return _envelope("error", error=f"each delta requires key and vector_clock; delta {n} does not have them")
            if "value" not in delta and delta.get("operation", "put") != "delete":
                other = sorted(str(k) for k in delta if k not in ("key", "origin", "vector_clock", "operation"))
                return _envelope("error", error=f"delta {n} puts {delta['key']} and says no value" + (f"; {', '.join(other)} is no field of a delta" if other else "")
                                 + ". To take it away say operation delete; nothing was changed")
            read.append((delta, str(delta["key"]), {str(k): int(v) for k, v in delta["vector_clock"].items()}))
        applied, conflicted, stale, known = 0, 0, 0, 0
        for delta, key, clock in read:
            current = self._state.get(key)
            if current is None:
                self._state[key] = {"key": key, "value": delta.get("value"), "origin": delta.get("origin"), "vector_clock": clock, "operation": delta.get("operation", "put"), "timestamp": time.time()}
                applied += 1
                continue
            if _dominates(clock, current["vector_clock"]):
                self._state[key] = {"key": key, "value": delta.get("value"), "origin": delta.get("origin"), "vector_clock": clock, "operation": delta.get("operation", "put"), "timestamp": time.time()}
                applied += 1
            elif _dominates(current["vector_clock"], clock):
                stale += 1  # an older write; the newer value stays
            elif clock == current["vector_clock"] and delta.get("value") == current.get("value") and delta.get("operation", "put") == current.get("operation", "put"):
                known += 1  # the same delta sent again
            else:
                # Incomparable clocks: archive, never silently drop.
                self._conflicts.append({
                    "key": key,
                    "incoming": {"origin": delta.get("origin"), "vector_clock": clock, "operation": delta.get("operation", "put"), "value": delta.get("value")},
                    "stored": {"origin": current.get("origin"), "vector_clock": current.get("vector_clock"), "operation": current.get("operation", "put"), "value": current.get("value")},
                    "archived_at": time.time(),
                })
                conflicted += 1
        return _envelope("ok", {"applied": applied, "conflicted": conflicted, "stale": stale, "already_there": known})
