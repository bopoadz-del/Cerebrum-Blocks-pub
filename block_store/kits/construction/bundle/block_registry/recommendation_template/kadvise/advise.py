"""Findings from measured rows, by how grave they are. What to do about one is said by the operator's rules, or by a person.

One row is one thing that was measured: how far its cost is from the benchmark (``variance_pct``), how late it is
(``delay_days``), its ``test_result``, its ``risk_level`` or its carbon (``carbon_kgco2e``). A row is judged by every
measure it carries. A row without one is not judged and is named with the reason; when no row can be judged the call is
refused, so "no critical issues" is only ever said of figures that were looked at.

The limits are this code's own and come from no standard; each finding names the one it is past, and ``list_rules`` gives
them all. No step is built in: whether work stops, and who is told, is not for this code to know. A rules file gives the
steps, for its own findings and for the ones made here (a rule named "auto_safety_high" with ``action_items``).

An amount is printed in the caller's own currency (``currency`` of the row, or of the call). ``cost_impact_usd`` is in
USD by its name. An amount without a currency is printed as that: no currency is assumed. Standard library only.
"""

from __future__ import annotations

import json
import re
from decimal import Decimal, InvalidOperation
from pathlib import Path
from string import Formatter
from typing import Any

from .onecall import NotOneCall, alike, one_call, plain_name

#: Above each figure the severity named beside it; below the last one there is nothing to recommend.
_THRESHOLDS: dict[str, dict[str, Any]] = {
    "cost": {"field": "variance_pct", "above": [[20, "critical"], [10, "high"], [5, "medium"]], "either_way": True},
    "schedule": {"field": "delay_days", "above": [[30, "critical"], [14, "high"], [0, "medium"]]},
    "sustainability": {"field": "carbon_kgco2e", "above": [[10000, "medium"]]},
}
_WORDS: dict[str, dict[str, Any]] = {
    "quality": {"field": "test_result", "values": {"fail": "critical", "failed": "critical", "marginal": "medium",
                                                    "pass": None, "passed": None}},
    "safety": {"field": "risk_level", "values": {"critical": "critical", "high": "high", "medium": "medium", "low": None}},
}
_OTHER_ICON = "📌"
_ICONS = {"cost": "💰", "schedule": "📅", "quality": "✅", "safety": "⚠️", "sustainability": "🌱"}


class _Unusable(ValueError):
    """A row holds a value that is not what its field needs."""


#: Every field that is read of a row. A rules file adds those of its own.
_OF_A_ROW = ("item", "item_key", "description", "variance_pct", "delay_days", "test_result", "risk_level", "carbon_kgco2e", "carbon", "carbon_unit",
             "cost_impact", "cost_impact_usd", "currency")
#: How a unit of the plain field ``carbon`` may be written: it is read in kg.
_KILOGRAMS = ("kg", "kgs", "kgco2", "kgco2e", "kgco2eq")


def _fields_of(rules: dict[str, dict[str, Any]]) -> tuple[str, ...]:
    """The fields that are read, each once: the built-in ones, and those that a rule compares or prints. A rule may write a
    name in its own way, "Risk_Level" for risk_level: that is the same field, and no second one."""
    named = [rule["condition"]["field"] for rule in rules.values() if isinstance(rule.get("condition"), dict)]
    for rule in rules.values():
        try:
            named += [re.split(r"[.\[]", name)[0] for _, name, _, _ in Formatter().parse(rule.get("template") or "") if name]
        except ValueError:  # words with a loose brace are given as they stand, and name no field
            continue
    once: dict[str, str] = {}
    for name in (*_OF_A_ROW, *named):
        once.setdefault(plain_name(name), name)
    return tuple(once.values())


def _read(row: dict, fields: tuple[str, ...] = _OF_A_ROW) -> tuple[dict, list[str]]:
    """(the row under the names that are read, the names in it that nobody reads). A name is taken however it is written,
    "Risk_Level" as "risk_level"; a field that is given twice and not alike is refused, for only one could count."""
    plain = {plain_name(name): name for name in fields}
    out: dict[str, Any] = {}
    unread: list[str] = []
    for raw, value in row.items():
        field = plain.get(plain_name(raw), raw)
        if value is not None and out.get(field) is not None and not alike(out[field], value):
            raise _Unusable(f"{field} is given twice and not alike: only one can count, so give one")
        if value is not None or field not in out:
            out[field] = value
        if field not in fields and value is not None:
            unread.append(str(raw)[:60])
    return out, unread


def _in_row_words(rules: dict[str, dict[str, Any]], fields: tuple[str, ...]) -> dict[str, dict[str, Any]]:
    """The rules with the field of each condition under the name that a row is read by."""
    plain = {plain_name(name): name for name in fields}
    return {key: {**rule, "condition": {**rule["condition"], "field": plain[plain_name(rule["condition"]["field"])]}}
            if isinstance(rule.get("condition"), dict) else rule for key, rule in rules.items()}


def _given(item: dict, *names: str) -> tuple[str | None, Any]:
    """The first of the fields that the row fills in; None and an empty text are not filled in."""
    for name in names:
        value = item.get(name)
        if value is not None and not (isinstance(value, str) and not value.strip()):
            return name, value
    return None, None


def _number(item: dict, *names: str) -> Decimal | None:
    name, value = _given(item, *names)
    if name is None:
        return None
    try:
        number = None if isinstance(value, bool) else Decimal(str(value).strip())
    except InvalidOperation:
        number = None
    if number is None or not number.is_finite():
        raise _Unusable(f"{name} must be a number, not {value!r}")
    if number and not -30 < number.adjusted() < 18:
        raise _Unusable(f"{name} is not a figure of this kind: {value!r}")
    return number


def _plain(number: Decimal | None) -> Any:
    if number is None:
        return None
    return int(number) if number == number.to_integral_value() else float(number)


def _amount(number: Decimal) -> str:
    """The amount as given, with its thousands grouped: nothing is rounded away."""
    return f"{int(number):,}" if number == number.to_integral_value() else f"{number:,f}"


#: Every measure a row can be judged by, and the kind of finding it makes.
CATEGORIES = ("cost", "schedule", "quality", "safety", "sustainability")
_ORDER = {"critical": 0, "high": 1, "warning": 2, "medium": 3, "low": 4, "info": 5}
_OPS = ("eq", "gt", "lt", "gte", "lte", "between", "contains")
LIMITS_NOTE = "The limits are this block's own and come from no standard; your rules file can add rules with limits of yours."
NO_STEPS = "No step is given: your rules file names none for this finding, and what to do is for a person to decide."


def built_in_keys() -> set[str]:
    named = {(c, severity) for c, rule in _THRESHOLDS.items() for _limit, severity in rule["above"]}
    named |= {(c, severity) for c, rule in _WORDS.items() for severity in rule["values"].values() if severity}
    return {f"auto_{category}_{severity}" for category, severity in named}


def _grade(rule: dict[str, Any]) -> str:
    """The severity a rule names, whatever its capitals: "Critical" is critical."""
    return str(rule.get("severity") or "info").strip().lower()


def _rule_fault(key: str, rule: Any) -> str:
    """Why a rule of the file cannot be applied; "" when it can."""
    if not isinstance(rule, dict):
        return "is no record"
    steps = rule.get("action_items", [])
    if not isinstance(steps, list) or not all(isinstance(step, str) for step in steps):
        return "has action_items that are no list of texts"
    if key in built_in_keys() and "template" not in rule and "condition" not in rule:
        return "" if steps else "gives no action_items"
    if not isinstance(rule.get("template"), str):
        return "has no template"
    condition = rule.get("condition")
    if not isinstance(condition, dict) or not isinstance(condition.get("field"), str) or not condition["field"].strip():
        return "has no condition with a field"
    if "severity" in rule and _grade(rule) not in _ORDER:
        return f"has severity {rule['severity']!r}, not one of {', '.join(_ORDER)}"
    if condition.get("op", "eq") not in _OPS:
        return f"has op {condition.get('op')!r}, not one of {', '.join(_OPS)}"
    if not isinstance(rule.get("category", "general"), str):
        return f"has category {rule['category']!r}, which is no text"
    value = condition.get("value")
    if condition.get("op") == "between":
        if not isinstance(value, (list, tuple)) or len(value) != 2 or not all(map(_is_figure, value)):
            return f"compares with {value!r}, which is no pair of figures"
    elif condition.get("op") in ("gt", "lt", "gte", "lte"):
        if not _is_figure(value):
            return f"compares with {value!r}, which is no figure"
    elif value is None:
        return "has a condition without a value"
    return ""


def _is_figure(value: Any) -> bool:
    try:
        return not isinstance(value, bool) and Decimal(str(value).strip()).is_finite()
    except InvalidOperation:
        return False


def load_rules(path: Any) -> tuple[dict[str, dict[str, Any]], str]:
    """(the operator's rules, what is wrong with the file). A file that is not there, or holds one rule that cannot be
    applied, gives no rules and says why: half of somebody's rules would pass for all of them."""
    if not path:
        return {}, ""
    try:
        rules = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}, f"the custom rules were not applied: there is no file {Path(path).name!r} where RECOMMENDATION_RULES_PATH points"
    except (OSError, ValueError) as exc:
        return {}, f"the custom rules could not be read and were not applied: {exc}"
    if not isinstance(rules, dict):
        return {}, "the custom rules could not be read and were not applied: the file is no record of rules"
    faults = [f"rule {key!r} {fault}" for key, fault in ((key, _rule_fault(key, rule)) for key, rule in rules.items()) if fault]
    if faults:
        return {}, f"the custom rules could not be read and were not applied: {'; '.join(faults)}"
    return rules, ""


def recommend(rows: Any, rules: dict[str, dict[str, Any]] | None = None, currency: Any = None, most: Any = 20, steps: bool = True) -> dict[str, Any]:
    """Every row judged by what it carries, the gravest finding first."""
    rules = rules or {}
    if isinstance(rows, dict):
        rows = [rows]
    if not isinstance(rows, list) or not rows:
        return {"status": "error", "error": "variance_data must be a list of at least one row to judge"}
    if isinstance(most, bool) or not isinstance(most, int) or most < 1:
        return {"status": "error", "error": "max_recommendations must be a whole number of 1 or more"}
    found: list[dict[str, Any]] = []
    not_judged: list[dict[str, Any]] = []
    judged = 0
    fields, unread = _fields_of(rules), {}
    rules = _in_row_words(rules, fields)
    in_kilograms = False
    for number, item in enumerate(rows, start=1):
        if not isinstance(item, dict):
            return {"status": "error", "error": f"Row {number} must be a record, not {type(item).__name__}"}
        try:
            item, names = _read(item, fields)
            unread.update(dict.fromkeys(names))
            in_kilograms = in_kilograms or (_given(item, "carbon")[0] is not None and _given(item, "carbon_unit", "carbon_kgco2e")[0] is None)
            measured, here = _analyse_item(item, currency, rules)
            amount, coin = _money(item, currency)
            for key, rule in rules.items():
                condition = rule.get("condition")
                if condition is None:
                    continue
                measured = measured or _given(item, condition["field"])[0] is not None
                if _matches(item, condition):
                    here.append(_custom(key, rule, item, amount, coin))
        except _Unusable as exc:
            return {"status": "error", "error": f"Row {number}: {exc}"}
        if measured:
            judged += 1
            found.extend(here)
        else:
            why = "a cost impact alone says nothing of how far it is from the benchmark: give variance_pct" if amount is not None else \
                "it carries no figure or result to judge (variance_pct, delay_days, test_result, risk_level, carbon_kgco2e)"
            not_judged.append({"row": number, "item": _item_name(item), "reason": why})
    if not judged:
        return {"status": "error", "error": f"No row can be judged. Row 1: {not_judged[0]['reason']}", "not_judged": not_judged}
    # By severity, then by the size of the cost impact. Amounts in different currencies have no order.
    one_currency = len({r["currency"] for r in found if r["cost_impact"] is not None}) < 2
    found.sort(key=lambda r: (_ORDER.get(r.get("severity"), 99), -abs(r["cost_impact"] or 0) if one_currency else 0))
    left_out, found = max(0, len(found) - most), found[:most]
    if not steps:
        found = [{**r, "action_items": []} for r in found]
    first = found[0] if found else {}
    out = {
        "status": "success", "recommendation_text": first.get("recommendation_text", "No critical issues found."), "severity": first.get("severity", "info"),
        "action_items": first.get("action_items", []), "all_recommendations": found, "recommendation_count": len(found), "recommendations_left_out": left_out,
        "rows_judged": judged, "not_judged": not_judged, "rules_applied": sorted({r["rule_key"] for r in found}), "limits_note": LIMITS_NOTE,
    }
    if unread:
        out["not_used"] = sorted(unread)
    if in_kilograms:
        out["carbon_note"] = "A row's carbon without a unit was read as kgCO2e: give it as carbon_kgco2e."
    if steps and any(not r["action_items"] for r in found):
        out["action_items_note"] = NO_STEPS
    return out


def _item_name(item: dict) -> str:
    return str(_given(item, "item", "item_key", "description")[1] or "Unknown")


def _money(item: dict, call_currency: Any) -> tuple[Decimal | None, str | None]:
    """(the row's cost impact, its currency or None when neither the row nor the call names one)."""
    own = item.get("currency")
    for named in (own, call_currency):
        if named is not None and (not isinstance(named, str) or not named.strip()):
            raise _Unusable(f"currency must be the name or code of a currency, not {named!r}")
    amount = _number(item, "cost_impact_usd")
    if amount is not None:
        if _number(item, "cost_impact") not in (None, amount):
            raise _Unusable("cost_impact and cost_impact_usd are given and differ: only one can count, so give one")
        if own is not None and own.strip().upper() != "USD":
            raise _Unusable(f"cost_impact_usd is in USD and the row's currency is {own}: give the amount as cost_impact")
        return amount, "USD"
    amount = _number(item, "cost_impact")
    return amount, ((own or call_currency or "").strip() or None) if amount is not None else None


def _severity(category: str, item: dict) -> tuple[bool, Any, str | None]:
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
    names = (rule["field"],)
    if category == "sustainability":
        names = (rule["field"], "carbon")
        kilograms, plain, unit = _number(item, "carbon_kgco2e"), _number(item, "carbon"), _given(item, "carbon_unit")[1]
        if unit is not None and re.sub(r"[\s._\-]", "", str(unit).lower().replace("\u2082", "2")) not in _KILOGRAMS:
            raise _Unusable(f"carbon is read in kg, and its unit is given as {str(unit)[:40]!r}: give carbon_kgco2e")
        if kilograms is not None and plain is not None and kilograms != plain:
            raise _Unusable("carbon_kgco2e and carbon are given and differ: only one can count, so give one")
    measure = _number(item, *names)
    if measure is None:
        return False, None, None
    if category == "sustainability" and measure < 0:
        raise _Unusable("carbon_kgco2e must not be below 0")
    size = abs(measure) if rule.get("either_way") else measure
    return True, measure, next((severity for limit, severity in rule["above"] if size > limit), None)


def _limit(category: str, measure: Any, severity: str) -> str:
    """Why the finding is of its severity: the measure and the limit it is past."""
    if category in _WORDS:
        return f"{_WORDS[category]['field']} is {measure}"
    rule = _THRESHOLDS[category]
    limit = next(limit for limit, name in rule["above"] if name == severity)
    return f"{rule['field']} {_plain(measure)} is more than {limit}" + (" away from 0" if rule.get("either_way") else "")


def _analyse_item(item: dict, call_currency: Any, rules: dict[str, dict[str, Any]]) -> tuple[bool, list[dict[str, Any]]]:
    """(whether the row carries anything to judge, a finding for each measure past its limit)."""
    amount, currency = _money(item, call_currency)
    name, variance = _item_name(item), _number(item, "variance_pct")
    measured, found = False, []
    for category in CATEGORIES:
        carried, measure, severity = _severity(category, item)
        measured = measured or carried
        if severity is None:
            continue
        text, key = _sentence(category, severity, name, measure), f"auto_{category}_{severity}"
        if category == "cost" and amount is not None:
            text += f" Estimated impact: {_amount(amount)} {currency or '(currency not stated)'}."
        found.append({
            "rule_key": key, "recommendation_text": f"{_ICONS[category]} {text}", "severity": severity, "because": _limit(category, measure, severity),
            "action_items": list((rules.get(key) or {}).get("action_items", [])), "category": category, "item": name,
            **_cost_fields(amount, currency), "variance_pct": _plain(variance),
        })
    return measured, found


def _cost_fields(amount: Decimal | None, currency: str | None) -> dict[str, Any]:
    fields = {"cost_impact": _plain(amount), "currency": currency}
    if currency == "USD":
        fields["cost_impact_usd"] = _plain(amount)
    return fields


def _sentence(category: str, severity: str, name: str, measure: Any) -> str:
    """What was found, and nothing of what to do."""
    if category == "cost":
        return f"{severity.upper()}: {name} is {_amount(abs(measure))}% {'over' if measure > 0 else 'under'} benchmark."
    if category == "schedule":
        return f"{severity.upper()} DELAY: {name} is {_amount(measure)} days behind schedule."
    if category == "quality":
        return f"QC {severity.upper()}: {name} " + ("gave a marginal test result." if measure == "marginal" else "failed its test.")
    if category == "safety":
        return f"SAFETY {severity.upper()}: {name} presents {measure} safety risk."
    return f"CARBON {severity.upper()}: {name} contributes {_amount(measure)} kgCO\u2082e."


def _same(one: Any, other: Any) -> bool:
    """One value: the same text whatever its capitals, or the same figure however it is written. 90, 90.0 and "90.00" are one;
    "007" is the name of something, and not 7."""
    texts = [str(v).strip() for v in (one, other)]
    if texts[0].lower() == texts[1].lower():
        return True
    if isinstance(one, bool) or isinstance(other, bool) or not all(re.fullmatch(r"[-+]?(?:0|[1-9]\d*|(?=\.))(?:\.\d+)?(?:[eE][-+]?\d{1,3})?", t) for t in texts):
        return False
    return Decimal(texts[0]) == Decimal(texts[1])


def _matches(item: dict, condition: dict) -> bool:
    """Whether the row meets the operator's condition. A value that cannot be compared is refused, never a "no"."""
    field, op, value = condition["field"], condition.get("op", "eq"), condition.get("value")
    if _given(item, field)[0] is None:
        return False
    if op == "eq":
        return _same(item[field], value)
    if op == "contains":
        return str(value).lower() in str(item[field]).lower()
    measure = _number(item, field)
    limits = [Decimal(str(v)) for v in (value[:2] if op == "between" else [value])]
    return {"gt": measure > limits[0], "lt": measure < limits[0], "gte": measure >= limits[0], "lte": measure <= limits[0],
            "between": limits[0] <= measure <= limits[-1]}[op]


def _custom(key: str, rule: dict, item: dict, amount: Decimal | None, currency: str | None) -> dict[str, Any]:
    category, condition = rule.get("category", "general"), rule["condition"]
    try:
        text = rule["template"].format_map(_Filled(item))
    except (ValueError, KeyError, IndexError, AttributeError, TypeError):
        text = rule["template"]  # a format the row's value does not take: the rule's words as they stand
    return {
        "rule_key": key, "recommendation_text": f"{_ICONS.get(category, _OTHER_ICON)} {text}", "severity": _grade(rule),
        "because": f"{condition['field']} is {item[condition['field']]}", "action_items": list(rule.get("action_items", [])), "category": category,
        "item": _item_name(item), **_cost_fields(amount, currency), "variance_pct": _plain(_number(item, "variance_pct")),
    }


def list_rules(rules: dict[str, dict[str, Any]], problem: str = "") -> dict[str, Any]:
    """The operator's rules and the limits that are built in."""
    held = {
        key: {"condition": rule.get("condition"), "severity": _grade(rule) if rule.get("severity") else None, "category": rule.get("category", "general"),
              "action_items": rule.get("action_items", []), "template_preview": rule.get("template", "")[:80] + ("..." if len(rule.get("template", "")) > 80 else "")}
        for key, rule in rules.items()
    }
    return {
        "status": "success", "recommendation_text": "", "severity": "info", "action_items": [], "rule_library": held, "total_rules": len(held),
        "built_in_rules": {**_THRESHOLDS, **_WORDS}, "built_in_keys": sorted(built_in_keys()), "limits_note": LIMITS_NOTE,
        "categories": sorted({rule["category"] for rule in held.values()}), **({"rules_problem": problem} if problem else {}),
    }


TAKES = ("operation", "variance_data", "currency", "max_recommendations", "include_action_items")
#: Names of one field: every other block calls its operation an action.
SAME = (("operation", "action"),)


def answer(inside: Any, beside: Any, rules_path: Any, most: Any = 20, steps: Any = True) -> dict[str, Any]:
    """One call: ``operation`` recommend or list_rules, with the rows and the settings of the call. ``inside`` is the
    input, which may be what a request sent; ``beside`` is what the product says. Where the two differ the call is refused."""
    try:
        data = one_call(inside, beside, TAKES, SAME)
    except NotOneCall as exc:
        return {"status": "error", "error": str(exc)}
    operation = data.get("operation", "recommend")
    if operation not in ("recommend", "list_rules"):
        return {"status": "error", "error": f"Unknown operation: {operation}. Use: recommend, list_rules"}
    rules, problem = load_rules(rules_path)
    if operation == "list_rules":
        return list_rules(rules, problem)

    other = _other_currency(inside, beside)
    if other:
        return {"status": "error", "error": other}
    steps = data.get("include_action_items", steps)
    if not isinstance(steps, bool):
        return {"status": "error", "error": "include_action_items must be true or false"}
    out = recommend(data.get("variance_data"), rules, data.get("currency"), data.get("max_recommendations", most), steps)
    return {**out, "rules_problem": problem} if problem else out


def _other_currency(inside: Any, beside: Any) -> str:
    """Why the rows of the input cannot be given in the currency that the product says; "" when they can. A row of another
    currency is no amount in the product's, and to print it in its own would let a request change what the product said."""
    said = beside.get("currency") if isinstance(beside, dict) else None
    rows = inside.get("variance_data") if isinstance(inside, dict) else None
    if not isinstance(said, str) or not said.strip() or beside.get("variance_data") is not None:
        return ""
    for number, row in enumerate(rows if isinstance(rows, list) else [rows], start=1):
        if not isinstance(row, dict):
            continue
        try:
            row = _read(row)[0]
        except _Unusable as why:
            return f"Row {number}: {why}"
        own = "USD" if _given(row, "cost_impact_usd")[0] else row.get("currency")
        if own is not None and str(own).strip().upper() != said.strip().upper():
            return f"Row {number} gives its amount in {str(own)[:20]}, and the product says currency {said.strip()}; what the product says is not the request's to change"
    return ""


class _Filled(dict):
    """What a template asks for, however it writes the name. A field that the row does not carry is said in its place, not
    left empty."""

    def __missing__(self, key: str) -> Any:
        return next((value for name, value in self.items() if plain_name(name) == plain_name(key)), f"({key} not given)")
