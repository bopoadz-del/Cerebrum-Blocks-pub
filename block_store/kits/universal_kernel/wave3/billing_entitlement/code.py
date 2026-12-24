"""Neutral entitlement / quota primitives.

A ledger without persistence holds its entitlements in the memory of this process: they are gone when it ends, and another
ledger does not know them. With one, the persistence is the only record: it is read again at every call and written before
the answer. A persistence has ``load(principal_id, feature)``, which gives an Entitlement or None, and ``save(entitlement)``.
Where several processes use it, it also has ``transaction()``, a context manager under which a load and the save after it
are one; without it only the callers of one process are kept from spending the same quota twice, and the answer says so.
"""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from typing import Any, Dict, Iterator, Optional, Tuple

#: Two ledgers of one process may share a persistence, so they share this.
_ONE_AT_A_TIME = threading.RLock()


class EntitlementExceeded(Exception):
    """Raised when an entitlement quota is exceeded."""


class EntitlementError(ValueError):
    """Raised for invalid entitlement operations."""


@dataclass
class Entitlement:
    """A single principal/feature entitlement within a time window."""

    principal_id: str
    feature: str
    quota: int
    used: int = 0
    window_start: Optional[datetime] = None
    window_end: Optional[datetime] = None

    def __post_init__(self) -> None:
        if self.quota < 0:
            raise EntitlementError("quota cannot be negative")
        if self.used < 0:
            raise EntitlementError("used cannot be negative")
        if (
            self.window_start
            and self.window_end
            and self.window_start >= self.window_end
        ):
            raise EntitlementError("window_start must be before window_end")

    def remaining(self) -> int:
        """Remaining quota for this entitlement."""
        return max(0, self.quota - self.used)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "principal_id": self.principal_id,
            "feature": self.feature,
            "quota": self.quota,
            "used": self.used,
            "window_start": self.window_start.isoformat()
            if self.window_start
            else None,
            "window_end": self.window_end.isoformat()
            if self.window_end
            else None,
        }


class EntitlementLedger:
    """Entitlement ledger, in memory or on the product's persistence."""

    def __init__(self, persistence: Optional[Any] = None) -> None:
        for needed in ("load", "save"):
            if persistence is not None and not callable(getattr(persistence, needed, None)):
                raise EntitlementError(f"the persistence has no {needed}(): what it is given could not be known again")
        self._store: Dict[Tuple[str, str], Entitlement] = {}
        self._persistence = persistence

    @contextmanager
    def _alone(self) -> Iterator[None]:
        """Nobody else spends between the reading and the writing."""
        with _ONE_AT_A_TIME:
            transaction = getattr(self._persistence, "transaction", None)
            if transaction is None:
                yield
            else:
                with transaction():
                    yield

    def _kept(self) -> str:
        if self._persistence is None:
            return "in the memory of this process only"
        if getattr(self._persistence, "transaction", None) is None:
            return "in the persistence; it has no transaction(), so another process may spend the same quota at the same moment"
        return "in the persistence"

    def set(self, entitlement: Entitlement) -> None:
        """Store or overwrite an entitlement."""
        with self._alone():
            self._write(entitlement)

    def _write(self, entitlement: Entitlement) -> None:
        if self._persistence is not None:
            self._persistence.save(entitlement)
        else:
            self._store[entitlement.principal_id, entitlement.feature] = entitlement

    def get(self, principal_id: str, feature: str) -> Optional[Entitlement]:
        """Retrieve an entitlement as it stands now, from the persistence if there is one."""
        if self._persistence is not None:
            return self._persistence.load(principal_id, feature)
        return self._store.get((principal_id, feature))

    def check_entitlement(
        self,
        principal_id: str,
        feature: str,
        required: int = 1,
    ) -> Dict[str, Any]:
        """Check whether a principal may use a feature.

        Returns:
            Dict with ``allowed``, ``remaining``, and ``reason``.
        """
        if required < 0:
            raise EntitlementError("required cannot be negative")

        return self._judge(self.get(principal_id, feature), required)

    @staticmethod
    def _judge(entitlement: Optional[Entitlement], required: int) -> Dict[str, Any]:
        if entitlement is None:
            return {
                "allowed": False,
                "remaining": 0,
                "reason": "entitlement not found",
            }

        now = datetime.now(timezone.utc)
        if entitlement.window_start and now < entitlement.window_start:
            return {
                "allowed": False,
                "remaining": 0,
                "reason": "entitlement window not started",
            }
        if entitlement.window_end and now > entitlement.window_end:
            return {
                "allowed": False,
                "remaining": 0,
                "reason": "entitlement window expired",
            }

        remaining = entitlement.remaining()
        allowed = remaining >= required
        return {
            "allowed": allowed,
            "remaining": remaining,
            "reason": None if allowed else "quota exceeded",
        }

    def record_usage(
        self,
        principal_id: str,
        feature: str,
        amount: int = 1,
    ) -> Dict[str, Any]:
        """Record usage against an entitlement."""
        if amount < 0:
            raise EntitlementError("amount cannot be negative")

        with self._alone():
            entitlement = self.get(principal_id, feature)
            result = self._judge(entitlement, amount)
            if not result["allowed"]:
                raise EntitlementExceeded(result["reason"] or "quota exceeded")
            entitlement = replace(entitlement, used=entitlement.used + amount)
            self._write(entitlement)

        return {"recorded": amount, "remaining": entitlement.remaining(), "kept": self._kept()}

    def require_entitled(
        self,
        principal_id: str,
        feature: str,
        required: int = 1,
    ) -> None:
        """Raise EntitlementExceeded if the principal is not entitled."""
        result = self.check_entitlement(principal_id, feature, required)
        if not result["allowed"]:
            raise EntitlementExceeded(result["reason"] or "entitlement denied")
