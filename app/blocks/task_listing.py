"""Task Listing - deterministic task-marketplace listing logic.

The Airtasker/GESMA core primitive: create and validate a task listing,
geo-qualify it against workers by haversine distance, filter listings by
category/budget/keyword, and scale the product's own price band. Pure Python,
no network; the listings are kept under DATA_DIR. All validation fails closed with an explicit
errors list; no partial listings are ever emitted.

The block knows no prices: a price band is given by the product with its
currency, unit and source, or none is suggested.
"""

from __future__ import annotations

import hashlib
import json
import math
from typing import Any, Dict, List, Optional, Tuple

from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind

CATEGORIES = [
    "cleaning", "delivery", "handyman", "admin", "gardening",
    "moving", "tutoring", "errands", "tech", "other",
]

MAX_TITLE = 140
MAX_DESCRIPTION = 5000
EARTH_RADIUS_KM = 6371.0


def haversine_km(lat1: float, lng1: float, lat2: float, lng2: float) -> float:
    """Great-circle distance in km between two (lat, lng) points."""
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp = math.radians(lat2 - lat1)
    dl = math.radians(lng2 - lng1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 2 * EARTH_RADIUS_KM * math.asin(math.sqrt(a))


def valid_lat(lat: float) -> bool:
    return isinstance(lat, (int, float)) and not isinstance(lat, bool) and -90.0 <= lat <= 90.0


def valid_lng(lng: float) -> bool:
    return isinstance(lng, (int, float)) and not isinstance(lng, bool) and -180.0 <= lng <= 180.0


def _figure(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and 0 <= value < math.inf


def _currency(value: Any) -> Optional[str]:
    return value.strip().upper() if isinstance(value, str) and value.strip() else None


class TaskListingBlock(UniversalBlock):
    """Deterministic task listing creation, geo-qualification and search."""

    name = "task_listing"
    version = "1.0.0"
    description = (
        "Deterministic task-marketplace listing logic: fail-closed creation "
        "and validation, haversine geo-qualification, category/budget/keyword "
        "filtering. Listings are kept under DATA_DIR. A budget is compared only "
        "with a budget_max in its own currency; the others are named. A price band "
        "is the product's (price_bands): the block has none of its own."
    )
    keeps = ("listings",)
    one_call = True
    layer = 3
    tags = ["domain", "marketplace", "task", "listing", "geo", "deterministic"]
    requires: List[str] = []
    author = "Cerebrum Team"
    default_config: Dict[str, Any] = {}
    OPERATIONS = ("create", "validate", "distance_match", "filter_search", "suggest_price_band")
    ui_schema = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.listings: Dict[str, Dict[str, Any]] = {}

    # ------------------------------------------------------------------ api
    @only_what_is_said
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        merged = {**params, **data}
        operation = merged.get("operation") or merged.get("action") or "create"

        try:
            if operation == "create":
                return self._create(merged)
            if operation == "validate":
                return self._validate(merged)
            if operation == "distance_match":
                return self._distance_match(merged)
            if operation == "filter_search":
                return self._filter_search(merged)
            if operation == "suggest_price_band":
                return self._suggest_price_band(merged)
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "operation": operation}

        return {
            "status": "error",
            "error": f"Unknown operation: {operation}",
            "available_operations": [
                "create", "validate", "distance_match", "filter_search", "suggest_price_band",
            ],
        }

    # -------------------------------------------------------------- helpers
    def _validate_payload(self, data: Dict[str, Any]) -> List[str]:
        errors: List[str] = []
        title = data.get("title")
        if not isinstance(title, str) or not title.strip():
            errors.append("title: required, non-empty string")
        elif len(title.strip()) > MAX_TITLE:
            errors.append(f"title: exceeds {MAX_TITLE} chars")
        description = data.get("description")
        if description is not None and (not isinstance(description, str) or len(description) > MAX_DESCRIPTION):
            errors.append(f"description: string <= {MAX_DESCRIPTION} chars")
        category = data.get("category")
        if not isinstance(category, str) or category not in CATEGORIES:
            errors.append(f"category: must be one of {CATEGORIES}")
        location = data.get("location") if isinstance(data.get("location"), dict) else {}
        has_coords = "lat" in location or "lng" in location
        if has_coords:
            lat, lng = location.get("lat"), location.get("lng")
            if not valid_lat(lat):
                errors.append("location.lat: float in [-90, 90]")
            if not valid_lng(lng):
                errors.append("location.lng: float in [-180, 180]")
        elif not (isinstance(location.get("address"), str) and location["address"].strip()):
            errors.append("location: provide lat+lng or a non-empty address")
        budget = data.get("budget")
        if budget is not None:
            if not isinstance(budget, dict):
                errors.append("budget: must be an object")
            else:
                bmin, bmax = budget.get("min"), budget.get("max")
                if not _figure(bmin):
                    errors.append("budget.min: number >= 0")
                if not _figure(bmax) or (_figure(bmin) and bmax < bmin):
                    errors.append("budget.max: number >= budget.min")
                if budget.get("currency") is not None and not _currency(budget["currency"]):
                    errors.append("budget.currency: a currency code")
        return errors

    def _listing_id(self, payload: Dict[str, Any]) -> str:
        canonical = json.dumps(payload, sort_keys=True, default=str)
        return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]

    # ----------------------------------------------------------- operations
    def _create(self, data: Dict[str, Any]) -> Dict[str, Any]:
        payload = data.get("listing") or data.get("payload")
        if not isinstance(payload, dict):
            payload = {
                "title": data.get("title"),
                "description": data.get("description"),
                "category": data.get("category"),
                "location": data.get("location"),
                "budget": data.get("budget"),
            }
        errors = self._validate_payload(payload)
        if errors:
            return {
                "status": "error",
                "error": "validation_failed",
                "errors": errors,
            }
        listing_id = data.get("listing_id") or self._listing_id(payload)
        record = {
            "listing_id": listing_id,
            "title": payload["title"].strip(),
            "description": payload.get("description") or "",
            "category": payload["category"],
            "location": payload["location"],
            "budget": payload.get("budget"),
            "status": "open",
        }
        there = self.listings.get(listing_id)
        if there is not None and there != record:
            return {"status": "error", "error": "listing_exists", "listing_id": listing_id}
        self.listings[listing_id] = record
        return {
            "status": "success",
            "operation": "create",
            "listing_id": listing_id,
            "listing": record,
        }

    def _validate(self, data: Dict[str, Any]) -> Dict[str, Any]:
        payload = data.get("listing") or data.get("payload") or data
        errors = self._validate_payload(payload if isinstance(payload, dict) else {})
        return {
            "status": "success",
            "operation": "validate",
            "valid": not errors,
            "errors": errors,
        }

    def _distance_match(self, data: Dict[str, Any]) -> Dict[str, Any]:
        worker = data.get("worker") if isinstance(data.get("worker"), dict) else {}
        wlat, wlng = worker.get("lat"), worker.get("lng")
        if not valid_lat(wlat) or not valid_lng(wlng):
            return {"status": "error", "error": "worker: valid lat/lng required"}
        try:
            radius_km = float(data.get("radius_km", 25.0))
        except (TypeError, ValueError):
            return {"status": "error", "error": "radius_km: must be a number"}
        if radius_km <= 0:
            return {"status": "error", "error": "radius_km: must be positive"}

        matched: List[Dict[str, Any]] = []
        nowhere = 0
        for listing in self.listings.values():
            loc = listing.get("location") or {}
            lat, lng = loc.get("lat"), loc.get("lng")
            if not valid_lat(lat) or not valid_lng(lng):
                nowhere += 1
                continue
            dist = haversine_km(wlat, wlng, float(lat), float(lng))
            if dist <= radius_km:
                matched.append({"listing_id": listing["listing_id"], "distance_km": round(dist, 3)})
        matched.sort(key=lambda m: m["distance_km"])
        return {
            "status": "success",
            "operation": "distance_match",
            "matched": matched,
            "count": len(matched),
            "radius_km": radius_km,
            "without_coordinates": nowhere,
        }

    def _filter_search(self, data: Dict[str, Any]) -> Dict[str, Any]:
        category = data.get("category")
        keyword = (data.get("keyword") or "").strip().lower()
        budget_max = data.get("budget_max")
        if budget_max is not None and not _figure(budget_max):
            return {"status": "error", "error": "budget_max: number >= 0"}
        currency = _currency(data.get("budget_currency"))
        not_compared: List[Dict[str, Any]] = []
        status = data.get("status") or "open"
        results: List[Dict[str, Any]] = []
        for listing in self.listings.values():
            if listing.get("status") != status:
                continue
            if category and listing.get("category") != category:
                continue
            if keyword and keyword not in listing.get("title", "").lower() and keyword not in listing.get("description", "").lower():
                continue
            if budget_max is not None:
                budget = listing.get("budget")
                if budget and _currency(budget.get("currency")) != currency:
                    not_compared.append({"listing_id": listing["listing_id"], "currency": budget.get("currency")})
                    continue
                if not budget or budget.get("min", float("inf")) > budget_max:
                    continue
            results.append(listing)
        return {
            "status": "success",
            "operation": "filter_search",
            "results": results,
            "count": len(results),
            # Budgets in another currency than budget_currency, or in none.
            **({"not_compared": not_compared} if not_compared else {}),
        }

    def _suggest_price_band(self, data: Dict[str, Any]) -> Dict[str, Any]:
        category = data.get("category")
        if category not in CATEGORIES:
            return {
                "status": "error",
                "error": f"category: must be one of {CATEGORIES}",
            }
        bands = data.get("price_bands")
        band = dict(bands[category]) if isinstance(bands, dict) and isinstance(bands.get(category), dict) else {}
        if not (_figure(band.get("min")) and _figure(band.get("max")) and all(isinstance(band.get(k), str) and band[k].strip() for k in ("currency", "unit", "source"))):
            return {
                "status": "error",
                "error": f"no price band for {category}: the product gives price_bands[{category!r}] with min, max, currency, unit and source",
            }
        duration = data.get("duration_hours")
        if duration is not None and band["unit"].strip().lower() == "hour":
            try:
                hours = float(duration)
            except (TypeError, ValueError):
                return {"status": "error", "error": "duration_hours: must be a number"}
            if hours > 0:
                band["min"] = round(band["min"] * hours, 2)
                band["max"] = round(band["max"] * hours, 2)
                band["unit"] = f"{hours:g} hours"
        return {
            "status": "success",
            "operation": "suggest_price_band",
            "category": category,
            "band": band,
        }
