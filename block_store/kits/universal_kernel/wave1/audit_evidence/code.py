"""Neutral append-only hash-chained audit evidence log.

The records are held in the memory of this process; a product that must have them after a restart stores each record that
``record`` returns, and the ``head`` apart from them. A chain shows that nothing in it was changed. That nothing was cut off
its end only the head can show, so ``verify_chain`` asks for it.
"""

from __future__ import annotations

import hashlib
import json
import threading
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


class AuditIntegrityError(Exception):
    """Raised when an audit chain fails verification."""


ZERO_HASH = "0" * 64


def _canonical(record: Dict[str, Any]) -> str:
    """Stable JSON serialization for hashing."""
    return json.dumps(record, sort_keys=True, separators=(",", ":"))


def _hash(record: Dict[str, Any]) -> str:
    """SHA-256 hex digest of a canonical record."""
    return hashlib.sha256(_canonical(record).encode("utf-8")).hexdigest()


class AuditLog:
    """Append-only tamper-evident audit record chain."""

    def __init__(self) -> None:
        self._records: List[Dict[str, Any]] = []
        self._lock = threading.Lock()

    def record(
        self,
        event_type: str,
        principal: Dict[str, Any],
        scope: Dict[str, Any],
        action: str,
        outcome: str,
        payload: Dict[str, Any] | None = None,
    ) -> Dict[str, Any]:
        """Append an audit record and return it with hash evidence."""
        with self._lock:  # two writers at once would both follow the same record
            previous_hash = self._records[-1]["record_hash"] if self._records else ZERO_HASH
            entry: Dict[str, Any] = {
                "event_type": event_type,
                "principal": principal,
                "scope": scope,
                "action": action,
                "outcome": outcome,
                "payload": payload or {},
                "timestamp": datetime.now(timezone.utc).isoformat(),
                "previous_hash": previous_hash,
                "record_hash": "",  # populated after hashing
            }
            entry["record_hash"] = _hash(
                {k: v for k, v in entry.items() if k != "record_hash"}
            )
            self._records.append(entry)
            return entry

    def head(self) -> Dict[str, Any]:
        """How many records there are and the hash of the last: what ``verify_chain`` holds a chain against."""
        with self._lock:
            return {
                "count": len(self._records),
                "last_hash": self._records[-1]["record_hash"] if self._records else ZERO_HASH,
            }

    def records(self) -> List[Dict[str, Any]]:
        return list(self._records)

    def reset(self) -> None:
        self._records.clear()

    @staticmethod
    def verify_chain(
        records: List[Dict[str, Any]],
        count: Optional[int] = None,
        last_hash: Optional[str] = None,
    ) -> bool:
        """Verify a whole audit chain; raise ``AuditIntegrityError`` when a record was changed or is missing.

        ``count`` and ``last_hash`` are the chain's head, kept apart from the records. With neither, a chain cut at its end
        looks whole, so nothing is confirmed.
        """
        previous_hash = ZERO_HASH
        for index, record in enumerate(records):
            # Verify linkage.
            if record.get("previous_hash") != previous_hash:
                raise AuditIntegrityError(
                    f"chain broken at index {index}: previous hash mismatch"
                )
            # Verify record hash integrity (recompute without the stored hash).
            recomputed = {k: v for k, v in record.items() if k != "record_hash"}
            if _hash(recomputed) != record.get("record_hash"):
                raise AuditIntegrityError(
                    f"record tampered at index {index}: hash mismatch"
                )
            previous_hash = record["record_hash"]
        if count is None and last_hash is None:
            raise AuditIntegrityError(
                f"the {len(records)} records given are intact and follow each other, but whether they are all of them "
                "cannot be told: give count or last_hash (AuditLog.head())"
            )
        if count is not None and len(records) != count:
            raise AuditIntegrityError(f"the chain is not whole: {len(records)} records given of {count}")
        if last_hash is not None and previous_hash != last_hash:
            raise AuditIntegrityError(f"the chain is not whole: its {len(records)} records do not end at last_hash")
        return True


# Module-level default audit log.
_default_log = AuditLog()


def reset_audit_log() -> None:
    """Reset the module-level audit log (tests only)."""
    _default_log.reset()


def record(
    event_type: str,
    principal: Dict[str, Any],
    scope: Dict[str, Any],
    action: str,
    outcome: str,
    payload: Dict[str, Any] | None = None,
) -> Dict[str, Any]:
    """Append an audit record to the default log."""
    return _default_log.record(event_type, principal, scope, action, outcome, payload)


def head() -> Dict[str, Any]:
    """The count and last hash of the default log."""
    return _default_log.head()


def verify_chain(
    records: List[Dict[str, Any]],
    count: Optional[int] = None,
    last_hash: Optional[str] = None,
) -> bool:
    """Verify a whole audit chain against its head."""
    return AuditLog.verify_chain(records, count, last_hash)
