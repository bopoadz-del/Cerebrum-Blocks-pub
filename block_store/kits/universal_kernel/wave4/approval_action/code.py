"""Neutral approval-action primitives.

A lightweight multi-eye approval mechanism for sensitive actions. Approvals are
scoped to a principal/action pair, expire automatically, and are consumed once.
Every lifecycle event is appended to the audit-evidence chain, which is held in
the memory of this process.

A store without persistence holds its approvals in the memory of this process.
With one, the persistence is the only record: it is read again at every call.
A persistence has ``save(record)``, which is given the dict of ``to_dict`` and
keeps it under its ``token``, and ``load(token)``, which gives that dict or None.
Where several processes use it, it also has ``transaction()``, a context manager
under which a load and the save after it are one: without it, two processes at
the same moment may each consume the same approval (``single_use`` in the answer
of ``consume_approval`` says which it is).
"""

from __future__ import annotations

import threading
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Iterator, List, Optional

from block_store.kits.universal_kernel.wave1.audit_evidence import record as audit_record


#: Two stores of one process may share a persistence, so they share this.
_ONE_AT_A_TIME = threading.RLock()


class ApprovalDeniedError(Exception):
    """Raised when an approval is missing, expired, revoked, or insufficient."""


class ApprovalRequest:
    """A single pending/approved/consumed approval request."""

    def __init__(
        self,
        action_id: str,
        principal_id: str,
        scope: Dict[str, Any],
        payload: Dict[str, Any],
        expires_in_seconds: int = 3600,
    ) -> None:
        self.token = f"apr_{uuid.uuid4().hex}"
        self.action_id = action_id
        self.principal_id = principal_id
        self.scope = dict(scope)
        self.payload = dict(payload)
        self.expires_in_seconds = int(expires_in_seconds)
        self.required_approvers = 1
        self.approvers: List[str] = []
        self.status = "pending"
        self.created_at = datetime.now(timezone.utc)
        self.expires_at = self.created_at + timedelta(seconds=self.expires_in_seconds)
        self.consumed_at: Optional[datetime] = None

    def is_expired(self) -> bool:
        return datetime.now(timezone.utc) > self.expires_at

    def to_dict(self) -> Dict[str, Any]:
        return {
            "token": self.token,
            "action_id": self.action_id,
            "principal_id": self.principal_id,
            "scope": self.scope,
            "payload": self.payload,
            "status": self.status,
            "required_approvers": self.required_approvers,
            "approvers": list(self.approvers),
            "created_at": self.created_at.isoformat(),
            "expires_at": self.expires_at.isoformat(),
            "consumed_at": self.consumed_at.isoformat() if self.consumed_at else None,
        }


    @classmethod
    def from_dict(cls, record: Dict[str, Any]) -> "ApprovalRequest":
        """The request that ``to_dict`` wrote down."""
        request = cls(record["action_id"], record["principal_id"], record["scope"], record["payload"])
        request.token = record["token"]
        request.status = record["status"]
        request.required_approvers = record["required_approvers"]
        request.approvers = list(record["approvers"])
        request.created_at = datetime.fromisoformat(record["created_at"])
        request.expires_at = datetime.fromisoformat(record["expires_at"])
        request.expires_in_seconds = int((request.expires_at - request.created_at).total_seconds())
        request.consumed_at = datetime.fromisoformat(record["consumed_at"]) if record["consumed_at"] else None
        return request


class ApprovalStore:
    """Approval store, in memory or on the product's persistence."""

    def __init__(self, persistence: Optional[Any] = None) -> None:
        for needed in ("load", "save"):
            if persistence is not None and not callable(getattr(persistence, needed, None)):
                raise ValueError(f"the persistence has no {needed}(): what it is given could not be known again")
        self._by_token: Dict[str, ApprovalRequest] = {}
        self._persistence = persistence

    def _save(self, request: ApprovalRequest) -> None:
        if self._persistence is not None:
            self._persistence.save(request.to_dict())

    @contextmanager
    def alone(self) -> Iterator[None]:
        """Nobody else approves or consumes between the reading and the writing."""
        with _ONE_AT_A_TIME:
            transaction = getattr(self._persistence, "transaction", None)
            if transaction is None:
                yield
            else:
                with transaction():
                    yield

    def single_use(self) -> str:
        """Among whom an approval is consumed once."""
        if self._persistence is not None and getattr(self._persistence, "transaction", None) is not None:
            return "for every process on the persistence"
        return "within this process"

    def add(self, request: ApprovalRequest) -> None:
        if self._persistence is None:
            self._by_token[request.token] = request
        self._save(request)

    def get(self, token: str) -> Optional[ApprovalRequest]:
        if self._persistence is None:
            return self._by_token.get(token)
        record = self._persistence.load(token)
        return None if record is None else ApprovalRequest.from_dict(record)

    def remove(self, token: str) -> None:
        if self._persistence is not None:
            raise ApprovalDeniedError("the approval is kept by the persistence; remove it there")
        self._by_token.pop(token, None)

    def reset(self) -> None:
        self._by_token.clear()


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _audit(
    event_type: str,
    request: ApprovalRequest,
    principal_id: str,
    outcome: str,
    extra: Optional[Dict[str, Any]] = None,
) -> None:
    audit_record(
        event_type=event_type,
        principal={"id": principal_id},
        scope=request.scope,
        action=request.action_id,
        outcome=outcome,
        payload={
            "approval_token": request.token,
            "action_id": request.action_id,
            "required_approvers": request.required_approvers,
            "approvers": list(request.approvers),
            "status": request.status,
            **(extra or {}),
        },
    )


def request_approval(
    action_id: str,
    principal_id: str,
    scope: Dict[str, Any],
    payload: Dict[str, Any],
    required_approvers: int = 1,
    expires_in_seconds: int = 3600,
    store: Optional[ApprovalStore] = None,
) -> str:
    """Create a pending approval and return its token."""
    request = ApprovalRequest(
        action_id=action_id,
        principal_id=principal_id,
        scope=scope,
        payload=payload,
        expires_in_seconds=expires_in_seconds,
    )
    if required_approvers < 1:
        raise ApprovalDeniedError("required_approvers must be at least 1")
    request.required_approvers = required_approvers
    target = store or _default_store
    target.add(request)
    _audit("approval_created", request, principal_id, "pending")
    return request.token


def approve(approval_token: str, approver_principal_id: str, store: Optional[ApprovalStore] = None) -> ApprovalRequest:
    """Record an approval from ``approver_principal_id``."""
    target = store or _default_store
    with target.alone():
        request = target.get(approval_token)
        if request is None:
            raise ApprovalDeniedError("approval not found")
        if request.status == "revoked":
            _audit("approval_denied", request, approver_principal_id, "revoked", {"reason": "revoked"})
            raise ApprovalDeniedError("approval has been revoked")
        if request.is_expired():
            request.status = "expired"
            target._save(request)
            _audit("approval_denied", request, approver_principal_id, "expired", {"reason": "expired"})
            raise ApprovalDeniedError("approval has expired")
        if request.status == "consumed":
            _audit("approval_denied", request, approver_principal_id, "consumed", {"reason": "already consumed"})
            raise ApprovalDeniedError("approval already consumed")
        if approver_principal_id in request.approvers:
            _audit("approval_denied", request, approver_principal_id, "duplicate", {"reason": "already approved"})
            raise ApprovalDeniedError("approver has already approved")
        request.approvers.append(approver_principal_id)
        if len(request.approvers) >= request.required_approvers:
            request.status = "approved"
        target._save(request)
        _audit("approval_approved", request, approver_principal_id, request.status)
        return request


def consume_approval(
    approval_token: str,
    action_id: str,
    store: Optional[ApprovalStore] = None,
) -> Dict[str, Any]:
    """Validate and consume an approved, unexpired, matching approval."""
    target = store or _default_store
    with target.alone():
        request = target.get(approval_token)
        if request is None:
            raise ApprovalDeniedError("approval not found")
        if request.action_id != action_id:
            _audit("approval_denied", request, "consumer", "mismatched", {"expected_action": action_id})
            raise ApprovalDeniedError("approval action mismatch")
        if request.status == "revoked":
            _audit("approval_denied", request, "consumer", "revoked", {"reason": "revoked"})
            raise ApprovalDeniedError("approval has been revoked")
        if request.is_expired():
            request.status = "expired"
            target._save(request)
            _audit("approval_denied", request, "consumer", "expired", {"reason": "expired"})
            raise ApprovalDeniedError("approval has expired")
        if request.status == "consumed":
            _audit("approval_denied", request, "consumer", "consumed", {"reason": "already consumed"})
            raise ApprovalDeniedError("approval already consumed")
        if request.status != "approved":
            _audit("approval_denied", request, "consumer", "insufficient", {"reason": "not approved"})
            raise ApprovalDeniedError("approval has not been approved")
        request.status = "consumed"
        request.consumed_at = _now()
        target._save(request)
        _audit("approval_consumed", request, "consumer", "consumed")
        return {
            "consumed": True,
            "scope": request.scope,
            "payload": request.payload,
            "single_use": target.single_use(),
        }


def get_status(approval_token: str, store: Optional[ApprovalStore] = None) -> Optional[Dict[str, Any]]:
    """Return the current approval status, or None if unknown."""
    target = store or _default_store
    with target.alone():
        request = target.get(approval_token)
        if request is None:
            return None
        if request.is_expired() and request.status not in ("consumed", "revoked"):
            request.status = "expired"
            target._save(request)
        return request.to_dict()


def reset_default_store() -> None:
    """Reset the module-level default store (tests only)."""
    _default_store.reset()


_default_store = ApprovalStore()
