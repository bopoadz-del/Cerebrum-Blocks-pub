"""Heal Approval — TTL'd one-time approval, ported from <private-repo>
``resident_engineer/heal/approval.py``.

SQLAlchemy is not ported; the shared base keeps the approvals in one file
(``store_path`` or DATA_DIR), so an approval is known to the next call and is
consumed once across processes: SHA-256 digest over (tenant, action,
principal), one-hour TTL, consume-once (replay refused), expired refused.
"""
from __future__ import annotations

import hashlib
import math
import time
import uuid
from typing import Any, Dict, Tuple

from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "heal_approval", "status": status, "result": result, "error": error, "detail": detail}


_APPROVAL_TTL_S = 3600


#: Who asks, for which customer, for what.
_NAMES = ("tenant_id", "principal_id", "action_id")


def heal_approval_digest(*, tenant_id: str, action_id: str, principal_id: str) -> str:
    # A colon inside a name is marked, so that a:b with c is not a with b:c.
    payload = ":".join(name.replace("\\", "\\\\").replace(":", "\\:") for name in (tenant_id, action_id, principal_id))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


class HealApprovalBlock(UniversalBlock):
    """Resident-engineer heal approvals: TTL'd, one-time, digest-validated."""

    name = "heal_approval"
    version = "1.0.0"
    description = (
        "TTL'd one-time heal approval ported from <private-repo> resident_engineer/"
        "heal/approval.py: SHA-256 digest over (tenant, action, principal), one-hour "
        "TTL, consume-once with replay refusal. Approvals are kept in one file "
        "(store_path or DATA_DIR); without either in memory only, and the answer says so."
    )
    layer = 3
    tags = ["governance", "approval", "steward", "resident-engineer"]
    requires = []

    #: The longest an approval lives. The product may say another beside the input; a request may only ask for less.
    default_config = {"ttl_seconds": _APPROVAL_TTL_S}
    call_config_keys = ("ttl_seconds",)
    keeps = ("_approvals",)
    one_call = True

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "create", "tenant_id": "t1", "principal_id": "u1", "action_id": "heal-x"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._approvals: Dict[str, Dict[str, Any]] = {}

    @only_what_is_said
    async def process(self, input_data, params=None):
        payload = {**(params or {}), **input_data}
        action = str(payload.get("action", "create")).lower()
        try:
            if action == "create":
                return self._create(payload)
            if action == "consume":
                return self._consume(payload)
            if action == "digest":
                names, wrong = self._names(payload)
                return _envelope("error", error=wrong) if wrong else _envelope("ok", {"digest": heal_approval_digest(**names)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["create", "consume", "digest"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        told = (await super().execute(input_data, params))["result"]
        if "block_id" not in told:  # the shared base refused the call
            return _envelope("error", error=told.get("error"))
        if "kept" in told:
            told["result"] = {**(told["result"] or {}), "kept": told.pop("kept")}
        return told

    @staticmethod
    def _names(payload: Dict[str, Any]) -> Tuple[Dict[str, str], str]:
        """The three names as text, or what is wrong with them. A number is a name, a list or a yes is none."""
        if any(isinstance(payload.get(n), bool) or not isinstance(payload.get(n), (str, int)) for n in _NAMES):
            return {}, "tenant_id, principal_id and action_id are required, each as a text"
        return {n: str(payload[n]) for n in _NAMES}, ""

    def _create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        names, wrong = self._names(payload)
        if wrong:
            return _envelope("error", error=wrong)
        longest = self.config.get("ttl_seconds")
        ttl = payload.get("ttl_seconds", longest)
        if isinstance(ttl, bool) or not isinstance(ttl, (int, float)) or not math.isfinite(ttl):
            return _envelope("error", error="ttl_seconds must be a number of seconds")
        if ttl <= 0:
            return _envelope("error", error="ttl_seconds must be above 0: an approval that is over when it is given is none")
        if ttl > longest:
            return _envelope("refused", error=f"ttl_seconds {ttl} is more than the {longest} seconds the product allows")
        approval_id = str(uuid.uuid4())
        record = {
            "approval_id": approval_id,
            **names,
            "digest": heal_approval_digest(**names),
            "expires_at": time.time() + ttl,
            "consumed": False,
        }
        self._approvals[approval_id] = record
        return _envelope("ok", {"approval": record})

    def _consume(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        approval_id = str(payload.get("approval_id", ""))
        record = self._approvals.get(approval_id)
        if record is None:
            return _envelope("refused", error="approval not found", detail={"approval_id": approval_id})
        if record["consumed"]:
            return _envelope("refused", error="approval already consumed (replay refused)", detail={"approval_id": approval_id})
        if time.time() > record["expires_at"]:
            return _envelope("refused", error="approval expired", detail={"approval_id": approval_id, "expires_at": record["expires_at"]})
        for field in _NAMES:
            if str(payload.get(field, "")) != record[field]:
                return _envelope("refused", error=f"approval {field} mismatch", detail={"approval_id": approval_id})
        record["consumed"] = True
        record["consumed_at"] = time.time()
        return _envelope("ok", {"approval": record, "consumed": True})
