"""Pricing Surge - deterministic fare quotes with demand-based surge tiers.

The rideshare/delivery pricing core: base fare plus distance/time
components, a tiered surge multiplier derived from the caller-supplied
demand/supply ratio, hard caps, and fully decomposed auditable totals.
Exact Decimal money math (ROUND_HALF_UP), no network, no filesystem.

The fares, the surge tiers, the cap and the currency are the product's: said
beside the input or in the config they are not the request's to change, and
none of them is built in. They are reported with every quote, so a price can
always be re-derived from its own breakdown.
"""

from __future__ import annotations

from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Dict, List, Optional, Tuple

from app.core.product_says import number, terms
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

CENT = Decimal("0.01")

FARES = ("base_fare", "per_km", "per_min", "currency")
TERMS = (*FARES, "surge_tiers", "max_multiplier")


def _not_negative(value: Any, name: str) -> Decimal:
    found = number(value, name)
    if found < 0:
        raise ValueError(f"{name} must not be negative")
    return found


class PricingSurgeBlock(UniversalBlock):
    """Deterministic fare quoting with tiered surge multipliers."""

    name = "pricing_surge"
    version = "1.0.0"
    description = (
        "Deterministic marketplace pricing: base fare plus distance/time "
        "components, tiered surge multiplier from a caller-supplied "
        "demand/supply ratio with hard caps, and decomposed auditable "
        "totals in exact Decimal math. The fares, the tiers, the cap and the "
        "currency are the product's; none is built in."
    )
    layer = 3
    tags = ["domain", "marketplace", "pricing", "surge", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    #: base_fare, per_km, per_min and currency; surge_tiers ([[ratio floor, multiplier], ...]) and max_multiplier: the
    #: product's, given in the config or beside the input.
    default_config: Dict[str, Any] = {}
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)

    # ------------------------------------------------------------------ api
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        merged = {**params, **data}
        operation = merged.get("operation") or merged.get("action") or "quote"

        try:
            merged.update(terms(data, params, self.config, TERMS))
            if operation == "quote":
                return self._quote(merged)
            if operation == "surge":
                return self._surge(merged)
            if operation == "tiers":
                return self._tiers(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": ["quote", "surge", "tiers"],
        }

    # -------------------------------------------------------------- helpers
    def _require(self, data: Dict[str, Any], keys: List[str]) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return key
        return None

    def _ask(self, data: Dict[str, Any], names: Tuple[str, ...]) -> None:
        missing = [name for name in names if data.get(name) is None]
        if missing:
            raise ValueError(f"missing_required_input: {', '.join(missing)} (the product's to set; none is built in)")

    def _table(self, data: Dict[str, Any]) -> List[Tuple[Decimal, Decimal]]:
        try:
            tiers = [(_not_negative(t["floor"], "floor"), _not_negative(t["multiplier"], "multiplier")) if isinstance(t, dict)
                     else (_not_negative(t[0], "floor"), _not_negative(t[1], "multiplier")) for t in data["surge_tiers"]]
        except (TypeError, KeyError, IndexError):
            raise ValueError("surge_tiers must be a list of [ratio floor, multiplier]") from None
        return sorted(tiers)

    def _tier_for_ratio(self, ratio: Decimal, data: Dict[str, Any]) -> Decimal:
        self._ask(data, ("surge_tiers",))
        multiplier = Decimal("1.00")
        for floor, mult in self._table(data):
            if ratio >= floor:
                multiplier = mult
        cap = data.get("max_multiplier")
        return multiplier if cap is None else min(multiplier, _not_negative(cap, "max_multiplier"))

    # ----------------------------------------------------------- operations
    def _surge(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["demand_supply_ratio"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        try:
            ratio = number(data["demand_supply_ratio"], "demand_supply_ratio")
        except ValueError:
            return {"status": "error", "error": "demand_supply_ratio: must be a number"}
        if ratio < 0:
            return {"status": "error", "error": "demand_supply_ratio: must be >= 0"}
        multiplier = self._tier_for_ratio(ratio, data)
        return {
            "status": "success",
            "operation": "surge",
            "demand_supply_ratio": float(ratio),
            "multiplier": str(multiplier),
            "surging": multiplier > Decimal("1.00"),
        }

    def _quote(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["distance_km", "duration_min"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        try:
            distance_km = number(data["distance_km"], "distance_km")
            duration_min = number(data["duration_min"], "duration_min")
            ratio = None if data.get("demand_supply_ratio") is None else number(data["demand_supply_ratio"], "demand_supply_ratio")
        except ValueError:
            return {"status": "error", "error": "distance_km, duration_min, demand_supply_ratio: numbers required"}
        if distance_km < 0 or duration_min < 0 or (ratio or 0) < 0:
            return {"status": "error", "error": "distance/duration/ratio must be >= 0"}

        self._ask(data, FARES)
        base = _not_negative(data["base_fare"], "base_fare").quantize(CENT, rounding=ROUND_HALF_UP)
        per_km, per_min = _not_negative(data["per_km"], "per_km"), _not_negative(data["per_min"], "per_min")
        currency = str(data["currency"]).strip().upper()
        if len(currency) != 3 or not currency.isalpha():
            raise ValueError("currency must be a three-letter code")
        distance_fee = (per_km * distance_km).quantize(CENT, rounding=ROUND_HALF_UP)
        time_fee = (per_min * duration_min).quantize(CENT, rounding=ROUND_HALF_UP)
        subtotal = (base + distance_fee + time_fee).quantize(CENT, rounding=ROUND_HALF_UP)

        multiplier = Decimal("1.00") if ratio is None else self._tier_for_ratio(ratio, data)
        surge_amount = (subtotal * (multiplier - Decimal("1.00"))).quantize(CENT, rounding=ROUND_HALF_UP)
        total = (subtotal + surge_amount).quantize(CENT, rounding=ROUND_HALF_UP)

        return {
            "status": "success",
            "operation": "quote",
            "currency": currency,
            "breakdown": {
                "base_fare": str(base),
                "distance_fee": str(distance_fee),
                "time_fee": str(time_fee),
                "subtotal": str(subtotal),
                "multiplier": str(multiplier),
                "surge_amount": str(surge_amount),
            },
            "total": str(total),
            "terms": {name: data.get(name) for name in TERMS},
            "inputs": {
                "distance_km": float(distance_km),
                "duration_min": float(duration_min),
                "demand_supply_ratio": None if ratio is None else float(ratio),
            },
        }

    def _tiers(self, data: Dict[str, Any]) -> Dict[str, Any]:
        self._ask(data, ("surge_tiers",))
        return {
            "status": "success",
            "operation": "tiers",
            "surge_tiers": [{"floor": float(floor), "multiplier": str(mult)} for floor, mult in self._table(data)],
            **{name: None if data.get(name) is None else str(data[name]) for name in ("max_multiplier", *FARES)},
        }
