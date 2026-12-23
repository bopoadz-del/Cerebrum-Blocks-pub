"""Recommendation Block - Data-driven recommendation generation from variance data.

One row is one thing that was measured: how far its cost is from the benchmark (``variance_pct``), how late it is
(``delay_days``), its ``test_result``, its ``risk_level`` or its carbon (``carbon_kgco2e``). A row is judged by every
measure it carries. A row without one is not judged and is named with the reason; when no row can be judged the call is
refused, so "no critical issues" is only ever said of figures that were looked at.

An amount is printed in the caller's own currency (``currency`` of the row, or of the call). ``cost_impact_usd`` is in
USD by its name. An amount without a currency is printed as that: no currency is assumed.
"""

import json
import logging
import os
from decimal import Decimal, InvalidOperation
from typing import Any, Dict, List, Optional, Tuple

from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)

#: Above each figure the severity named beside it; below the last one there is nothing to recommend.
_THRESHOLDS: Dict[str, Dict[str, Any]] = {
    "cost": {"field": "variance_pct", "above": [[20, "critical"], [10, "high"], [5, "medium"]], "either_way": True},
    "schedule": {"field": "delay_days", "above": [[30, "critical"], [14, "high"], [0, "medium"]]},
    "sustainability": {"field": "carbon_kgco2e", "above": [[10000, "medium"]]},
}
_WORDS: Dict[str, Dict[str, Any]] = {
    "quality": {"field": "test_result", "values": {"fail": "critical", "failed": "critical", "marginal": "medium",
                                                    "pass": None, "passed": None}},
    "safety": {"field": "risk_level", "values": {"critical": "critical", "high": "high", "medium": "medium", "low": None}},
}
_ICONS = {"cost": "💰", "schedule": "📅", "quality": "✅", "safety": "⚠️", "sustainability": "🌱"}


class _Unusable(ValueError):
    """A row holds a value that is not what its field needs."""


def _given(item: Dict, *names: str) -> Tuple[Optional[str], Any]:
    """The first of the fields that the row fills in; None and an empty text are not filled in."""
    for name in names:
        value = item.get(name)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            return name, value
    return None, None


def _number(item: Dict, *names: str) -> Optional[Decimal]:
    name, value = _given(item, *names)
    if name is None:
        return None
    try:
        number = None if isinstance(value, bool) else Decimal(str(value).strip())
    except InvalidOperation:
        number = None
    if number is None or not number.is_finite():
        raise _Unusable(f"{name} must be a number, not {value!r}")
    return number


def _plain(number: Optional[Decimal]) -> Any:
    if number is None:
        return None
    return int(number) if number == number.to_integral_value() else float(number)


def _amount(number: Decimal) -> str:
    """The amount as given, with its thousands grouped: nothing is rounded away."""
    return f"{int(number):,}" if number == number.to_integral_value() else f"{number:,f}"


class RecommendationTemplateBlock(UniversalBlock):
    name = "recommendation_template"
    version = "1.0.0"
    description = "Data-driven construction recommendation engine: variance data → severity-ranked recommendations + action items"
    layer = 3
    tags = ["domain", "construction", "recommendations", "analytics", "reporting"]
    requires = []

    default_config = {
        "max_recommendations": 20,
        "include_action_items": True,
        "custom_rules_env": "RECOMMENDATION_RULES_PATH",
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"variance_data": [{"item": "concrete_c30", "variance_pct": 18.5, "cost_impact_usd": 42000}]}',
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "recommendation_text", "type": "text", "label": "Recommendation"},
                {"name": "severity", "type": "text", "label": "Severity"},
                {"name": "action_items", "type": "list", "label": "Actions"},
            ],
        },
        "quick_actions": [
            {"icon": "📋", "label": "Analyze Variances", "prompt": "Generate recommendations from variance data"},
            {"icon": "⚠️", "label": "Critical Only", "prompt": "Show only critical recommendations"},
        ],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._custom_rules: Dict = {}
        self._rules_problem = ""
        self._load_custom_rules()

    def _load_custom_rules(self):
        env_path = os.environ.get(
            self.config.get("custom_rules_env", "RECOMMENDATION_RULES_PATH") if hasattr(self, "config") else "RECOMMENDATION_RULES_PATH",
            ""
        )
        if env_path and os.path.exists(env_path):
            try:
                with open(env_path, encoding="utf-8") as f:
                    rules = json.load(f)
                if not isinstance(rules, dict) or not all(
                        isinstance(v, dict) and isinstance(v.get("template"), str) for v in rules.values()):
                    raise ValueError("each rule must be a record with a template")
                self._custom_rules = rules
            except (OSError, ValueError) as exc:
                self._rules_problem = f"the custom rules could not be read and were not applied: {exc}"
                logger.warning("recommendation_template: %s", self._rules_problem)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data, refusal = self.input_object(input_data, "give {'variance_data': [{'item': ..., 'variance_pct': ...}]}")
        if refusal:
            return {"status": "error", "error": refusal}

        operation = data.get("operation") or params.get("operation", "recommend")
        if operation == "list_rules":
            return self._list_rules()
        if operation != "recommend":
            return {"status": "error", "error": f"Unknown operation: {operation}. Use: recommend, list_rules"}

        variance_data = data.get("variance_data")
        if isinstance(variance_data, dict):
            variance_data = [variance_data]
        if not isinstance(variance_data, list) or not variance_data:
            return {"status": "error", "error": "variance_data must be a list of at least one row to judge"}
        max_recs = params.get("max_recommendations", self.config.get("max_recommendations", 20))
        if isinstance(max_recs, bool) or not isinstance(max_recs, int) or max_recs < 1:
            return {"status": "error", "error": "max_recommendations must be a whole number of 1 or more"}
        with_actions = params.get("include_action_items", self.config.get("include_action_items", True))
        call_currency = data.get("currency", params.get("currency"))

        recommendations: List[Dict] = []
        not_judged: List[Dict] = []
        judged = 0
        for number, item in enumerate(variance_data, start=1):
            if not isinstance(item, dict):
                return {"status": "error", "error": f"Row {number} must be a record, not {type(item).__name__}"}
            try:
                measured, found = self._analyze_item(item, call_currency)
                amount, currency = self._money(item, call_currency)
            except _Unusable as exc:
                return {"status": "error", "error": f"Row {number}: {exc}"}
            for rkey, rule in self._custom_rules.items():
                condition = rule.get("condition") or {}
                measured = measured or _given(item, str(condition.get("field", "")))[0] is not None
                if self._matches(item, condition):
                    found.append(self._render_custom(rkey, rule, item, amount, currency))
            if measured:
                judged += 1
                recommendations.extend(found)
            else:
                why = "a cost impact alone says nothing of how far it is from the benchmark: give variance_pct" \
                    if amount is not None else \
                    "it carries no figure or result to judge (variance_pct, delay_days, test_result, risk_level, carbon_kgco2e)"
                not_judged.append({"row": number, "item": self._item_name(item), "reason": why})
        if not judged:
            return {"status": "error", "error": f"No row can be judged. Row 1: {not_judged[0]['reason']}",
                    "not_judged": not_judged}

        # By severity, then by the size of the cost impact. Amounts in different currencies have no order.
        severity_order = {"critical": 0, "high": 1, "warning": 2, "medium": 3, "low": 4, "info": 5}
        one_currency = len({r["currency"] for r in recommendations if r["cost_impact"] is not None}) < 2
        recommendations.sort(key=lambda r: (
            severity_order.get(r.get("severity"), 99), -abs(r["cost_impact"] or 0) if one_currency else 0))
        left_out = max(0, len(recommendations) - max_recs)
        recommendations = recommendations[:max_recs]
        if not with_actions:
            recommendations = [{**r, "action_items": []} for r in recommendations]

        primary = recommendations[0] if recommendations else {}
        result = {
            "status": "success",
            "recommendation_text": primary.get("recommendation_text", "No critical issues found."),
            "severity": primary.get("severity", "info"),
            "action_items": primary.get("action_items", []),
            "all_recommendations": recommendations,
            "recommendation_count": len(recommendations),
            "recommendations_left_out": left_out,
            "rows_judged": judged,
            "not_judged": not_judged,
            "rules_applied": sorted({r["rule_key"] for r in recommendations}),
        }
        if self._rules_problem:
            result["rules_problem"] = self._rules_problem
        return result

    @staticmethod
    def _item_name(item: Dict) -> str:
        return str(_given(item, "item", "item_key", "description")[1] or "Unknown")

    @staticmethod
    def _money(item: Dict, call_currency: Any) -> Tuple[Optional[Decimal], Optional[str]]:
        """(the row's cost impact, its currency or None when neither the row nor the call names one)."""
        own = item.get("currency")
        for named in (own, call_currency):
            if named is not None and (not isinstance(named, str) or not named.strip()):
                raise _Unusable(f"currency must be the name or code of a currency, not {named!r}")
        amount = _number(item, "cost_impact_usd")
        if amount is not None:
            if own is not None and own.strip().upper() != "USD":
                raise _Unusable(f"cost_impact_usd is in USD and the row's currency is {own}: give the amount as cost_impact")
            return amount, "USD"
        amount = _number(item, "cost_impact")
        return amount, ((own or call_currency or "").strip() or None) if amount is not None else None

    @staticmethod
    def _severity(category: str, item: Dict) -> Tuple[bool, Any, Optional[str]]:
        """(whether the row carries the category's measure, the measure, its severity or None for nothing to recommend)."""
        if category in _WORDS:
            field, values = _WORDS[category]["field"], _WORDS[category]["values"]
            name, value = _given(item, field)
            if name is None:
                return False, None, None
            word = str(value).strip().lower()
            if word not in values:
                raise _Unusable(f"{field} must be one of: {', '.join(values)}; not {value!r}")
            return True, word, values[word]
        rule = _THRESHOLDS[category]
        names = (rule["field"], "carbon") if category == "sustainability" else (rule["field"],)
        measure = _number(item, *names)
        if measure is None:
            return False, None, None
        if category == "sustainability" and measure < 0:
            raise _Unusable("carbon_kgco2e must not be below 0")
        size = abs(measure) if rule.get("either_way") else measure
        return True, measure, next((severity for limit, severity in rule["above"] if size > limit), None)

    def _analyze_item(self, item: Dict, call_currency: Any) -> Tuple[bool, List[Dict]]:
        """(whether the row carries anything to judge, a recommendation for each measure past its threshold)."""
        amount, currency = self._money(item, call_currency)
        name, variance = self._item_name(item), _number(item, "variance_pct")
        measured, found = False, []
        for category in ("cost", "schedule", "quality", "safety", "sustainability"):
            carried, measure, severity = self._severity(category, item)
            measured = measured or carried
            if severity is None:
                continue
            text, action_items = self._words_for(category, severity, name, measure)
            if category == "cost" and amount is not None:
                text += f" Estimated impact: {_amount(amount)} {currency or '(currency not stated)'}."
            found.append({
                "rule_key": f"auto_{category}_{severity}",
                "recommendation_text": f"{_ICONS[category]} {text}",
                "severity": severity,
                "action_items": action_items,
                "category": category,
                "item": name,
                **self._cost_fields(amount, currency),
                "variance_pct": _plain(variance),
            })
        return measured, found

    @staticmethod
    def _cost_fields(amount: Optional[Decimal], currency: Optional[str]) -> Dict[str, Any]:
        fields = {"cost_impact": _plain(amount), "currency": currency}
        if currency == "USD":
            fields["cost_impact_usd"] = _plain(amount)
        return fields

    @staticmethod
    def _words_for(category: str, severity: str, name: str, measure: Any) -> Tuple[str, List[str]]:
        """The sentence and the steps of one finding."""
        actions: List[str] = []
        if category == "cost":
            direction = "over" if measure > 0 else "under"
            text = f"{severity.upper()}: {name} is {_amount(abs(measure))}% {direction} benchmark."
            if direction == "over":
                actions += ["Request detailed cost breakdown from supplier", "Check current market index"]
                if severity in ("critical", "high"):
                    actions += ["Re-tender to minimum 3 pre-qualified suppliers", "Escalate to Project Director within 24 hours"]
            else:
                actions += ["Confirm material grade matches specification", "Check if scope items are missing"]
                if severity == "critical":
                    actions.append("Audit contractor's method statement")
        elif category == "schedule":
            text = f"{severity.upper()} DELAY: {name} is {_amount(measure)} days behind schedule."
            actions += ["Submit Recovery Programme within 7 days", "Identify Critical Path impact"]
            if severity == "critical":
                actions += ["Add resources / shift to extended hours", "Assess EOT entitlement"]
        elif category == "quality":
            text = (f"QC {severity.upper()}: {name} gave a marginal test result." if measure == "marginal" else
                    f"QC {severity.upper()}: {name} failed inspection. Non-Conformance Report to be raised.")
            actions += ["Issue NCR within 24 hours", "Stop work on affected area",
                        "Implement corrective action before reinspection"]
        elif category == "safety":
            text = f"SAFETY {severity.upper()}: {name} presents {measure} safety risk."
            actions += ["Issue STOP WORK order immediately", "Report to HSE Manager", "Conduct incident investigation"]
        else:
            text = f"HIGH CARBON: {name} contributes {_amount(measure)} kgCO₂e. Review low-carbon alternatives."
            actions += ["Consider supplementary cementitious materials (SCM)", "Evaluate recycled steel content",
                        "Report in ESG dashboard"]
        return text, actions

    def _matches(self, item: Dict, condition: Dict) -> bool:
        field = condition.get("field", "")
        op = condition.get("op", "eq")
        val = condition.get("value")

        item_val = item.get(field)
        if item_val is None:
            return False

        try:
            if op == "eq":
                return str(item_val).lower() == str(val).lower()
            if op == "gt":
                return float(item_val) > float(val)
            if op == "lt":
                return float(item_val) < float(val)
            if op == "gte":
                return float(item_val) >= float(val)
            if op == "lte":
                return float(item_val) <= float(val)
            if op == "between":
                lo, hi = float(val[0]), float(val[1])
                return lo <= float(item_val) <= hi
            if op == "contains":
                return str(val).lower() in str(item_val).lower()
        except (TypeError, ValueError, IndexError):
            pass
        return False

    def _render_custom(self, rule_key: str, rule: Dict, item: Dict, amount: Optional[Decimal],
                       currency: Optional[str]) -> Dict:
        try:
            text = rule["template"].format_map(_DefaultDict(item))
        except (ValueError, KeyError, IndexError, AttributeError, TypeError):
            text = rule["template"]  # a format the row's value does not take: the rule's words as they stand
        category = rule.get("category", "general")
        return {
            "rule_key": rule_key,
            "recommendation_text": f"{_ICONS.get(category, '📌')} {text}",
            "severity": rule.get("severity", "info"),
            "action_items": rule.get("action_items", []),
            "category": category,
            "item": self._item_name(item),
            **self._cost_fields(amount, currency),
            "variance_pct": _plain(_number(item, "variance_pct")),
        }

    def _list_rules(self) -> Dict:
        summary = {
            k: {
                "condition": v.get("condition"),
                "severity": v.get("severity"),
                "category": v.get("category", "general"),
                "template_preview": v["template"][:80] + "..." if len(v.get("template", "")) > 80 else v.get("template", ""),
            }
            for k, v in self._custom_rules.items()
        }
        return {
            "status": "success",
            "recommendation_text": "",
            "severity": "info",
            "action_items": [],
            "rule_library": summary,
            "built_in_rules": {**_THRESHOLDS, **_WORDS},
            "total_rules": len(self._custom_rules),
            "categories": list({v.get("category", "general") for v in self._custom_rules.values()}),
        }


class _DefaultDict(dict):
    """Format-map fallback: returns '' for missing keys."""
    def __missing__(self, key):
        return ""
