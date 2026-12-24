"""Governance gate: nothing passes without an approval that somebody else gave.

A request for (tenant, action_type, target_id) is pending until enough people have approved it, or one has rejected it with a
reason. Nobody decides on a request of their own. Only a pending request can change; what became of it stays in the list. Once a
request is decided, used or out of time a new one may follow, and the newest one decides: after a new request the gate is shut
until that one is approved, also where an older one had been.

``require_approved`` is the gate. Anything but an approved request in time is refused. An approval that was asked for as
``single_use`` is used up by the call that passes; of two calls at once one passes. Where the action then fails, a new approval
is needed.

How many must approve, how long it holds and whether it is used up are the product's terms (beside the input, or in the config
under the same names), or the request's where the product sets none. Without them one approval is enough, it has no end and it
stays, as before.

Requests and approvals are kept in a file under DATA_DIR.
"""
from __future__ import annotations

import copy
import json
import math
import time
import unicodedata
from typing import Any, Dict, List, Optional

from app.core.own_envelope import own_envelope
from app.core.product_says import number, terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


#: What the product may set for every request, beside the input or in the config.
TERMS = ("required_approvers", "expires_in_seconds", "single_use")
STATES = ("pending", "approved", "rejected", "expired", "used")
#: Everything a kept request may lack because it was made before these were asked.
_BEFORE = {"required_approvers": 1, "expires_at": None, "single_use": False}


def _now() -> float:
    return time.time()


def _envelope(status: str, result: Any = None, error: str = None, detail: Any = None) -> Dict[str, Any]:
    return {"block_id": "governance_gate", "status": status, "result": result, "error": error, "detail": detail}


class GovernanceGateBlock(UniversalBlock):
    """Fail-closed approval gate: no approved request -> refused."""

    name = "governance_gate"
    version = "1.0.0"
    description = (
        "Fail-closed approval gate: an action passes only when the newest request for (tenant, action_type, target_id) is approved by "
        "somebody other than who asked for it, and is still in time. A request can need several approvers, end after a time, count for one "
        "use, and be rejected with a reason; only a pending one can change, a new one may follow it, and all of them stay listed. Kept in a "
        "file under DATA_DIR. Who asks and who decides is as the call says it: the program names both beside the input, from its own "
        "sign-in. It does not know who may approve what: anybody but the requester can."
    )
    layer = 3
    tags = ["governance", "approval", "fail-closed", "finance_ops"]
    requires = []

    default_config = {}
    keeps = ("_requests",)
    one_call = True
    ACTIONS = ("create_request", "approve", "reject", "require_approved", "list_requests")

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "require_approved", "tenant_id": "t1", "action_type": "budget_lock", "target_id": "b1"}', "multiline": True},
        "output": {"type": "json", "fields": [
            {"name": "status", "type": "string", "label": "Status"},
            {"name": "result", "type": "json", "label": "Result"},
            {"name": "error", "type": "string", "label": "Error"},
        ]},
        "input_fields": [
            {"name": "action_type", "type": "string", "label": "What is to be done, in the product's own word (budget_lock, file_release)",
             "required_for": ["create_request", "approve", "reject", "require_approved"]},
            {"name": "target_id", "type": "string", "label": "What it is to be done to",
             "required_for": ["create_request", "approve", "reject", "require_approved"]},
            {"name": "requester_id", "type": "string", "label": "Who asks; the program says it from its sign-in", "required_for": ["create_request"]},
            {"name": "approver_id", "type": "string", "label": "Who approves or rejects; the program says it from its sign-in, and it is never the requester",
             "required_for": ["approve", "reject"]},
            {"name": "reason", "type": "string", "label": "Why it is rejected; kept with the request", "required_for": ["reject"]},
            {"name": "request_id", "type": "string", "label": "The request that was looked at; when a newer one stands in its place the call is refused",
             "actions": ["approve", "reject"]},
            {"name": "details", "type": "json", "label": "What the approver is to see, kept with the request", "actions": ["create_request"]},
            {"name": "required_approvers", "type": "number",
             "label": "How many different people must approve; one when nothing is said. At the gate: how many the approval must hold",
             "actions": ["create_request", "require_approved"]},
            {"name": "expires_in_seconds", "type": "number", "label": "How long after the request it, and its approval, holds; without it, no end",
             "actions": ["create_request"]},
            {"name": "single_use", "type": "boolean", "label": "True: the approval is used up by the first call that passes the gate",
             "actions": ["create_request"]},
            {"name": "status", "type": "string", "label": "Only requests in this state", "options": list(STATES), "actions": ["list_requests"]},
        ],
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._requests: Dict[str, Dict[str, Any]] = {}

    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict[str, Any]:
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(payload.get("action", "require_approved")).lower()
        does = {
            "create_request": self._create,
            "approve": self._approve,
            "reject": self._reject,
            "require_approved": self._require,
            "list_requests": self._list,
        }.get(action)
        if does is None:
            return _envelope("error", error=f"unknown action: {action}", detail={"known": list(self.ACTIONS)})
        try:
            self._end_those_out_of_time()
            for name in TERMS:
                payload = {**payload, **terms(payload, None, self.config, (name,))}
            return does(payload)
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data: Any, params: Dict = None) -> Dict[str, Any]:
        return own_envelope(await super().execute(input_data, params), "governance_gate")

    # -- what a call says --------------------------------------------------

    @staticmethod
    def _word(payload: Dict[str, Any], *names: str) -> List[str]:
        """Each named field as text. All of them are needed, and those not said are named together."""
        missing = [name for name in names if payload.get(name) is None]
        if missing:
            raise ValueError(f"{', '.join(missing)} {'is' if len(missing) == 1 else 'are'} required")
        for name in names:
            if isinstance(payload[name], bool) or not isinstance(payload[name], (str, int, float)):
                raise ValueError(f"{name} must be a text, not {type(payload[name]).__name__}")
        return [str(payload[name]) for name in names]

    @staticmethod
    def _person(name: str) -> str:
        """Who somebody is, however the name is written: a space more, a capital or another form of a letter is no second person."""
        return " ".join(unicodedata.normalize("NFKC", name).casefold().split())

    @staticmethod
    def _approvers(value: Any) -> int:
        many = number(value, "required_approvers")
        if many != many.to_integral_value() or many < 1:
            raise ValueError(f"required_approvers must be a whole number from 1, not {str(value)[:40]}")
        return int(many)

    # -- the requests ------------------------------------------------------

    @staticmethod
    def _key(*parts: Any) -> str:
        return json.dumps(parts, ensure_ascii=False)

    def _all_of(self, tenant_id: str, action_type: str, target_id: str) -> List[Dict[str, Any]]:
        """Every request for this action on this target, the oldest first."""
        return [r for r in self._requests.values() if (r["tenant_id"], r["action_type"], r["target_id"]) == (tenant_id, action_type, target_id)]

    def _end_those_out_of_time(self) -> None:
        now = _now()
        for record in self._requests.values():
            until = record.get("expires_at")
            if until is not None and now >= until and record["status"] in ("pending", "approved"):
                record.update(status="expired", was=record["status"])

    @staticmethod
    def _shown(record: Dict[str, Any]) -> Dict[str, Any]:
        return copy.deepcopy({**_BEFORE, "approvals": [], **record})

    def _create(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        tenant_id, action_type, target_id, requester = self._word(payload, "tenant_id", "action_type", "target_id", "requester_id")
        needed = 1 if payload.get("required_approvers") is None else self._approvers(payload["required_approvers"])
        single_use = payload.get("single_use", False)
        if not isinstance(single_use, bool):
            raise ValueError("single_use must be true or false")
        now, until = _now(), None
        if payload.get("expires_in_seconds") is not None:
            holds = number(payload["expires_in_seconds"], "expires_in_seconds")
            if holds <= 0:
                raise ValueError("expires_in_seconds must be more than 0")
            until = now + float(holds)
            if not math.isfinite(until):
                raise ValueError("expires_in_seconds is too long to be a time")
        earlier = self._all_of(tenant_id, action_type, target_id)
        before: Optional[Dict[str, Any]] = earlier[-1] if earlier else None
        if before is not None and before["status"] == "pending":
            return _envelope("error", error="an approval request already exists for this action/target and is pending", detail={"request_id": before["id"]})
        # the first one keeps the id it always had; the ones after it are numbered
        key = self._key(tenant_id, action_type, target_id, *([len(earlier) + 1] if earlier else []))
        record = {
            "id": key,
            "tenant_id": tenant_id,
            "action_type": action_type,
            "target_id": target_id,
            "requester_id": requester,
            "status": "pending",
            "created_at": now,
            "expires_at": until,
            "required_approvers": needed,
            "single_use": single_use,
            "approvals": [],
            **({"details": payload["details"]} if payload.get("details") is not None else {}),
        }
        self._requests[key] = record
        follows = {"follows": {"request_id": before["id"], "status": before["status"]}} if before is not None else {}
        return _envelope("ok", {"request": self._shown(record), **follows})

    def _to_decide(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """The newest request, if it can still change and is not the caller's own; else a refusal to hand back."""
        if payload.get("approver_id") is None:
            raise ValueError("approver_id is required")
        tenant_id, action_type, target_id, approver = self._word(payload, "tenant_id", "action_type", "target_id", "approver_id")
        found = self._all_of(tenant_id, action_type, target_id)
        if not found:
            raise ValueError("no approval request exists for this action/target")
        record = found[-1]
        if payload.get("request_id") is not None and payload["request_id"] != record["id"]:
            raise ValueError(f"request_id is not the newest request for this action/target; that one is {record['id']}")
        if record["status"] != "pending":
            raise ValueError(f"the request is {record['status']}; only a pending one can change. A new request may follow it")
        if self._person(record["requester_id"]) == self._person(approver):
            raise ValueError("self-approval is refused: nobody decides on a request of their own")
        return record

    def _approve(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        record = self._to_decide(payload)
        approver, now = str(payload["approver_id"]), _now()
        approvals = record.setdefault("approvals", [])
        if any(self._person(a["by"]) == self._person(approver) for a in approvals):
            raise ValueError(f"{approver} has approved this request already; {self._still_needed(record)} more must, each somebody else")
        approvals.append({"by": approver, "at": now})
        left = self._still_needed(record)
        if left == 0:
            record.update(status="approved", approved_by=approver, approved_at=now)
        return _envelope("ok", {"request": self._shown(record), "still_needed": left})

    @staticmethod
    def _still_needed(record: Dict[str, Any]) -> int:
        return max(0, record.get("required_approvers", 1) - len(record.get("approvals", [])))

    def _reject(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        record = self._to_decide(payload)
        if not isinstance(payload.get("reason"), str):
            raise ValueError("reason is required: why the request is rejected, in words")
        record.update(status="rejected", rejected_by=str(payload["approver_id"]), rejected_at=_now(), reason=payload["reason"].strip())
        return _envelope("ok", {"request": self._shown(record)})

    # -- the gate ----------------------------------------------------------

    def _require(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        found = self._all_of(*self._word(payload, "tenant_id", "action_type", "target_id"))
        needed = None if payload.get("required_approvers") is None else self._approvers(payload["required_approvers"])
        if not found:
            # Fail-closed: no request -> refused.
            return _envelope("refused", error="action requires an approved request", detail={"reason": "no_request"})
        record = found[-1]
        if record["status"] != "approved":
            why = {"why": record["reason"]} if record["status"] == "rejected" else {}
            return _envelope("refused", error="action requires an approved request", detail={"request_id": record["id"], "status": record["status"], **why})
        # an approval from before several could be asked holds the one that is in approved_by
        given = len(record.get("approvals") or [record["approved_by"]])
        if needed is not None and given < needed:
            return _envelope("refused", error=f"action requires {needed} approvers; the request holds {given}", detail={"request_id": record["id"], "status": "approved"})
        if record.get("single_use"):
            record.update(status="used", used_at=_now())
        return _envelope("ok", {"approved": True, "request": self._shown(record)})

    def _list(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        only = {"tenant_id": self._word(payload, "tenant_id")[0]}
        only.update({name: self._word(payload, name)[0] for name in ("action_type", "target_id", "status") if payload.get(name) is not None})
        if only.get("status", "pending") not in STATES:
            raise ValueError(f"status must be one of {', '.join(STATES)}")
        return _envelope("ok", {"requests": [self._shown(r) for r in self._requests.values() if all(r[name] == said for name, said in only.items())]})
