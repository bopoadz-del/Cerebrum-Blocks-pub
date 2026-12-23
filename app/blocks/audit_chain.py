"""Audit chain for the Store: evidence of what an action was given and gave back, as hashes, and a log beside it.

The chain is the audit block's (block_registry/audit/audit_trail_core), one for each customer, in the same database:
the entries of both blocks stand on it and either block's verify_chain walks all of them.
"""

from __future__ import annotations

import hashlib
from typing import Any

from app.blocks.audit import TrailBlock
from block_registry.audit.audit_trail_core import (
    EVIDENCE,
    LOG,
    NOW,
    Refused,
    Trail,
    as_json,
)


def _hash_blob(blob: Any, what: str = "the payload") -> str:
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
    hashes = {f"{name}_hash": _hash_blob(data.get(name, {}), name) for name in ("payload", "result")}
    entry = trail.record(tenant_id, data["principal_id"], data["action_type"], data.get("when", NOW), kind=EVIDENCE,
                         resource_type="action_execution", resource_id=data["action_execution_id"],
                         project_id=data.get("project_id"), details=hashes)
    return {"record": _evidence(entry), "saved_in": entry["saved_in"]}


def _log_action(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    named = data.get("action_name", None if data.get("action") == "log_action" else data.get("action"))
    entry = trail.record(tenant_id, data.get("principal_id"), named, data.get("when", NOW), kind=LOG,
                         resource_type=data.get("resource_type"), resource_id=data.get("resource_id"),
                         project_id=data.get("project_id"), status=data.get("status", "ok"), details=data.get("details"))
    return {"entry": entry, "saved_in": entry["saved_in"]}


def _list_evidence(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    found = trail.read(tenant_id, kind=EVIDENCE, action=data.get("action_type"), project_id=data.get("project_id"), limit=None)
    return {"evidence": [_evidence(entry) for entry in reversed(found["events"])]}


def _list_logs(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    named = data.get("action_name", None if data.get("action") == "list_logs" else data.get("action"))
    return {"logs": trail.read(tenant_id, kind=LOG, action=named, resource_type=data.get("resource_type"), limit=None)["events"]}


def _verify_chain(trail: Trail, tenant_id: Any, data: dict[str, Any]) -> dict[str, Any]:
    # the whole chain, always: the links between one project's records run through the others'
    return trail.verify(tenant_id, data.get("known"))


class AuditChainBlock(TrailBlock):
    name = "audit_chain"
    version = "2.0.0"
    description = (
        "Tamper-evident evidence chain: every record links to its predecessor, and verify_chain walks the whole "
        "chain and names each violation. Saved in a database, one chain for each customer."
    )
    layer = 1
    tags = ["security", "audit", "evidence", "enterprise"]
    requires = []
    first_action = "record_evidence"
    actions = {
        "record_evidence": _record_evidence, "log_action": _log_action, "list_evidence": _list_evidence,
        "list_logs": _list_logs, "verify_chain": _verify_chain,
    }
