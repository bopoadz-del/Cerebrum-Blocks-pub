"""Payment Escrow - deterministic hold/release/refund lifecycle for marketplaces.

Pure decision/math block: it owns the escrow lifecycle (hold, fee quote,
release, partial release, refund, dispute freeze) and the platform fee math.
It moves no money itself: capture and settlement belong to the `billing` and
`payment_split` blocks, which the product calls.

Money math is exact (Decimal, in the currency's own decimals, a fee rounded
half up) and fully deterministic: the
fee configuration is frozen at hold time, so a later release always pays the
amount quoted at hold time. The fee rate, the fixed fee and the currency are
the product's: said beside the input or in the config they are not the
request's to change, and none of them is assumed. Escrows are kept from call
to call. A hold repeated alike is the same hold; repeated differently it is
refused. A partial release that carries a `release_id` is made once.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.core.money_steps import exact, to_step
from app.core.product_says import number, terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind


def money(value: Any, currency: str, name: str = "amount") -> Decimal:
    """An amount in its currency's own decimals; a finer one is refused."""
    return exact(number(value, name), currency, name)


def _currency(value: Any) -> str:
    code = str(value).strip().upper()
    if len(code) != 3 or not code.isalpha():
        raise ValueError(f"currency must be a three-letter code, not {str(value)[:20]!r}")
    return code


class PaymentEscrowBlock(UniversalBlock):
    """Deterministic escrow lifecycle with platform fee math."""

    name = "payment_escrow"
    version = "1.0.0"
    description = (
        "Deterministic escrow lifecycle for marketplace payments: hold, fee "
        "quote, release, partial release, refund, and dispute freeze, with "
        "exact Decimal fee math frozen at hold time. The fee rate and the "
        "currency are the product's, never assumed. Keeps the escrows from "
        "call to call. It moves no money: capture and settlement are "
        "billing's and payment_split's."
    )
    layer = 3
    tags = ["domain", "marketplace", "payments", "escrow", "deterministic", "core-spine"]
    requires = ["billing", "payment_split"]
    author = "Cerebrum Team"
    #: What the product may set for every call: platform_fee_rate (a fraction: 0.125 is 12.5%), platform_fee_fixed, currency.
    TERMS = ("platform_fee_rate", "platform_fee_fixed")
    default_config: Dict[str, Any] = {}
    OPERATIONS = ("hold", "fee_quote", "release", "partial_release", "refund", "freeze", "unfreeze", "status")
    keeps = ("escrows", "idempotent")
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # payment_id -> escrow record
        self.escrows: Dict[str, Dict[str, Any]] = {}
        # (payment_id, release_id) -> the release made under it
        self.idempotent: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------ api
    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        merged = {**params, **data}
        merged["_terms"] = (data, params)
        operation = merged.get("operation") or merged.get("action") or "status"

        try:
            if operation == "hold":
                return self._hold(merged)
            if operation == "fee_quote":
                return self._fee_quote(merged)
            if operation == "release":
                return self._release(merged)
            if operation == "partial_release":
                return self._partial_release(merged)
            if operation == "refund":
                return self._refund(merged)
            if operation == "freeze":
                return self._freeze(merged, frozen=True)
            if operation == "unfreeze":
                return self._freeze(merged, frozen=False)
            if operation == "status":
                return self._status(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": [
                "hold", "fee_quote", "release", "partial_release",
                "refund", "freeze", "unfreeze", "status",
            ],
        }

    # -------------------------------------------------------------- helpers
    def _require(self, data: Dict[str, Any], keys: List[str]) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return key
        return None

    def _fee_config(self, data: Dict[str, Any]) -> Dict[str, Any]:
        inside, beside = data["_terms"]
        said = {**terms(inside, beside, self.config, self.TERMS), **terms(inside, beside, self.config, ("currency",))}
        missing = [name for name in ("platform_fee_rate", "currency") if said.get(name) is None]
        if missing:
            raise ValueError(f"missing_required_input: {', '.join(missing)} (the product's to set; none is assumed)")
        rate = number(said["platform_fee_rate"], "platform_fee_rate")
        if not 0 <= rate <= 1:
            raise ValueError("platform_fee_rate is a fraction from 0 to 1 (0.125 is 12.5%)")
        currency = _currency(said["currency"])
        fixed = money(said.get("platform_fee_fixed", 0), currency, "platform_fee_fixed")
        if fixed < 0:
            raise ValueError("platform_fee_fixed must not be negative")
        if fixed and inside.get("platform_fee_fixed") is None and not (beside.get("currency") or self.config.get("currency")):
            raise ValueError("platform_fee_fixed is an amount: say its currency where you say the fee")
        return {"rate": rate, "fixed": fixed, "currency": currency}

    def _fee(self, amount: Decimal, cfg: Dict[str, Any]) -> Dict[str, Any]:
        fee = to_step(amount * cfg["rate"] + cfg["fixed"], cfg["currency"])
        if fee > amount:
            raise ValueError(f"the fee of {fee} is more than the amount of {amount}")
        return {
            "platform_fee": fee,
            "provider_net": amount - fee,
        }

    # ----------------------------------------------------------- operations
    def _hold(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["payment_id", "amount"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        payment_id = data["payment_id"]
        if number(data["amount"], "amount") <= 0:
            return {"status": "error", "error": "amount_must_be_positive"}

        cfg = self._fee_config(data)
        amount = money(data["amount"], cfg["currency"])
        existing = self.escrows.get(payment_id)
        if existing is not None:
            if existing["amount"] == amount and existing["fee"] == cfg:
                return {**existing["public"], "idempotent": True}
            return {
                "status": "error",
                "error": "duplicate_hold_mismatch",
                "detail": "payment_id already held with different amount or fee config",
            }

        quote = self._fee(amount, cfg)
        record = {
            "amount": amount,
            "fee": cfg,
            "quote": quote,
            "state": "held",
            "released": amount - amount,
            "fee_taken": amount - amount,
        }
        public = {
            "status": "success",
            "operation": "hold",
            "payment_id": payment_id,
            "state": "held",
            "currency": cfg["currency"],
            "amount": str(amount),
            "fee_rate": str(cfg["rate"]),
            "fee_fixed": str(cfg["fixed"]),
            "platform_fee": str(quote["platform_fee"]),
            "provider_net": str(quote["provider_net"]),
        }
        record["public"] = public
        self.escrows[payment_id] = record
        return public

    def _fee_quote(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["amount"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        if number(data["amount"], "amount") <= 0:
            return {"status": "error", "error": "amount_must_be_positive"}
        cfg = self._fee_config(data)
        amount = money(data["amount"], cfg["currency"])
        quote = self._fee(amount, cfg)
        return {
            "status": "success",
            "operation": "fee_quote",
            "currency": cfg["currency"],
            "amount": str(amount),
            "fee_rate": str(cfg["rate"]),
            "fee_fixed": str(cfg["fixed"]),
            "platform_fee": str(quote["platform_fee"]),
            "provider_net": str(quote["provider_net"]),
        }

    def _release(self, data: Dict[str, Any]) -> Dict[str, Any]:
        return self._disburse(data, partial=False)

    def _partial_release(self, data: Dict[str, Any]) -> Dict[str, Any]:
        return self._disburse(data, partial=True)

    def _disburse(self, data: Dict[str, Any], partial: bool) -> Dict[str, Any]:
        missing = self._require(data, ["payment_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        payment_id = data["payment_id"]
        record = self.escrows.get(payment_id)
        if record is None:
            return {"status": "error", "error": "payment_not_found", "payment_id": payment_id}
        currency = record["fee"]["currency"]
        if data.get("currency") and _currency(data["currency"]) != currency:
            return {"status": "error", "error": f"currency_mismatch: held in {currency}, asked in {data['currency']}"}
        key = f"{payment_id}|{data['release_id']}" if data.get("release_id") else None
        prior = self.idempotent.get(key) if key else None
        if prior is not None:
            asked = money(data["amount"], currency) if data.get("amount") is not None else None
            if prior["operation"] == ("partial_release" if partial else "release") and asked in (None, Decimal(prior["released_amount"])):
                return {**prior, "idempotent": True}
            return {"status": "error", "error": "conflicting_repeat", "detail": "this release_id was used for another release"}
        if record["state"] not in ("held", "partial"):
            return {
                "status": "error",
                "error": f"invalid_transition: cannot release from {record['state']}",
            }

        if partial and data.get("amount") is None:
            return {"status": "error", "error": "missing_required_input: amount"}
        amount = money(data["amount"], currency) if data.get("amount") is not None else record["amount"]
        if amount <= 0:
            return {"status": "error", "error": "amount_must_be_positive"}
        if not partial and amount != record["amount"]:
            return {"status": "error", "error": "release_is_of_the_whole_amount", "held": str(record["amount"]),
                    "detail": f"{amount} of {record['amount']} {currency} was asked for: partial_release pays a part"}

        remaining = record["amount"] - record["released"]
        if amount > remaining:
            return {
                "status": "error",
                "error": "amount_exceeds_held",
                "releasable": str(remaining),
            }

        ratio = amount / record["amount"]
        fee_due = to_step(record["quote"]["platform_fee"] * ratio, currency)
        if amount == remaining:  # the last part takes what is left of the fee, so that the parts add up to the quote
            fee_due = record["quote"]["platform_fee"] - record["fee_taken"]
        record["fee_taken"] += fee_due
        net = amount - fee_due
        record["released"] = record["released"] + amount
        new_state = "released" if record["released"] >= record["amount"] else "partial"
        record["state"] = new_state

        outcome = {
            "status": "success",
            "operation": "partial_release" if partial else "release",
            "payment_id": payment_id,
            "state": new_state,
            "currency": currency,
            "released_amount": str(amount),
            "platform_fee": str(fee_due),
            "provider_net": str(net),
            "remaining": str(record["amount"] - record["released"]),
        }
        if key:
            self.idempotent[key] = outcome
        return outcome

    def _refund(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["payment_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        payment_id = data["payment_id"]
        record = self.escrows.get(payment_id)
        if record is None:
            return {"status": "error", "error": "payment_not_found", "payment_id": payment_id}
        if record["state"] == "refunded":
            return {"status": "error", "error": "invalid_transition: already refunded"}
        if record["state"] == "released":
            return {
                "status": "error",
                "error": "invalid_transition: fully released funds cannot be refunded",
            }
        currency = record["fee"]["currency"]
        refundable = record["amount"] - record["released"]
        if data.get("currency") and _currency(data["currency"]) != currency:
            return {"status": "error", "error": f"currency_mismatch: held in {currency}, asked in {data['currency']}"}
        if data.get("amount") is not None and money(data["amount"], currency) != refundable:
            return {"status": "error", "error": "refund_is_of_all_that_is_left", "refundable": str(refundable),
                    "detail": f"{data['amount']} {currency} was asked for: this block refunds what is left whole"}
        record["state"] = "refunded"
        record["refunded"] = refundable
        return {
            "status": "success",
            "operation": "refund",
            "payment_id": payment_id,
            "state": "refunded",
            "currency": currency,
            "refunded_amount": str(refundable),
        }

    def _freeze(self, data: Dict[str, Any], frozen: bool) -> Dict[str, Any]:
        missing = self._require(data, ["payment_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        payment_id = data["payment_id"]
        record = self.escrows.get(payment_id)
        if record is None:
            return {"status": "error", "error": "payment_not_found", "payment_id": payment_id}
        if frozen:
            if record["state"] != "held":
                return {
                    "status": "error",
                    "error": f"invalid_transition: only held funds can be frozen (state={record['state']})",
                }
            record["state"] = "frozen"
        else:
            if record["state"] != "frozen":
                return {
                    "status": "error",
                    "error": f"invalid_transition: only frozen funds can be unfrozen (state={record['state']})",
                }
            record["state"] = "held"
        return {
            "status": "success",
            "operation": "freeze" if frozen else "unfreeze",
            "payment_id": payment_id,
            "state": record["state"],
        }

    def _status(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["payment_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        payment_id = data["payment_id"]
        record = self.escrows.get(payment_id)
        if record is None:
            return {"status": "error", "error": "payment_not_found", "payment_id": payment_id}
        return {
            "status": "success",
            "operation": "status",
            "payment_id": payment_id,
            "state": record["state"],
            "currency": record["fee"]["currency"],
            "amount": str(record["amount"]),
            "released": str(record["released"]),
            "refunded": str(record.get("refunded", record["amount"] - record["amount"])),
            "remaining": str(record["amount"] - record["released"] - record.get("refunded", 0)),
            "platform_fee_at_hold": str(record["quote"]["platform_fee"]),
        }
