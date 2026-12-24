"""OpenBox Scoring — multi-factor stock scoring engine, ported from
<private-repo> ``src/services/openbox/engine.ts``.

Ported exactly: the 9-point Piotroski F-score (ROA positive and
improving, CFO positive and above net income, leverage falling, current
ratio rising, share count not rising, margin improving, turnover
improving) with safe division. NEVER the backtest. No network — the
engine scores statement dicts only. A figure that is missing or is no
number is refused by its name: taken as 0 it would change the score.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional

from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "openbox_scoring", "status": status, "result": result, "error": error, "detail": detail}


#: What the score is worked from, by statement. The cash flow's figure goes by two names.
_INCOME = ("net_income", "operating_income", "total_revenue")
_BALANCE = ("total_assets", "total_liabilities", "total_current_assets", "total_current_liabilities", "common_stock_shares_outstanding")
_CASH = ("total_cash_from_operating_activities", "operating_cashflow")
STATEMENTS = {"curr_inc": _INCOME, "prev_inc": _INCOME, "curr_bs": _BALANCE, "prev_bs": _BALANCE, "cashflow": _CASH}


def _figure(value: Any) -> Optional[float]:
    try:
        found = None if isinstance(value, bool) else float(value)
    except (TypeError, ValueError):
        return None
    return found if found is not None and math.isfinite(found) else None


def _num(value: Any) -> float:
    return _figure(value) or 0.0


def not_there(statements: Dict[str, Any]) -> List[str]:
    """Every figure the score needs that is missing or is no number, by name."""
    out = []
    for name, fields in STATEMENTS.items():
        said = statements.get(name)
        if not isinstance(said, dict):
            out.append(name)
        elif name == "cashflow":
            given = next((said[f] for f in fields if said.get(f) is not None), None)
            out += [f"{name}.{fields[0]}"] if _figure(given) is None else []
        else:
            out += [f"{name}.{f}" for f in fields if _figure(said.get(f)) is None]
    return out


def safe_divide(numerator: Any, denominator: Any) -> float:
    d = _num(denominator)
    if d == 0:
        return 0.0
    return _num(numerator) / d


def compute_piotroski(curr_inc, prev_inc, curr_bs, prev_bs, cashflow) -> int:
    if not curr_inc or not prev_inc or not curr_bs or not prev_bs:
        return 0
    score = 0
    curr_roa = safe_divide(curr_inc.get("net_income"), curr_bs.get("total_assets"))
    prev_roa = safe_divide(prev_inc.get("net_income"), prev_bs.get("total_assets"))
    if curr_roa > 0:
        score += 1
    if curr_roa > prev_roa:
        score += 1
    cf = cashflow or {}
    curr_cf = _num(next((cf[f] for f in _CASH if cf.get(f) is not None), None))
    if curr_cf > 0:
        score += 1
    if curr_cf > _num(curr_inc.get("net_income")):
        score += 1
    curr_leverage = safe_divide(curr_bs.get("total_liabilities"), curr_bs.get("total_assets"))
    prev_leverage = safe_divide(prev_bs.get("total_liabilities"), prev_bs.get("total_assets"))
    if curr_leverage < prev_leverage:
        score += 1
    curr_ratio = safe_divide(curr_bs.get("total_current_assets"), curr_bs.get("total_current_liabilities"))
    prev_ratio = safe_divide(prev_bs.get("total_current_assets"), prev_bs.get("total_current_liabilities"))
    if curr_ratio > prev_ratio:
        score += 1
    curr_shares = _num(curr_bs.get("common_stock_shares_outstanding"))
    prev_shares = _num(prev_bs.get("common_stock_shares_outstanding"))
    if curr_shares == 0 or prev_shares == 0 or curr_shares <= prev_shares:
        score += 1
    curr_margin = safe_divide(curr_inc.get("operating_income"), curr_inc.get("total_revenue"))
    prev_margin = safe_divide(prev_inc.get("operating_income"), prev_inc.get("total_revenue"))
    if curr_margin > prev_margin:
        score += 1
    curr_turnover = safe_divide(curr_inc.get("total_revenue"), curr_bs.get("total_assets"))
    prev_turnover = safe_divide(prev_inc.get("total_revenue"), prev_bs.get("total_assets"))
    if curr_turnover > prev_turnover:
        score += 1
    return score


class OpenboxScoringBlock(UniversalBlock):
    """Multi-factor stock scoring engine ported from <private-repo>."""

    name = "openbox_scoring"
    version = "1.0.0"
    description = (
        "Multi-factor stock scoring ported from <private-repo> openbox/engine.ts: "
        "the 9-point Piotroski F-score with safe division (ROA positive/improving, "
        "CFO positive and above net income, leverage falling, current ratio rising, "
        "share count not rising, margin and turnover improving). NEVER the backtest. "
        "No network — statement dicts only. A statement or figure that is missing, or no "
        "number, is refused by name."
    )
    layer = 3
    tags = ["finance", "scoring", "<private-repo>", "openbox"]
    requires = []
    one_call = True

    default_config = {}

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "score", "curr_inc": {"net_income": 10}, "prev_inc": {}, "curr_bs": {}, "prev_bs": {}, "cashflow": {}}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    @only_what_is_said
    async def process(self, input_data, params=None):
        payload = {**(params or {}), **input_data}
        action = str(payload.get("action", "score")).lower()
        try:
            if action == "score":
                missing = not_there(payload)
                if missing:
                    return _envelope("refused", error=f"missing, or no number: {', '.join(missing)}", detail={"missing": missing})
                score = compute_piotroski(*(payload[name] for name in STATEMENTS))
                return _envelope("ok", {"piotroski_score": score, "max": 9})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["score"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return await self.process(input_data, params)
