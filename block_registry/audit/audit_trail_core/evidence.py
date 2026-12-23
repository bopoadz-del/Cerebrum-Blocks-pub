"""Evidence of what an action was given and gave back, as hashes, and a log beside it: the actions of the audit_chain
block, on the same chain as every other entry."""

from __future__ import annotations

import hashlib
from typing import Any

from .answers import VERIFY, WHO
from .call import CUSTOMER, Act
from .entry import NOW, Refused, as_json
from .trail import EVIDENCE, LOG, Trail


def hash_of(blob: Any, what: str = "the payload") -> str:
    return hashlib.sha256(as_json(blob, what).encode("utf-8")).hexdigest()


def _evidence(entry: dict[str, Any]) -> dict[str, Any]:
    said = entry["details"] if isinstance(entry["details"], dict) else {}
    return {
        "id": entry["id"], "tenant_id": entry["tenant_id"], "project_id": entry["project_id"],
        "action_execution_id": entry["resource_id"], "action_type": entry["action"], "principal_id": entry["principal_id"],
        "payload_hash": said.get("payload_hash"), "result_hash": said.get("result_hash"),
        "previous_hash": entry["previous_hash"] or None, "chain_hash": entry["hash"],
        "happened_at": entry["happened_at"], "created_at": entry["created_at"],
    }


def _record_evidence(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    missing = [name for name in ("action_execution_id", "action_type", "principal_id") if not data.get(name)]
    if missing:
        raise Refused(f"missing: {', '.join(missing)}")
    given = [name for name in ("payload", "result") if data.get(name) is not None]
    if not given:
        raise Refused("missing: payload or result; without either there is nothing to keep evidence of")
    # one that was not given has no hash: the hash of an empty object would say that it was given, and empty
    hashes = {f"{name}_hash": hash_of(data[name], name) for name in given}
    entry = trail.record(tenant_id, data["principal_id"], data["action_type"], data.get("when", NOW), kind=EVIDENCE,
                         resource_type="action_execution", resource_id=data["action_execution_id"],
                         project_id=data.get("project_id"), details=hashes)
    return {"record": _evidence(entry), "saved_in": entry["saved_in"]}


def _log_action(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    entry = trail.record(tenant_id, data.get("principal_id"), data.get("action_name"), data.get("when", NOW), kind=LOG,
                         resource_type=data.get("resource_type"), resource_id=data.get("resource_id"),
                         project_id=data.get("project_id"), status=data.get("status", "ok"), details=data.get("details"))
    return {"entry": entry, "saved_in": entry["saved_in"]}


def _list_evidence(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    found = trail.read(tenant_id, kind=EVIDENCE, action=data.get("action_type"), project_id=data.get("project_id"), limit=None)
    return {"evidence": [_evidence(entry) for entry in reversed(found["events"])]}


def _list_logs(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    return {"logs": trail.read(tenant_id, kind=LOG, action=data.get("action_name"), resource_type=data.get("resource_type"), limit=None)["events"]}


#: The first one is done when none is named.
EVIDENCE_ACTIONS: dict[str, Act] = {
    "record_evidence": Act(_record_evidence, (CUSTOMER, *WHO, "action_execution_id", "action_type", "payload", "result", "when", "project_id"), WHO),
    "log_action": Act(_log_action, (CUSTOMER, *WHO, "action_name", "when", "resource_type", "resource_id", "project_id", "status", "details"), WHO),
    "list_evidence": Act(_list_evidence, (CUSTOMER, "action_type", "project_id")),
    "list_logs": Act(_list_logs, (CUSTOMER, "action_name", "resource_type")),
    "verify_chain": VERIFY,
}
