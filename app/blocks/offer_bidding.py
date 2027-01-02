"""Offer Bidding - deterministic bid/offer lifecycle for task marketplaces.

The Airtasker core: providers place offers on a task, customers accept,
decline, or counter them, and open offers can be ranked by an explicit,
auditable score. Pure decision block: no network, no filesystem, no
re-implementation of payments (settlement belongs to payment_escrow /
billing downstream). Every refusal names the reason and the legal next
moves; scoring is deterministic and reports its own inputs. Offers are kept
from call to call. An offer keeps its currency, and offers in two currencies
are not ranked against each other.

Offer lifecycle: open -> countered -> accepted | declined. Only the side that did not make
the last move decides: the customer an offer the provider placed, the provider a counter of the
customer's. Accepting one offer of a task declines its other open offers in the same call.
"""

from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from app.core.product_says import terms
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock, _together
from app.core.http_errors import error_kind

OFFER_STATES = ("open", "countered", "accepted", "declined")
TERMINAL_OFFER_STATES = ("accepted", "declined")

# Scoring weights for the rank operation (deterministic, auditable).
DEFAULT_WEIGHTS: Dict[str, float] = {
    "price_fit": 0.45,
    "credibility": 0.30,
    "distance": 0.15,
    "response": 0.10,
}


def _currency(value: Any) -> Optional[str]:
    return str(value).strip().upper() if value else None


class OfferBiddingBlock(UniversalBlock):
    """Deterministic offer placement, counter, accept/decline and ranking."""

    name = "offer_bidding"
    version = "1.0.0"
    description = (
        "Deterministic task-marketplace bidding: provider offers, customer "
        "accept/decline/counter, budget guards, and an auditable weighted "
        "ranking of open offers. Keeps the offers from call to call. An offer "
        "placed with its customer_id is decided by that customer alone; a "
        "counter is decided by the offer's provider, never by the side that "
        "made it. Accepting one offer of a task declines its other open offers."
    )
    layer = 3
    tags = ["domain", "marketplace", "task", "bidding", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {
    }
    OPERATIONS = ("place", "accept", "decline", "counter", "rank", "status")
    #: What the product may set for every call: score_weights, max_offer_amount.
    TERMS = ("score_weights", "max_offer_amount")
    keeps = ("offers", "task_offers")
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # offer_id -> record
        self.offers: Dict[str, Dict[str, Any]] = {}
        # task_id -> [offer_id, ...]
        self.task_offers: Dict[str, List[str]] = {}

    # ------------------------------------------------------------------ api
    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        merged = _together(params, data)
        operation = merged.get("operation") or merged.get("action") or "place"

        try:
            merged.update(terms(data, params, self.config, self.TERMS))
            if operation == "place":
                return self._place(merged)
            if operation == "accept":
                return self._decide(merged, "accepted")
            if operation == "decline":
                return self._decide(merged, "declined")
            if operation == "counter":
                return self._counter(merged)
            if operation == "rank":
                return self._rank(merged)
            if operation == "status":
                return self._status(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": ["place", "accept", "decline", "counter", "rank", "status"],
        }

    # -------------------------------------------------------------- helpers
    def _require(self, data: Dict[str, Any], keys: List[str]) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return key
        return None

    def _num(self, value: Any, field: str) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            raise ValueError(f"{field}: must be a number")
        if isinstance(value, bool) or not math.isfinite(number):
            raise ValueError(f"{field}: must be a number")
        if number < 0:
            raise ValueError(f"{field}: must be >= 0")
        return number

    def _score_offer(self, offer: Dict[str, Any], task: Dict[str, Any], weights: Dict[str, float]) -> Dict[str, Any]:
        budget = task.get("budget") or {}
        amount = offer["amount"]
        if budget and budget.get("max"):
            price_fit = 1.0 if amount <= budget["max"] else max(0.0, 1.0 - (amount - budget["max"]) / budget["max"])
        else:
            price_fit = 1.0
        credibility = min(max(0.5 if offer.get("credibility") is None else offer["credibility"], 0.0), 1.0)
        distance = offer.get("distance_km")
        distance_score = 1.0 if distance is None else max(0.0, 1.0 - float(distance) / 50.0)
        response = offer.get("response_hours")
        response_score = 1.0 if response is None else max(0.0, 1.0 - float(response) / 72.0)
        total = (
            weights["price_fit"] * price_fit
            + weights["credibility"] * credibility
            + weights["distance"] * distance_score
            + weights["response"] * response_score
        )
        return {
            "score": round(total, 4),
            "components": {
                "price_fit": round(price_fit, 4),
                "credibility": round(credibility, 4),
                "distance": round(distance_score, 4),
                "response": round(response_score, 4),
            },
            # what the offer did not say counts as shown under components
            "not_given": [name for name in ("credibility", "distance_km", "response_hours") if offer.get(name) is None],
        }

    # ----------------------------------------------------------- operations
    def _place(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["task_id", "provider_id", "amount"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        try:
            amount = self._num(data["amount"], "amount")
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}
        if amount <= 0:
            return {"status": "error", "error": "amount: must be positive"}

        task = data.get("task") or {}
        budget = task.get("budget") or {}
        currency = _currency(data.get("currency"))
        most = data.get("max_offer_amount")
        if most is not None and amount > self._num(most, "max_offer_amount"):
            return {"status": "error", "error": "offer_exceeds_limit", "max_offer_amount": most}
        if budget.get("currency") and _currency(budget["currency"]) != currency:
            return {"status": "error", "error": f"currency_mismatch: the budget is in {budget['currency']}, the offer in {currency or 'no stated currency'}"}
        if budget.get("max") is not None and amount > budget["max"] * 1.5:
            return {
                "status": "error",
                "error": "offer_exceeds_budget",
                "budget_max": budget["max"],
            }

        offer_id = data.get("offer_id") or f"{data['task_id']}:{data['provider_id']}"
        taken = self._accepted(data["task_id"])
        if taken is not None and taken != offer_id:
            return {"status": "error", "error": "task_already_accepted", "accepted_offer_id": taken}
        existing = self.offers.get(offer_id)
        if existing is not None:
            if existing["state"] in ("accepted", "declined"):
                return {
                    "status": "error",
                    "error": f"offer_already_{existing['state']}",
                }
            if (existing["history"][0]["amount"], existing["currency"]) != (amount, currency):
                return {
                    "status": "error", "error": "offer_already_open", "amount": existing["amount"], "currency": existing["currency"],
                    "detail": "this provider's offer stands at another amount; counter it",
                }
            # where the offer stands now, not where it stood when it was placed
            budget_max = budget["max"] if budget.get("max") is not None else existing.get("budget_max")
            over = existing["public"]["over_budget"] if budget_max is None else existing["amount"] > budget_max
            return {**existing["public"], "amount": existing["amount"], "state": existing["state"], "over_budget": over, "idempotent": True}

        record = {
            "offer_id": offer_id,
            "task_id": data["task_id"],
            "provider_id": data["provider_id"],
            "amount": amount,
            "currency": currency,
            "customer_id": data.get("customer_id"),
            "budget_max": budget.get("max"),
            "state": "open",
            "history": [{"event": "place", "amount": amount}],
            "credibility": None if data.get("credibility") is None else self._num(data["credibility"], "credibility"),
            "distance_km": data.get("distance_km"),
            "response_hours": data.get("response_hours"),
        }
        public = {
            "status": "success",
            "operation": "place",
            "offer_id": offer_id,
            "task_id": data["task_id"],
            "provider_id": data["provider_id"],
            "amount": amount,
            "currency": currency,
            "over_budget": bool(budget.get("max") is not None and amount > budget["max"]),
            "state": "open",
        }
        record["public"] = public
        self.offers[offer_id] = record
        self.task_offers.setdefault(data["task_id"], []).append(offer_id)
        return public

    @staticmethod
    def _task(task_id: Any) -> str:
        """A task's id as one text, however it was sent: 77, 77.0 and "77" are one task, and so are 1 and true."""
        if isinstance(task_id, bool) or (isinstance(task_id, float) and task_id.is_integer()):
            task_id = int(task_id)
        return str(task_id)

    def _accepted(self, task_id: Any) -> Optional[str]:
        """The offer of the task that was accepted, or None."""
        task = self._task(task_id)
        return next((one for one, record in self.offers.items() if self._task(record["task_id"]) == task and record["state"] == "accepted"), None)

    def _decide(self, data: Dict[str, Any], target: str) -> Dict[str, Any]:
        try:
            record = self.offers.get(data.get("offer_id"))
        except TypeError:  # an id that cannot be a key names no offer
            record = None
        if record is not None and record["state"] in TERMINAL_OFFER_STATES:
            return {
                "status": "error",
                "error": f"invalid_transition: offer already {record['state']}",
            }
        # The side that did not make the last move decides: the provider a counter, else the customer.
        side = "provider_id" if record is not None and record["state"] == "countered" else "customer_id"
        missing = self._require(data, ["offer_id", side])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        if record is None:
            return {"status": "error", "error": "offer_not_found", "offer_id": data["offer_id"]}
        if side == "provider_id" and record["provider_id"] != data["provider_id"]:
            return {"status": "error", "error": "not_your_move: the customer countered this offer; its provider accepts or declines it",
                    "offer_id": data["offer_id"]}
        if side == "customer_id" and record.get("customer_id") is not None and record["customer_id"] != data["customer_id"]:
            return {"status": "error", "error": "not_the_customer_of_this_offer", "offer_id": data["offer_id"]}
        declined: List[str] = []
        if target == "accepted":
            declined = [one for one, other in self.offers.items() if self._task(other["task_id"]) == self._task(record["task_id"])
                        and one != data["offer_id"] and other["state"] in ("open", "countered")]
            for one in declined:
                self.offers[one]["state"] = "declined"
                self.offers[one]["history"].append({"event": "declined", "because": f"offer {data['offer_id']} was accepted"})
        record["state"] = target
        record["history"].append({"event": target, side: data[side]})
        return {
            "status": "success",
            "operation": target,
            "offer_id": data["offer_id"],
            "state": target,
            "amount": record["amount"],
            "currency": record["currency"],
            **({"declined_offer_ids": declined} if target == "accepted" else {}),
        }

    def _counter(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["offer_id", "customer_id", "amount"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        try:
            amount = self._num(data["amount"], "amount")
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}
        if amount <= 0:
            return {"status": "error", "error": "amount: must be positive"}
        record = self.offers.get(data["offer_id"])
        if record is None:
            return {"status": "error", "error": "offer_not_found", "offer_id": data["offer_id"]}
        if record.get("customer_id") is not None and record["customer_id"] != data["customer_id"]:
            return {"status": "error", "error": "not_the_customer_of_this_offer", "offer_id": data["offer_id"]}
        if record["state"] in TERMINAL_OFFER_STATES:
            return {
                "status": "error",
                "error": f"invalid_transition: offer already {record['state']}",
            }
        if data.get("currency") and _currency(data["currency"]) != record["currency"]:
            return {"status": "error", "error": f"currency_mismatch: the offer is in {record['currency'] or 'no stated currency'}"}
        most = data.get("max_offer_amount")
        if most is not None and amount > self._num(most, "max_offer_amount"):
            return {"status": "error", "error": "offer_exceeds_limit", "max_offer_amount": most}
        old_amount = record["amount"]
        record["amount"] = amount
        record["state"] = "countered"
        record["history"].append({"event": "counter", "from": old_amount, "to": amount})
        return {
            "status": "success",
            "operation": "counter",
            "offer_id": data["offer_id"],
            "state": "countered",
            "previous_amount": old_amount,
            "amount": amount,
            "currency": record["currency"],
        }

    def _rank(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["task_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        task = data.get("task") or {}
        weights = data.get("score_weights") or DEFAULT_WEIGHTS
        if set(weights) != set(DEFAULT_WEIGHTS):
            return {"status": "error", "error": f"score_weights must name {', '.join(DEFAULT_WEIGHTS)}"}
        still_open = [offer_id for offer_id in self.task_offers.get(data["task_id"], []) if self.offers[offer_id]["state"] in ("open", "countered")]
        currencies = {self.offers[offer_id]["currency"] for offer_id in still_open}
        if (task.get("budget") or {}).get("currency"):
            currencies.add(_currency(task["budget"]["currency"]))
        if len(currencies) > 1:
            return {"status": "error", "error": "currency_mismatch: amounts in different currencies are not ranked against each other: "
                    + ", ".join(sorted(str(c or "not stated") for c in currencies))}
        ranked: List[Dict[str, Any]] = []
        for offer_id in still_open:
            record = self.offers[offer_id]
            scoring = self._score_offer(record, task, weights)
            ranked.append(
                {
                    "offer_id": offer_id,
                    "provider_id": record["provider_id"],
                    "amount": record["amount"],
                    "state": record["state"],
                    **scoring,
                }
            )
        ranked.sort(key=lambda r: r["score"], reverse=True)
        return {
            "status": "success",
            "operation": "rank",
            "task_id": data["task_id"],
            "currency": next(iter(currencies), None),
            "weights": weights,
            "weights_from": "the product" if data.get("score_weights") else "this block's own; set score_weights for the product's",
            "ranked": ranked,
            "count": len(ranked),
        }

    def _status(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["offer_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        record = self.offers.get(data["offer_id"])
        if record is None:
            return {"status": "error", "error": "offer_not_found", "offer_id": data["offer_id"]}
        return {
            "status": "success",
            "operation": "status",
            "offer_id": data["offer_id"],
            "task_id": record["task_id"],
            "provider_id": record["provider_id"],
            "state": record["state"],
            "amount": record["amount"],
            "currency": record["currency"],
            "history": record["history"],
        }
