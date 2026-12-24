"""Market Data — quotes of two providers in one shape + alert evaluation,
ported from <private-repo> ``stockPriceService.ts`` and ``alertService.ts``.
NEVER the backtest.

The donor's axios/prisma layers are not ported: nothing is fetched here. The
caller hands in what a provider answered (Twelve Data or Alpha Vantage) and
gets it in one shape; alerts (ABOVE / BELOW / EQUALS) are held against the
quotes the caller gives. ``provider_order`` is the order the donor asks them
in, a list for the caller.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from app.core.own_answer import own_answer
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "market_data", "status": status, "result": result, "error": error, "detail": detail}


_PROVIDER_ORDER = ["twelvedata", "alphavantage", "cached"]


def _number(value: Any, name: str) -> float:
    try:
        number = math.nan if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        number = math.nan
    if not math.isfinite(number):
        raise ValueError(f"{name} must be a number" + (", and is missing" if value is None else f", not {str(value)[:40]!r}"))
    return number


def normalize_twelvedata(data: Dict[str, Any]) -> Dict[str, Any]:
    if str(data.get("status", "")).lower() == "error":
        raise ValueError(str(data.get("message", "provider error")))
    return {
        "provider": "twelvedata",
        "ticker": str(data.get("symbol", "")).upper(),
        "price": _number(data.get("close"), "close"),
        "change": _number(data.get("change"), "change"),
        "change_percent": _number(data.get("percent_change"), "percent_change"),
        "volume": int(data.get("volume") or 0),
    }


def normalize_alphavantage(data: Dict[str, Any]) -> Dict[str, Any]:
    quote = data.get("Global Quote") or {}
    if not quote:
        raise ValueError("no data available from provider")
    return {
        "provider": "alphavantage",
        "ticker": str(quote.get("01. symbol", "")).upper(),
        "price": _number(quote.get("05. price"), "05. price"),
        "change": _number(quote.get("09. change"), "09. change"),
        "change_percent": _number(str(quote.get("10. change percent", "0")).replace("%", ""), "10. change percent"),
        "volume": int(quote.get("06. volume") or 0),
    }


def evaluate_alert(condition: str, value: float, current_price: float) -> bool:
    condition = str(condition).upper()
    if condition == "ABOVE":
        return current_price > value
    if condition == "BELOW":
        return current_price < value
    if condition == "EQUALS":
        return abs(current_price - value) < 0.01
    raise ValueError(f"there is no condition {condition[:40]!r}: ABOVE, BELOW or EQUALS")


class MarketDataBlock(UniversalBlock):
    """Market data ported from <private-repo>: two providers' quotes in one shape
    + alert evaluation. It fetches nothing."""

    name = "market_data"
    version = "1.0.0"
    description = (
        "Puts a quote that the caller got from Twelve Data or Alpha Vantage into one shape, and "
        "holds alerts (ABOVE/BELOW/EQUALS a value) against the quotes the caller gives; an alert "
        "without a quote is named. It fetches nothing and has no failover: provider_order is only "
        "the order to ask them in. NEVER the backtest."
    )
    one_call = True
    layer = 3
    tags = ["market-data", "finance", "<private-repo>", "alerts"]
    requires = []

    default_config = {"provider_order": _PROVIDER_ORDER}

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "evaluate_alerts", "alerts": [{"ticker": "AAPL", "condition": "ABOVE", "value": 250}], "quotes": {"AAPL": 251.2}}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    @only_what_is_said
    async def process(self, input_data, params=None):
        payload = input_data if isinstance(input_data, dict) else {}
        action = str(payload.get("action", "evaluate_alerts")).lower()
        try:
            if action == "normalize":
                provider = str(payload.get("provider", "twelvedata")).lower()
                data = payload.get("data") or {}
                if provider == "twelvedata":
                    return _envelope("ok", normalize_twelvedata(data))
                if provider == "alphavantage":
                    return _envelope("ok", normalize_alphavantage(data))
                return _envelope("error", error=f"unknown provider: {provider}", detail={"known": ["twelvedata", "alphavantage"]})
            if action in ("evaluate_alerts", "alerts"):
                alerts = payload.get("alerts")
                quotes = payload.get("quotes")
                if not isinstance(alerts, list) or not alerts or not all(isinstance(a, dict) for a in alerts):
                    return _envelope("error", error="alerts must be a list of objects {ticker, condition, value}, with at least one")
                if not isinstance(quotes, dict) or not quotes:
                    return _envelope("error", error="quotes must be an object of ticker and price, with at least one")
                prices = {str(name).strip().upper(): value for name, value in quotes.items()}
                triggered: List[Dict[str, Any]] = []
                without: List[str] = []
                for at, alert in enumerate(alerts):
                    ticker = str(alert.get("ticker") or "").strip().upper()
                    if not ticker:
                        return _envelope("error", error=f"alerts[{at}] names no ticker")
                    value = _number(alert.get("value"), f"alerts[{at}].value")
                    # The condition is read also where there is no quote: a wrong one is never passed over.
                    current = _number(prices[ticker], f"the quote of {ticker}") if ticker in prices else math.nan
                    goes_off = evaluate_alert(str(alert.get("condition", "")), value, current)
                    if ticker not in prices:
                        without.append(ticker)
                    elif goes_off:
                        triggered.append({"ticker": ticker, "condition": alert.get("condition"), "value": alert.get("value"), "current_price": current})
                return _envelope("ok", {"triggered": triggered, "count": len(triggered), "alerts": len(alerts),
                                        **({"without_a_quote": without} if without else {})})
            if action in ("provider_order", "order"):
                return _envelope("ok", {"provider_order": list(self.default_config["provider_order"])})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["normalize", "evaluate_alerts", "provider_order"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return await own_answer(self, input_data, params)
