"""Vendor Catalog - deterministic food-delivery catalog and search.

The delivery marketplace's catalog primitive: vendor registration with
service areas, item management with exact Decimal pricing, availability
toggles, keyword/category/budget search, and status snapshots. Vendors and
items are kept in a file under DATA_DIR (or ``store_path``). Inactive vendors
cannot list or search; every refusal names the reason.

Prices are Decimal and never float, and carry the currency they were given
in; a budget is compared with prices of its own currency only. An id that is
there already is not given to something else; category values are a closed set so cross-block filtering stays consistent.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Any, Dict, List, Optional

from app.core.money_steps import exact
from app.core.product_says import number
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

CATEGORIES = ("food", "grocery", "pharmacy", "retail", "other")


def money(value: Any, currency: Optional[str]) -> Decimal:
    """A price as it was said, in its currency's own decimals; a finer one is refused, not rounded. Where no currency is
    said, it keeps the decimals it came with."""
    price = number(value, "price")
    if currency:
        return exact(price, currency, "price")
    return price if price.as_tuple().exponent < -2 else price.quantize(Decimal("0.01"))


class VendorCatalogBlock(UniversalBlock):
    """Deterministic vendor/item catalog with search and availability."""

    name = "vendor_catalog"
    version = "1.0.0"
    description = (
        "Deterministic delivery catalog: vendor registration with service "
        "areas, item management with exact Decimal pricing, availability "
        "toggles, keyword/category/budget search, and status snapshots. "
        "Inactive vendors cannot list items. Kept in a file under DATA_DIR. "
        "A price keeps its currency; a budget meets only prices of its own currency."
    )
    layer = 3
    tags = ["domain", "marketplace", "catalog", "delivery", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    keeps = ("vendors", "items")
    one_call = True
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # vendor_id -> record
        self.vendors: Dict[str, Dict[str, Any]] = {}
        # item_id -> record
        self.items: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------ api
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        merged = {**(input_data if isinstance(input_data, dict) else {}), **{k: v for k, v in (params or {}).items() if v is not None}}
        operation = merged.get("operation") or merged.get("action") or "register_vendor"

        try:
            if operation == "register_vendor":
                return self._register_vendor(merged)
            if operation == "add_item":
                return self._add_item(merged)
            if operation == "list_items":
                return self._list_items(merged)
            if operation == "search_items":
                return self._search_items(merged)
            if operation == "set_availability":
                return self._set_availability(merged)
            if operation == "status":
                return self._status(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": [
                "register_vendor", "add_item", "list_items",
                "search_items", "set_availability", "status",
            ],
        }

    # -------------------------------------------------------------- helpers
    def _require(self, data: Dict[str, Any], keys: List[str]) -> Optional[str]:
        for key in keys:
            value = data.get(key)
            if value is None or (isinstance(value, str) and not value.strip()):
                return key
        return None

    @staticmethod
    def _flag(data: Dict[str, Any], name: str) -> bool:
        value = data.get(name, True)
        if not isinstance(value, bool):
            raise ValueError(f"{name}: true or false, not {value!r}")
        return value

    @staticmethod
    def _currency(data: Dict[str, Any]) -> Optional[str]:
        said = data.get("currency")
        if said is None:
            return None
        if not isinstance(said, str) or not said.strip():
            raise ValueError("currency: a code such as the price is given in")
        return said.strip().upper()

    @staticmethod
    def _shown(record: Dict[str, Any]) -> Dict[str, Any]:
        return {k: v for k, v in record.items() if k != "public"}

    def _again(self, existing: Dict[str, Any], record: Dict[str, Any]) -> Dict[str, Any]:
        """The same registration again is no error; another one under the same id is."""
        other = sorted(k for k, v in record.items() if existing.get(k) != v)
        if other:
            return {"status": "error", "error": f"this id is registered already with other values: {', '.join(other)}; nothing was changed",
                    "registered": self._shown(existing)}
        return {**existing["public"], "idempotent": True}

    # ----------------------------------------------------------- operations
    def _register_vendor(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["vendor_id", "name"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        if not isinstance(data["name"], str):
            return {"status": "error", "error": "name: a text"}
        categories = data.get("categories") or []
        if not isinstance(categories, list) or not categories:
            return {"status": "error", "error": "categories: non-empty list required"}
        if any(c not in CATEGORIES for c in categories):
            return {
                "status": "error",
                "error": f"categories: closed set {list(CATEGORIES)}",
            }
        try:
            radius = None if data.get("service_radius_km") is None else float(data["service_radius_km"])
        except (TypeError, ValueError):
            return {"status": "error", "error": "service_radius_km: must be a number"}
        if radius is not None and not 0 < radius < float("inf"):
            return {"status": "error", "error": "service_radius_km: must be positive"}

        record = {
            "vendor_id": data["vendor_id"],
            "name": data["name"],
            "categories": list(categories),
            "service_radius_km": radius,
            "active": self._flag(data, "active"),
        }
        existing = self.vendors.get(data["vendor_id"])
        if existing is not None:
            return self._again(existing, record)
        public = {
            "status": "success",
            "operation": "register_vendor",
            "vendor_id": data["vendor_id"],
            "name": data["name"],
            "categories": record["categories"],
            "service_radius_km": radius,
        }
        record["public"] = public
        self.vendors[data["vendor_id"]] = record
        return public

    def _add_item(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["vendor_id", "item_id", "name", "price"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        vendor = self.vendors.get(data["vendor_id"])
        if vendor is None:
            return {"status": "error", "error": "vendor_not_found"}
        if not vendor["active"]:
            return {"status": "error", "error": "vendor_inactive"}
        if not isinstance(data["name"], str):
            return {"status": "error", "error": "name: a text"}
        currency = self._currency(data)
        price = money(data["price"], currency)
        if price <= 0:
            return {"status": "error", "error": "price: must be positive"}
        category = data.get("category") or "other"
        if category not in CATEGORIES:
            return {"status": "error", "error": f"category: closed set {list(CATEGORIES)}"}

        record = {
            "item_id": data["item_id"],
            "vendor_id": data["vendor_id"],
            "name": data["name"],
            "price": price,
            "currency": currency,
            "category": category,
            "available": self._flag(data, "available"),
        }
        existing = self.items.get(data["item_id"])
        if existing is not None:
            return self._again(existing, record)
        public = {
            "status": "success",
            "operation": "add_item",
            "item_id": data["item_id"],
            "vendor_id": data["vendor_id"],
            "price": str(price),
            "currency": record["currency"],
        }
        record["public"] = public
        self.items[data["item_id"]] = record
        return public

    def _list_items(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["vendor_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        vendor = self.vendors.get(data["vendor_id"])
        if vendor is None:
            return {"status": "error", "error": "vendor_not_found"}
        items = [self._shown(i) for i in self.items.values() if i["vendor_id"] == data["vendor_id"]]
        return {
            "status": "success",
            "operation": "list_items",
            "vendor_id": data["vendor_id"],
            "items": items,
            "count": len(items),
        }

    def _search_items(self, data: Dict[str, Any]) -> Dict[str, Any]:
        keyword = (data.get("keyword") or "").strip().lower()
        category = data.get("category")
        if category is not None and category not in CATEGORIES:
            return {"status": "error", "error": f"category: closed set {list(CATEGORIES)}"}
        price_max = data.get("price_max")
        if price_max is not None:
            price_max = number(price_max, "price_max")
        currency = self._currency(data)
        results: List[Dict[str, Any]] = []
        other_currency: List[str] = []
        for item in self.items.values():
            vendor = self.vendors.get(item["vendor_id"])
            if vendor is None or not vendor["active"] or not item["available"]:
                continue
            if category and item["category"] != category:
                continue
            if keyword and keyword not in str(item["name"]).lower():
                continue
            if currency is not None or price_max is not None:
                if item["currency"] != currency:
                    other_currency.append(item["item_id"])
                    continue
            if price_max is not None and item["price"] > price_max:
                continue
            results.append(self._shown(item))
        return {
            "status": "success",
            "operation": "search_items",
            "results": results,
            "count": len(results),
            "currency": currency,
            # Priced in another currency, or in none that was said: not weighed against the budget.
            **({"not_compared": other_currency} if other_currency else {}),
        }

    def _set_availability(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["item_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        item = self.items.get(data["item_id"])
        if item is None:
            return {"status": "error", "error": "item_not_found"}
        if data.get("vendor_id") is not None and data["vendor_id"] != item["vendor_id"]:
            return {"status": "error", "error": "item_not_found", "vendor_id": data["vendor_id"]}
        if "available" not in data:
            return {"status": "error", "error": "missing_required_input: available"}
        item["available"] = self._flag(data, "available")
        return {
            "status": "success",
            "operation": "set_availability",
            "item_id": data["item_id"],
            "available": item["available"],
        }

    def _status(self, data: Dict[str, Any]) -> Dict[str, Any]:
        missing = self._require(data, ["vendor_id"])
        if missing:
            return {"status": "error", "error": f"missing_required_input: {missing}"}
        vendor = self.vendors.get(data["vendor_id"])
        if vendor is None:
            return {"status": "error", "error": "vendor_not_found"}
        item_count = sum(
            1 for i in self.items.values() if i["vendor_id"] == data["vendor_id"]
        )
        available_count = sum(
            1 for i in self.items.values()
            if i["vendor_id"] == data["vendor_id"] and i["available"]
        )
        return {
            "status": "success",
            "operation": "status",
            "vendor_id": data["vendor_id"],
            "name": vendor["name"],
            "active": vendor["active"],
            "categories": vendor["categories"],
            "service_radius_km": vendor["service_radius_km"],
            "item_count": item_count,
            "available_count": available_count,
        }
