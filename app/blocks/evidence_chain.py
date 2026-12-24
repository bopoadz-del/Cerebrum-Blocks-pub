"""Evidence Chain — tamper-evident SHA-256 hash chain with a full-walk
verifier, ported from <private-repo> ``audit/service.py``.

The donor computed per-record chain hashes but never walked the chain;
the plan required adding the missing full walk. This block does both:
``record`` appends a chain-linked evidence record, ``verify`` walks the
ENTIRE chain and refuses on the first broken link, ``get_latest`` reads
the head. The chain is kept in one file under DATA_DIR.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Any, Dict, List, Optional

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock


def _envelope(status: str, result: Any = None, error: str = None, detail: Any = None) -> Dict[str, Any]:
    return {"block_id": "evidence_chain", "status": status, "result": result, "error": error, "detail": detail}


def _hash_blob(blob: Any) -> str:
    return hashlib.sha256(json.dumps(blob, sort_keys=True, default=str).encode("utf-8")).hexdigest()


def _compute_chain_hash(record: Dict[str, Any]) -> str:
    """Over everything the record says, so that no part of it can be changed unseen."""
    return _hash_blob({name: value for name, value in record.items() if name != "chain_hash"})


class EvidenceChainBlock(UniversalBlock):
    """Tamper-evident evidence chain with a full-walk verifier."""

    name = "evidence_chain"
    version = "1.0.0"
    description = (
        "Tamper-evident SHA-256 evidence chain ported from <private-repo> "
        "audit/service.py with the missing full-walk verifier added: record, "
        "verify (walks every link), get_latest. The chain is kept in one file under "
        "DATA_DIR. verify finds a changed or missing record inside the chain; that the end "
        "was cut off it finds only when the caller says how many records there should be "
        "(expected_count) or which hash was the last (expected_head)."
    )
    layer = 3
    tags = ["audit", "evidence", "hash-chain", "governance", "finance_ops"]
    requires = []

    default_config = {}
    keeps = ("_chain",)

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "record", "tenant_id": "t1", "action_type": "journal_post", "principal_id": "u1", "payload": {}, "result": {}}', "multiline": True},
        "output": {"type": "json", "fields": [
            {"name": "status", "type": "string", "label": "Status"},
            {"name": "result", "type": "json", "label": "Result"},
            {"name": "error", "type": "string", "label": "Error"},
        ]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._chain: List[Dict[str, Any]] = []

    async def process(self, input_data: Any, params: Dict = None) -> Dict[str, Any]:
        payload = one_call(input_data, params)
        action = str(payload.get("action", "record")).lower()
        try:
            if action == "record":
                return self._record(payload)
            if action == "verify":
                return self._verify_chain(payload)
            if action == "get_latest":
                tenant = payload.get("tenant_id")
                own = [r for r in self._chain if tenant is None or r["tenant_id"] == str(tenant)]
                return _envelope("ok", {"record": own[-1] if own else None, "count": len(own)})
            return _envelope(
                "error", error=f"unknown action: {action}",
                detail={"known": ["record", "verify", "get_latest"]},
            )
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

    # -- internals ---------------------------------------------------------

    def _record(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        named = {name: payload.get(name) for name in ("tenant_id", "action_type", "principal_id")}
        if any(value is None or (isinstance(value, str) and not value.strip()) for value in named.values()):
            return _envelope("error", error="tenant_id, action_type and principal_id are required")
        wrong = [name for name, value in named.items() if isinstance(value, bool) or not isinstance(value, (str, int))]
        if wrong:
            return _envelope("error", error=f"{wrong[0]} must be a text or a whole number; nothing was recorded")
        tenant_id, action_type, principal_id = (str(value) for value in named.values())
        payload_blob = payload.get("payload", {})
        result_blob = payload.get("result", {})
        created_at_iso = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime())
        record_id = f"ev-{len(self._chain) + 1}-{int(time.time() * 1000)}"
        previous_hash = self._chain[-1]["chain_hash"] if self._chain else None
        record = {
            "id": record_id,
            "tenant_id": tenant_id,
            "action_type": action_type,
            "principal_id": principal_id,
            "payload_hash": _hash_blob(payload_blob),
            "result_hash": _hash_blob(result_blob),
            "previous_hash": previous_hash,
            "created_at": created_at_iso,
        }
        record["chain_hash"] = _compute_chain_hash(record)
        self._chain.append(record)
        return _envelope("ok", {"record": record})

    def _verify_chain(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """Full walk: recompute every link; refuse at the first broken one."""
        if not self._chain:
            return _envelope("refused", error="there is no record to verify: an empty chain is not an intact one", detail={"walked": 0})
        for i, record in enumerate(self._chain):
            expected_previous = self._chain[i - 1]["chain_hash"] if i > 0 else None
            if record.get("previous_hash") != expected_previous:
                return _envelope(
                    "refused",
                    error=f"integrity verification failed: chain broken at {record['id']}",
                    detail={"id": record["id"], "chain_broken": True, "walked": i},
                )
            if _compute_chain_hash(record) != record["chain_hash"]:
                return _envelope(
                    "refused",
                    error=f"integrity verification failed: tampered record {record['id']}",
                    detail={"id": record["id"], "chain_broken": True, "walked": i},
                )
        count, head = len(self._chain), self._chain[-1]["chain_hash"]
        for name, there in (("expected_count", count), ("expected_head", head)):
            if payload.get(name) is not None and payload[name] != there:
                return _envelope(
                    "refused",
                    error=f"integrity verification failed: {name} is {payload[name]}, the chain has {there}",
                    detail={"chain_broken": True, "walked": count},
                )
        return _envelope("ok", {"intact": True, "walked": count, "head": head})
