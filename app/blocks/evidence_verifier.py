"""Estate block: evidence_verifier.

SHA-256 tamper evidence, modeled on the universal-kernel audit_evidence and
provenance_verification blocks but stdlib-only and self-contained.

- ``store`` (default action): hash content, keep a chained integrity record
  (digest, size, timestamp, previous-hash linkage). The shared base keeps the
  records in one file (``store_path`` or DATA_DIR), so a later call, another
  process and a restart know them; without either, in memory only.
- ``verify``: recompute the digest over the stored content (and over any
  caller-supplied content) and fail with ``status == "error"`` on tampering,
  a changed record, a broken hash chain, or an unknown record id.
- ``list``: enumerate stored integrity records (without raw content).

The result envelope keeps the consumer contract:
``{"block_id": "evidence_verifier", "status": "ok"|"error", "result": ...}``
with ``error``/``detail`` added on failure.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any, Dict, List

from app.core.kept import place
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

BLOCK_ID = "evidence_verifier"
ZERO_HASH = "0" * 64

# The integrity store of a program that names no file: record id -> record, one
# for all blocks it makes. Where a file is named, each block holds that file's
# records and no others. Records retain their original content so that tampering
# is detectable by recomputing the digest.
_records: Dict[str, Dict[str, Any]] = {}
_order: List[str] = []  # insertion order, used for hash-chain linkage


def _canonical(record: Dict[str, Any]) -> str:
    """Stable JSON serialization for hashing."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def _as_bytes(content: Any) -> bytes:
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    return _canonical(content).encode("utf-8")


def _digest(content: Any) -> str:
    """SHA-256 hex digest of content."""
    return hashlib.sha256(_as_bytes(content)).hexdigest()


def reset_state() -> None:
    """Clear stored integrity records (tests only)."""
    _records.clear()
    _order.clear()


def _envelope(
    status: str,
    result: Any = None,
    error: str = "",
    detail: Any = None,
) -> Dict[str, Any]:
    out: Dict[str, Any] = {
        "block_id": BLOCK_ID,
        "status": status,
        "result": result if result is not None else {},
    }
    if status == "error":
        out["error"] = error
        out["detail"] = detail if detail is not None else {}
    return out


def _nothing(content: Any) -> bool:
    return content is None or (isinstance(content, (str, bytes)) and not content.strip()) or content in ([], {})


def _store(payload: Dict[str, Any], _records: Dict[str, Dict[str, Any]], _order: List[str]) -> Dict[str, Any]:
    """Hash content and store a chained integrity record."""
    if _nothing(payload.get("content")):
        return _envelope(
            "error", error="content is required to store evidence",
            detail={"missing": "content"},
        )
    content = payload["content"]
    record_id = _record_id(payload)
    digest = _digest(content)
    if record_id is None:
        record_id = f"evt_{digest[:16]}"
    record_id = str(record_id)
    if record_id in _records:
        return _envelope(
            "error", error=f"integrity record already stored: {record_id}",
            detail={"id": record_id, "duplicate": True},
        )
    previous_hash = (
        _records[_order[-1]].get("record_hash", ZERO_HASH) if _order else ZERO_HASH
    )
    body = {
        "id": record_id,
        "algorithm": "sha256",
        "sha256": digest,
        "size": len(_as_bytes(content)),
        "stored_at": datetime.now(timezone.utc).isoformat(),
        "previous_hash": previous_hash,
    }
    record = dict(body)
    record["record_hash"] = hashlib.sha256(
        _canonical(body).encode("utf-8")
    ).hexdigest()
    # Retained so verify() can detect in-place tampering of stored content.
    record["content"] = content
    _records[record_id] = record
    _order.append(record_id)
    return _envelope("ok", body)


def _record_id(payload: Dict[str, Any]) -> Any:
    """The record's id, by either of its two names."""
    return payload["id"] if payload.get("id") is not None else payload.get("record_id")


def _verify(payload: Dict[str, Any], _records: Dict[str, Dict[str, Any]], _order: List[str]) -> Dict[str, Any]:
    """Verify a stored integrity record; fail on tampered content."""
    record_id = _record_id(payload)
    supplied = "content" in payload
    supplied_content = payload.get("content")

    if record_id is None:
        if not supplied:
            return _envelope(
                "error", error="id or content is required to verify evidence",
                detail={"missing": "id or content"},
            )
        digest = _digest(supplied_content)
        record_id = None
        for rid in _order:
            if _records[rid].get("sha256") == digest:
                record_id = rid
                break
        if record_id is None:
            return _envelope(
                "error",
                error="no integrity record matches the provided content",
                detail={"sha256": digest},
            )

    record = _records.get(str(record_id))
    if record is None:
        return _envelope(
            "error", error=f"unknown integrity record: {record_id}",
            detail={"id": record_id},
        )
    record_id = str(record_id)

    # Recompute the digest over the stored content (tamper check).
    actual = _digest(record.get("content"))
    expected = record.get("sha256")
    if actual != expected:
        return _envelope(
            "error",
            error=(
                "integrity verification failed: content tampered "
                f"(expected sha256 {expected}, got {actual})"
            ),
            detail={"id": record_id, "expected": expected, "actual": actual,
                    "tampered": True},
            result={"verified": False, "id": record_id},
        )

    # The record itself: its id, size, time and link are part of what was sealed.
    body = {k: v for k, v in record.items() if k not in ("content", "record_hash")}
    if hashlib.sha256(_canonical(body).encode("utf-8")).hexdigest() != record.get("record_hash"):
        return _envelope(
            "error",
            error=f"integrity verification failed: the record {record_id} was changed after it was stored",
            detail={"id": record_id, "tampered": True},
            result={"verified": False, "id": record_id},
        )

    # Verify hash-chain linkage for the record.
    index = _order.index(record_id)
    prev = _records[_order[index - 1]]["record_hash"] if index > 0 else ZERO_HASH
    if record.get("previous_hash") != prev:
        return _envelope(
            "error",
            error=f"integrity verification failed: chain broken at {record_id}",
            detail={"id": record_id, "chain_broken": True},
            result={"verified": False, "id": record_id},
        )

    # If the caller supplied content, it must match the stored digest too.
    if supplied and _digest(supplied_content) != expected:
        return _envelope(
            "error",
            error=(
                f"integrity verification failed: provided content does not "
                f"match record {record_id}"
            ),
            detail={"id": record_id, "content_mismatch": True},
            result={"verified": False, "id": record_id},
        )

    return _envelope("ok", {"verified": True, "id": record_id, "sha256": expected})


def _list(_records: Dict[str, Dict[str, Any]], _order: List[str]) -> Dict[str, Any]:
    records = [
        {k: v for k, v in _records[rid].items() if k != "content"}
        for rid in _order
    ]
    return _envelope("ok", {"records": records, "count": len(records)})


class EvidenceVerifierBlock(UniversalBlock):
    """SHA-256 tamper evidence: store and verify chained integrity records."""

    name = "evidence_verifier"
    version = "1.0.0"
    description = (
        "SHA-256 tamper evidence: hashes content into chained integrity records "
        "(store) and verifies them, failing on tampered content (verify)."
    )
    keeps = ("_records", "_order")
    one_call = True
    layer = 3
    tags = ["estate", "private_estate_operations", "steward"]
    requires = []

    default_config = {}

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "store", "content": "signed statement"}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "status", "type": "string", "label": "Status"},
                {"name": "result", "type": "json", "label": "Result"},
                {"name": "error", "type": "string", "label": "Error"},
                {"name": "detail", "type": "json", "label": "Detail"},
            ],
        },
        "quick_actions": [
            {"icon": "🔒", "label": "Store Evidence", "prompt": '{"action": "store", "content": ""}'},
            {"icon": "✅", "label": "Verify Evidence", "prompt": '{"action": "verify", "id": ""}'},
            {"icon": "📋", "label": "List Records", "prompt": '{"action": "list"}'},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # In memory only: one store for the whole process, also for the blocks made for each call. With a file: its records alone.
        self._records, self._order = (_records, _order) if place(self) is None else ({}, [])

    @only_what_is_said(keep=("content",), bare="content")  # the evidence itself is taken as it is
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Execute the evidence_verifier block."""
        payload = {**(params or {}), **input_data}
        store = self._records, self._order
        action = str(payload.get("action", "store")).lower()
        try:
            if action in ("store", "hash"):
                return _store(payload, *store)
            if action in ("verify", "check"):
                return _verify(payload, *store)
            if action in ("list", "records"):
                return _list(*store)
            return _envelope(
                "error", error=f"unknown action: {action}",
                detail={"action": action, "known": ["store", "verify", "list"]},
            )
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """Return the standardized ``ok``/``error`` envelope unchanged.

        The estate blocks commit to the consumer contract directly
        (``{"block_id", "status": "ok"|"error", "result", "error", "detail"}``),
        so the base-class ``success``/``error`` remapping must not apply.
        """
        told = (await super().execute(input_data, params))["result"]
        if "block_id" not in told:  # the shared base refused the call
            return _envelope("error", error=str(told.get("error")))
        if "kept" in told:
            told["result"] = {**told["result"], "kept": told.pop("kept")}
        return told
