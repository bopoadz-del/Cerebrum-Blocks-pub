"""Audit Block — immutable compliance logging with hash-chain integrity.

Wave 3 replacement: the previous implementation's verification paths were
gated on an optional database block and never walked the chain from the
store itself. This revision delegates to the FinanceOps-ported
``audit_chain`` implementation (append-only ledger + FULL-WALK
verify_chain that recomputes every link) while keeping the block's
public action surface (log / query / export / verify_chain / get_stats /
tamper_check) unchanged.

Donor semantics: <private-repo> backend/app/audit/service.py.
"""

from __future__ import annotations

import json
from typing import Any, Dict

from app.core.universal_base import UniversalBlock

from app.blocks.audit_chain import (
    _compute_chain_hash,
    _hash_blob,
    _ids,
    _ledger,
    _now,
)


class AuditBlock(UniversalBlock):
    name = "audit"
    version = "1.0.0"
    requires = []
    layer = 1  # Security layer
    tags = ["security", "compliance", "audit", "enterprise"]
    description = (
        "Append-only audit trail with hash-chain integrity; verify_chain "
        "full-walks every record and names each violation."
    )
    default_config = {
        "hash_algorithm": "sha256",
        "retention_days": 2555,  # 7 years
        "categories": ["auth", "data_access", "system", "admin"],
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'events', 'type': 'json', 'label': 'Audit Events'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['log', 'query', 'export', 'verify_chain', 'get_stats', 'tamper_check'], 'default': 'log'}],
        'quick_actions': [],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        action = params.get("action", data.get("action", "log"))
        tenant_id = str(params.get("tenant_id", data.get("tenant_id", "local")))
        ledger = _ledger(tenant_id)

        if action == "log":
            entry = {
                "id": f"al-{len(ledger['logs']) + 1}",
                "tenant_id": tenant_id,
                "project_id": data.get("project_id"),
                "principal_id": data.get("principal_id") or data.get("user_id"),
                "action": data.get("action_name") or data.get("event"),
                "resource_type": data.get("resource_type") or data.get("category", "system"),
                "resource_id": data.get("resource_id"),
                "status": data.get("status", "ok"),
                "details": data.get("details", {}),
                "created_at": _now(),
            }
            ledger["logs"].append(entry)
            # Put every logged action on the tamper-evident chain. Previously
            # `log` wrote only to ledger["logs"] while verify_chain walked
            # ledger["evidence"], so a logged entry sat entirely outside the
            # chain: a changed entry was never caught, and a log-only tenant
            # verified vacuously (records_walked=0, verified=True). Each log
            # now gets a linked evidence record whose payload_hash is the hash
            # of the entry, so verify_chain can re-hash the entry and detect a
            # change, a removal, or a broken link.
            payload_hash = _hash_blob(entry)
            result_hash = _hash_blob({"status": entry["status"]})
            previous = ledger["evidence"][-1] if ledger["evidence"] else None
            previous_hash = previous["chain_hash"] if previous else None
            record_id = f"ev-{next(_ids)}"
            chain_hash = _compute_chain_hash(
                record_id, previous_hash, payload_hash, result_hash, entry["created_at"]
            )
            ledger["evidence"].append(
                {
                    "id": record_id,
                    "tenant_id": tenant_id,
                    "project_id": entry["project_id"],
                    "log_id": entry["id"],
                    "payload_hash": payload_hash,
                    "result_hash": result_hash,
                    "previous_hash": previous_hash,
                    "chain_hash": chain_hash,
                    "created_at": entry["created_at"],
                }
            )
            return {"status": "success", "entry": dict(entry), "evidence_id": record_id}

        if action in ("query", "export"):
            filters = {
                "action": data.get("action_name"),
                "resource_type": data.get("category"),
            }
            out = list(ledger["logs"])
            if filters["action"]:
                out = [r for r in out if r["action"] == filters["action"]]
            if filters["resource_type"]:
                out = [r for r in out if r["resource_type"] == filters["resource_type"]]
            out = sorted(out, key=lambda r: r["created_at"], reverse=True)
            if action == "export":
                return {"status": "success", "format": "json", "events": out}
            return {
                "status": "success",
                "events": out,
                "count": len(out),
                "filters": {k: v for k, v in filters.items() if v},
            }

        if action in ("verify_chain", "tamper_check"):
            # FULL WALK over the evidence chain — a tampered record is named,
            # never silently accepted. Each log-backed record is also checked
            # against its log entry, so a changed or removed entry is caught.
            records = list(ledger["evidence"])
            logs_by_id = {e["id"]: e for e in ledger["logs"]}
            violations = []
            expected_previous = None

            for record in records:
                computed = _compute_chain_hash(
                    record["id"],
                    expected_previous,
                    record["payload_hash"],
                    record["result_hash"],
                    record["created_at"],
                )
                if record["previous_hash"] != expected_previous:
                    violations.append(
                        {"record": record["id"], "error": "previous_hash linkage broken"}
                    )
                if computed != record["chain_hash"]:
                    violations.append(
                        {"record": record["id"], "error": "chain_hash mismatch"}
                    )
                # Re-hash the backing log entry: a changed line no longer
                # matches its recorded payload_hash, and a removed line is
                # gone from the log index entirely.
                log_id = record.get("log_id")
                if log_id is not None:
                    entry = logs_by_id.get(log_id)
                    if entry is None:
                        violations.append(
                            {"record": record["id"], "error": f"log entry {log_id} removed"}
                        )
                    elif _hash_blob(entry) != record["payload_hash"]:
                        violations.append(
                            {"record": record["id"], "error": f"log entry {log_id} content changed"}
                        )
                expected_previous = record["chain_hash"]
            return {
                "status": "success",
                "verified": not violations,
                "records_walked": len(records),
                "violations": violations,
            }

        if action == "get_stats":
            return {
                "status": "success",
                "log_count": len(ledger["logs"]),
                "evidence_count": len(ledger["evidence"]),
            }

        return {"status": "error", "error": f"Unknown action: {action}"}
