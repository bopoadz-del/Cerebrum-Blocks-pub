"""Loyalty Referrals - deterministic referral credits and redemption.

The marketplace growth loop: referred signups grant credits to both
parties (capped uses per referrer), credits carry a caller-supplied
expiry step, redemption burns oldest-first against a purchase amount
with exact Decimal math, and balances are always re-derivable from the
ledger. The ledger is kept in one file under DATA_DIR. No network, no wall
clock - expiry compares caller-supplied step numbers.

Fail-closed: negative amounts refused, self-referral refused, redemption
beyond balance refused, duplicate referral keys refused.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from typing import Any, Dict, List, Optional

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

CENT = Decimal("0.01")

#: The currencies that do not have two decimals (ISO 4217).
_DECIMALS = {
    **dict.fromkeys("BHD IQD JOD KWD LYD OMR TND".split(), Decimal("0.001")),
    **dict.fromkeys("BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX VND VUV XAF XOF XPF".split(), Decimal("1")),
}


def money(value: Any, currency: Optional[str] = None) -> Decimal:
    """An amount with the decimals its currency has."""
    try:
        amount = value if isinstance(value, Decimal) else Decimal(str(value))
        return amount.quantize(_DECIMALS.get(currency or "", CENT), rounding=ROUND_HALF_UP)
    except (InvalidOperation, ValueError):
        raise ValueError(f"invalid money value: {value!r}")


class LoyaltyReferralsBlock(UniversalBlock):
    """Deterministic referral credits with capped rewards and FIFO redemption."""

    name = "loyalty_referrals"
    version = "1.0.0"
    description = (
        "Deterministic marketplace loyalty: two-sided referral credits with "
        "capped uses per referrer, sequence-based expiry, FIFO redemption "
        "against purchases, and a ledger in exact Decimal money math, kept in one "
        "file under DATA_DIR. The rewards and the currency are the product's to say, "
        "in its config or beside the input: without them nothing is granted, and a "
        "reward, a currency or a step that stands only in the request is refused, and so is a credit that only "
        "the request asks for. Two currencies are never added."
    )
    layer = 3
    tags = ["domain", "marketplace", "loyalty", "referrals", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {
        # What a referral is worth, and in which currency, only the product can say.
        "referrer_reward": None,
        "referee_reward": None,
        "currency": None,
        "max_referrals_per_user": 20,
        "default_expiry_steps": 1000,
    }
    #: The product may also say them for one call, beside the input.
    call_config_keys = tuple(default_config)
    keeps = ("ledger", "referral_keys", "referral_counts", "last_step")
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # user_id -> [credit rows: {id, amount, currency, reason, issued_step, expiry_step, remaining}]
        self.ledger: Dict[str, List[Dict[str, Any]]] = {}
        self.referral_keys: set = set()
        self.referral_counts: Dict[str, int] = {}
        self.last_step = 0

    # ------------------------------------------------------------------ api
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        beside = params or {}
        merged = one_call(input_data, beside, same=(("operation", "action"),))
        operation = merged.get("operation") or "referral"
        for name in self.call_config_keys:
            if name != "currency" and name in merged and beside.get(name) is None:
                return {"status": "error", "error": f"{name} is said only in the input; it is the product's to say, beside it", "operation": operation}

        try:
            if merged.get("step") is None:
                merged["step"] = self.last_step  # no step said: the latest one known, so that what has expired stays expired
            merged["step"] = int(merged["step"])
            if beside.get("step") is not None:  # a request does not move the product's time
                self.last_step = max(self.last_step, merged["step"])
            elif self.last_step and merged["step"] != self.last_step:
                raise ValueError(f"step: the product counts the steps and is at {self.last_step}; a request names no other")
            merged["_product"] = {name for name, value in beside.items() if value is not None}
            if operation == "referral":
                return self._referral(merged)
            if operation == "issue_credit":
                return self._issue_credit(merged)
            if operation == "redeem":
                return self._redeem(merged)
            if operation == "balance":
                return self._balance(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": ["referral", "issue_credit", "redeem", "balance"],
        }

    # -------------------------------------------------------------- helpers
    def _require(self, data: Dict[str, Any], keys: List[str]) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return key
        return None

    def _currency(self, data: Dict[str, Any], granting: bool = False) -> str:
        """The product's currency; a request may name it only where the product did not, and never for a credit."""
        own, said = self.config.get("currency"), data.get("currency")
        if granting and not own and "currency" not in data["_product"]:
            raise ValueError("missing_required_input: currency, which the product says in its config or beside the input; nothing was granted")
        if own and said and str(own).upper() != str(said).upper():
            raise ValueError(f"currency: the product's credits are in {str(own).upper()}, not {str(said).upper()}")
        if not (own or said):
            raise ValueError("missing_required_input: currency")
        return str(own or said).strip().upper()

    def _setting(self, name: str) -> Any:
        value = self.config.get(name)
        if value is None:
            raise ValueError(f"missing_required_input: {name}, which the product says in its config or beside the input")
        return value

    def _active_rows(self, user_id: str, step: int) -> List[Dict[str, Any]]:
        rows = self.ledger.get(user_id, [])
        return [r for r in rows if r["expiry_step"] > step and r["remaining"] > 0]

    # ----------------------------------------------------------- operations
    def _referral(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["referral_key", "referrer_id", "referee_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        if data["referrer_id"] == data["referee_id"]:
            return {"status": "error", "error": "self_referral_refused"}
        if data["referral_key"] in self.referral_keys:
            return {"status": "error", "error": "referral_key_already_used"}
        cap = int(self._setting("max_referrals_per_user"))
        used = self.referral_counts.get(data["referrer_id"], 0)
        if used >= cap:
            return {"status": "error", "error": "referral_cap_reached", "cap": cap}

        step = data["step"]
        currency = self._currency(data, granting=True)
        mine, theirs = (money(self._setting(name), currency) for name in ("referrer_reward", "referee_reward"))
        if mine < 0 or theirs < 0:
            raise ValueError("a reward cannot be negative")
        self.referral_keys.add(data["referral_key"])
        self.referral_counts[data["referrer_id"]] = used + 1
        self._grant(data["referrer_id"], mine, "referral", step, currency)
        self._grant(data["referee_id"], theirs, "signup_bonus", step, currency)
        return {
            "status": "success",
            "operation": "referral",
            "referral_key": data["referral_key"],
            "referrer_id": data["referrer_id"],
            "referee_id": data["referee_id"],
            "referrer_reward": str(mine),
            "referee_reward": str(theirs),
            "currency": currency,
            "expires_at_step": step + int(self._setting("default_expiry_steps")),
            "referrer_uses": self.referral_counts[data["referrer_id"]],
        }

    def _grant(self, user_id: str, amount: Decimal, reason: str, step: int, currency: str) -> None:
        expiry = step + int(self._setting("default_expiry_steps"))
        row = {
            "id": f"{user_id}:{step}:{reason}",
            "amount": amount,
            "currency": currency,
            "remaining": amount,
            "reason": reason,
            "issued_step": step,
            "expiry_step": expiry,
        }
        self.ledger.setdefault(user_id, []).append(row)

    def _issue_credit(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["user_id", "amount", "reason"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        if not data["_product"] & {"operation", "action", "amount"}:
            return {"status": "error", "error": "a credit is the product's to grant: it says the operation or the amount beside the input; nothing was granted"}
        currency = self._currency(data, granting=True)
        try:
            amount = money(data["amount"], currency)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}
        if amount <= 0:
            return {"status": "error", "error": "amount: must be positive"}
        step = data["step"]
        self._grant(data["user_id"], amount, data["reason"], step, currency)
        return {
            "status": "success",
            "operation": "issue_credit",
            "user_id": data["user_id"],
            "amount": str(amount),
            "currency": currency,
            "expires_at_step": step + int(self._setting("default_expiry_steps")),
            "reason": data["reason"],
        }

    def _redeem(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["user_id", "amount"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        currency = self._currency(data)
        try:
            amount = money(data["amount"], currency)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}
        if amount <= 0:
            return {"status": "error", "error": "amount: must be positive"}
        step = data["step"]
        rows = sorted((r for r in self._active_rows(data["user_id"], step) if r["currency"] == currency), key=lambda r: (r["issued_step"], r["id"]))
        available = money(sum(r["remaining"] for r in rows), currency)
        if amount > available:
            return {
                "status": "error",
                "error": "insufficient_balance",
                "available": str(available),
                "currency": currency,
            }
        remaining = amount
        applied: List[Dict[str, str]] = []
        for row in rows:
            if remaining <= 0:
                break
            take = min(row["remaining"], remaining)
            row["remaining"] = row["remaining"] - take
            applied.append({"credit_id": row["id"], "amount": str(take)})
            remaining = remaining - take
        return {
            "status": "success",
            "operation": "redeem",
            "user_id": data["user_id"],
            "redeemed": str(amount),
            "applied": applied,
            "currency": currency,
            "balance_after": str(money(sum(r["remaining"] for r in rows), currency)),
        }

    def _balance(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["user_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        rows = self._active_rows(data["user_id"], data["step"])
        balances: Dict[str, Decimal] = {}
        for row in rows:
            balances[row["currency"]] = money(balances.get(row["currency"], 0), row["currency"]) + row["remaining"]
        if len(balances) > 1:  # two currencies are never added
            return {
                "status": "success", "operation": "balance", "user_id": data["user_id"], "balance": None, "currency": None,
                "balances": {name: str(value) for name, value in sorted(balances.items())}, "credit_count": len(rows),
            }
        currency = next(iter(balances), str(self.config.get("currency") or data.get("currency") or "").upper() or None)
        return {
            "status": "success",
            "operation": "balance",
            "user_id": data["user_id"],
            "balance": str(balances.get(currency, money(0, currency))),
            "currency": currency,
            "credit_count": len(rows),
        }
