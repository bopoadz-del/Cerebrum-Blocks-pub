"""SymPy Reasoning Block: the bill against what it is measured by.

Each item of a bill is compared with a benchmark cost, with the quantity on the drawings, or with both, and a plain
arithmetic expression can be worked. The formulas are real sympy expressions, given with the answer, and they are worked
on exact fractions, so no binary residue decides a cent. What cannot be compared is listed with the reason; when there
is nothing to compare at all, the block says so and gives no result.
"""

import ast
import math
import re
from decimal import Decimal
from fractions import Fraction
from typing import Any, Dict, List, Optional, Tuple

from app.core.universal_base import UniversalBlock

#: Built on first use and kept: importing sympy costs a second that a boot should not pay.
_SYMBOLIC: Optional[Dict[str, Any]] = None


def _symbolic() -> Dict[str, Any]:
    """The formulas as sympy expressions, by name, and their symbols. Raises ImportError without sympy."""
    global _SYMBOLIC
    if _SYMBOLIC is None:
        import sympy as sp

        actual, avg, std_dev, quantity = sp.symbols("actual avg std_dev quantity", real=True)
        _SYMBOLIC = {
            "variance_pct": sp.simplify((actual - avg) / avg * 100),
            "z_score": sp.simplify((actual - avg) / std_dev),
            "cost_impact": sp.simplify((actual - avg) * quantity),
        }
    return _SYMBOLIC


def _eval_symbolic(formula: str, given: Dict[str, Fraction]) -> Fraction:
    """A named formula worked on exact figures given by the names of its symbols."""
    import sympy as sp

    expr = _symbolic()[formula]
    figures = {s: sp.Rational(given[s.name].numerator, given[s.name].denominator) for s in expr.free_symbols}
    value = sp.Rational(expr.subs(figures))
    return Fraction(int(value.p), int(value.q))


def _rounded(value: Fraction, places: int) -> float:
    """Half up on the exact figure."""
    whole = math.floor(abs(value) * 10 ** places + Fraction(1, 2))
    return float(Fraction(-whole if value < 0 else whole, 10 ** places))


#: A comma groups thousands and nothing else: "1,250" is a figure, "12,5" is not one (it would be read ten times too large).
_WRITTEN_FIGURE = re.compile(r"[-+]?(?:\d{1,3}(?:,\d{3})+|\d+)?(?:\.\d*)?(?:[eE][-+]?\d{1,3})?")
_LOOSE_COMMA = re.compile(r"(?<!\d),|,(?!\d{3}(?!\d))|(?<![\d,])0\d*,|\d{4,},|\.\d*,")
#: The figures a bill, a benchmark or a drawing can hold: past this no amount can be stated.
_LARGEST = Fraction(10) ** 15


class _Refused(ValueError):
    """Why the input cannot be worked, in words."""


def _figure(value: Any, what: str, *, least: Optional[int] = 0, above: bool = False) -> Optional[Fraction]:
    """``value`` as an exact figure; None when it is not given. Anything else is refused by name."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    number = None
    if isinstance(value, (int, float, str, Decimal)) and not isinstance(value, bool):
        text = str(value).strip()
        if _WRITTEN_FIGURE.fullmatch(text) and any(c.isdigit() for c in text):
            try:
                number = Fraction(text.replace(",", ""))
            except ValueError:
                number = None
    if number is None:
        raise _Refused(f"{what} must be a number (got {str(value)[:40]!r})")
    if abs(number) > _LARGEST:
        raise _Refused(f"{what} is too large (got {str(value)[:40]!r})")
    if least is not None and (number < least or (above and number == least)):
        raise _Refused(f"{what} must be {'more than' if above else 'at least'} {least} (got {value})")
    return number


def _object(value: Any, what: str) -> Dict:
    if value in (None, "", []):
        return {}
    if not isinstance(value, dict):
        raise _Refused(f"{what} must be an object by item (got {type(value).__name__})")
    return value


def _severity(variance_pct: Fraction, threshold: Fraction) -> str:
    if abs(variance_pct) > threshold * 2:
        return "high"
    return "medium" if abs(variance_pct) > threshold else "low"


def _differs(item: Dict, other: Any, field: str) -> bool:
    """Both name a unit (or a currency) and not the same one."""
    mine, theirs = (str(d.get(field) or "").strip().lower().replace("²", "2").replace("³", "3").replace("^", "")
                    for d in (item, other if isinstance(other, dict) else {}))
    return bool(mine and theirs and mine != theirs)


class SymPyReasoningBlock(UniversalBlock):
    name = "sympy_reasoning"
    version = "1.1.0"
    description = (
        "Compares each item of a bill with a benchmark cost and with the quantity on the drawings, and works a plain "
        "arithmetic expression: exact variance, z-score and cost impact, with the formulas used"
    )
    layer = 3
    tags = ["domain", "construction", "reasoning", "math", "symbolic", "sympy"]
    requires = []

    default_config = {
        "variance_threshold_pct": 10.0,
        "confidence_floor": 0.7,
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": (
                '{"boq_data": [{"item_key": "c30", "quantity": 100, "unit": "m3", "rate": 300}], '
                '"drawing_data": {"c30": {"qty": 130, "unit": "m3"}}, "historical_benchmarks": {"c30": {"avg_cost": 280, "std_dev": 15}}}'
            ),
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "recommendations", "type": "list", "label": "Recommendations"},
                {"name": "variances", "type": "list", "label": "Variances"},
                {"name": "cost_impacts", "type": "list", "label": "Cost Impacts"},
                {"name": "not_compared", "type": "list", "label": "Not compared"},
                {"name": "formulas", "type": "json", "label": "Formulas"},
            ],
        },
        "quick_actions": [
            {"icon": "📊", "label": "Analyze BOQ", "prompt": "Analyze BOQ vs historical benchmarks"},
            {"icon": "⚠️", "label": "Find Variances", "prompt": "Find cost variances above 10%"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = input_data if isinstance(input_data, dict) else {}
        try:
            expression = next((v for d in (data, params) for k in ("expression", "expr") if (v := d.get(k)) is not None), None)
            if expression is not None:
                return self._work_expression(expression)
            return self._compare(data, params)
        except _Refused as why:
            return {"status": "error", "error": str(why)}
        except ImportError:
            return {"status": "error", "error": "sympy is not installed; the comparison needs it"}

    # ── the bill against the benchmarks and the drawings ───────────────────

    def _compare(self, data: Dict, params: Dict) -> Dict:
        items = data.get("boq_data")
        if items in (None, "", [], {}):
            raise _Refused("nothing to compare: give boq_data, a list of items, or an expression to work")
        if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
            raise _Refused("boq_data must be a list of items, each an object with item_key or description")
        benchmarks = _object(data.get("historical_benchmarks"), "historical_benchmarks")
        drawings = _object(data.get("drawing_data"), "drawing_data")
        threshold = _figure(params.get("variance_threshold_pct", self.config.get("variance_threshold_pct", 10.0)), "variance_threshold_pct")
        if threshold is None:
            raise _Refused("variance_threshold_pct must be a number")

        costs: List[Dict] = []
        quantities: List[Dict] = []
        not_compared: List[Dict] = []
        for place, item in enumerate(items, 1):
            key, found = self._matches(item, place, benchmarks, drawings)
            reasons = []
            if found["benchmark"] is not None:
                row, reason = self._cost_variance(item, place, key, found["benchmark"], threshold)
                costs.extend([row] if row else [])
                reasons.extend([reason] if reason else [])
            if found["drawing"] is not None:
                row, reason = self._quantity_variance(item, place, key, found["drawing"], threshold)
                quantities.extend([row] if row else [])
                reasons.extend([reason] if reason else [])
            if found["benchmark"] is None and found["drawing"] is None:
                reasons.append("no benchmark and no drawing quantity is given for it")
            not_compared.extend({"item_key": key, "reason": r} for r in reasons)
        if not costs and not quantities:
            why = "; ".join(f"{n['item_key']}: {n['reason']}" for n in not_compared[:5])
            raise _Refused(f"nothing to compare with: {why}")

        costs.sort(key=lambda v: abs(v["variance_pct"]), reverse=True)
        quantities.sort(key=lambda v: abs(v["variance_pct"]), reverse=True)
        variances = costs + quantities
        impacts = [
            {"item_key": v["item_key"], "source": v["source"], "cost_impact": v["cost_impact"], "currency": v["currency"],
             "direction": "over" if v["cost_impact"] > 0 else "under", "severity": v["severity"]}
            for v in variances if v["cost_impact"]
        ]
        return {
            "status": "success",
            "recommendations": self._recommend_on_cost(costs, data.get("spec_data"), drawings) + self._recommend_on_quantity(quantities),
            "variances": variances,
            "cost_impacts": sorted(impacts, key=lambda i: abs(i["cost_impact"]), reverse=True),
            "items_analyzed": len(items),
            "items_compared": len({v["item_number"] for v in variances}),
            "not_compared": not_compared,
            "high_variance_count": sum(1 for v in variances if v["severity"] == "high"),
            "formulas": {
                **{name: str(expr) for name, expr in _symbolic().items()},
                "quantity_variance_pct": "(drawing - bill)/bill*100",
                "quantity_cost_impact": "(drawing - bill)*rate",
            },
        }

    @staticmethod
    def _matches(item: Dict, place: int, benchmarks: Dict, drawings: Dict) -> Tuple[str, Dict[str, Any]]:
        """The item's key, and what is held under any of its names."""
        given = [str(item[f]).strip() for f in ("item_key", "description", "item") if str(item.get(f) or "").strip()]
        if not given:
            raise _Refused(f"item {place} of boq_data has no item_key and no description")
        names = [given[0], *(n.lower().replace(" ", "_") for n in given), *given]
        key = given[0] if item.get("item_key") else names[1]

        def held(source: Dict) -> Any:
            return next((source[n] for n in names if source.get(n) is not None), None)

        return key, {"benchmark": held(benchmarks), "drawing": held(drawings)}

    @staticmethod
    def _cost_variance(item: Dict, place: int, key: str, benchmark: Any, threshold: Fraction) -> Tuple[Optional[Dict], str]:
        if not isinstance(benchmark, dict):
            raise _Refused(f"the benchmark of {key} must be an object with avg_cost")
        # a cost of 0 is a figure: only a cost that is not given falls through to the rate
        actual = _figure(item.get("unit_cost"), f"unit_cost of {key}")
        actual = _figure(item.get("rate"), f"rate of {key}") if actual is None else actual
        average = _figure(benchmark.get("avg_cost"), f"avg_cost of {key}", above=True)
        deviation = _figure(benchmark.get("std_dev"), f"std_dev of {key}")
        quantity = _figure(item.get("quantity"), f"quantity of {key}")
        if actual is None or average is None:
            return None, "no unit cost is given in the bill" if actual is None else "its benchmark has no avg_cost"
        for field in ("unit", "currency"):
            if _differs(item, benchmark, field):
                return None, f"the bill is in {item[field]} and its benchmark in {benchmark[field]}"
        figures = {"actual": actual, "avg": average}
        pct = _eval_symbolic("variance_pct", figures)
        z = _eval_symbolic("z_score", {**figures, "std_dev": deviation}) if deviation else None
        impact = _eval_symbolic("cost_impact", {**figures, "quantity": quantity}) if quantity is not None else None
        return {
            "item_key": key, "description": item.get("description", key), "source": "cost_vs_benchmark",
            "item_number": place, "actual_cost": float(actual), "benchmark_avg": float(average),
            "variance_pct": _rounded(pct, 2), "z_score": None if z is None else _rounded(z, 3),
            "severity": _severity(pct, threshold), "quantity": None if quantity is None else float(quantity),
            "cost_impact": None if impact is None else _rounded(impact, 2),
            "unit": item.get("unit") or benchmark.get("unit") or "", "currency": item.get("currency") or benchmark.get("currency") or "",
        }, "" if quantity is not None else "no quantity is given, so the cost variance has no cost impact"

    @staticmethod
    def _quantity_variance(item: Dict, place: int, key: str, drawing: Any, threshold: Fraction) -> Tuple[Optional[Dict], str]:
        """The drawing's quantity less the bill's, as a share of the bill's."""
        drawn = drawing
        if isinstance(drawing, dict):
            drawn = drawing.get("qty") if drawing.get("qty") is not None else drawing.get("quantity")
        shown = _figure(drawn, f"drawing quantity of {key}")
        billed = _figure(item.get("quantity"), f"quantity of {key}")
        rate = _figure(item.get("rate"), f"rate of {key}")
        rate = _figure(item.get("unit_cost"), f"unit_cost of {key}") if rate is None else rate
        if shown is None or not billed:
            return None, "the drawing gives no quantity" if shown is None else "the bill has no quantity to compare with the drawing's"
        if _differs(item, drawing, "unit"):
            return None, f"the bill is in {item['unit']} and the drawing in {drawing['unit']}"
        pct = (shown - billed) / billed * 100
        return {
            "item_key": key, "description": item.get("description", key), "source": "bill_vs_drawing",
            "item_number": place, "boq_quantity": float(billed), "drawing_quantity": float(shown), "qty_diff": float(shown - billed),
            "variance_pct": _rounded(pct, 2), "severity": _severity(pct, threshold), "quantity": float(billed),
            "rate": None if rate is None else float(rate),
            "cost_impact": None if rate is None else _rounded((shown - billed) * rate, 2),
            "unit": item.get("unit") or (drawing.get("unit") if isinstance(drawing, dict) else "") or "", "currency": item.get("currency") or "",
        }, "" if rate is not None else "no rate is given, so the quantity variance has no cost impact"

    # ── what to look at ────────────────────────────────────────────────────

    @staticmethod
    def _recommend_on_cost(costs: List[Dict], spec_data: Any, drawings: Dict) -> List[Dict]:
        """For each cost that stands out: how far, how unusual among the item's own benchmark, and what to check."""
        if not costs:
            return []
        pcts = [Fraction(str(v["variance_pct"])) for v in costs]
        mean = sum(pcts) / len(pcts)
        spread = math.sqrt(sum((p - mean) ** 2 for p in pcts) / len(pcts))
        recs = []
        for v in costs:
            if v["severity"] == "low":
                continue
            over, pct, z = v["variance_pct"] > 0, abs(v["variance_pct"]), v["z_score"]
            # how unusual it is comes from the benchmark's spread; without one, from the size of the variance
            label = v["severity"] if z is None else next(
                (name for least, name in ((2.0, "critical"), (1.0, "high"), (0.5, "medium")) if abs(z) > least), "low")
            if over:
                actions = ["Re-tender to 3+ suppliers", "Check market rates"]
                actions += ["Negotiate volume discount", "Escalate to Project Director"] if pct > 20 else []
                actions += ["Verify spec compliance against quoted grade"] if spec_data else []
            else:
                actions = ["Verify specification compliance", "Check material grade"]
                actions += ["Audit scope inclusion", "Request material approval submission"] if pct > 15 else []
                actions += ["Cross-check quantities against drawings"] if drawings else []
            recs.append({
                "item_key": v["item_key"], "source": v["source"],
                "recommendation": (
                    f"{label.upper()}: {v['description']} is {pct:.1f}% {'over' if over else 'under'} benchmark"
                    + (f" (z={z:.2f})" if z is not None else "")
                    + f". Review pricing and {'re-tender' if over else 'verify scope'}."
                ),
                "severity": label, "action_items": actions, "variance_pct": v["variance_pct"],
                "recommendation_score": None if v["quantity"] is None else round(pct * v["quantity"], 2),
                "statistics": {"mean_variance_pct": _rounded(mean, 2), "std_variance_pct": round(spread, 2)},
            })
        return recs

    @staticmethod
    def _recommend_on_quantity(quantities: List[Dict]) -> List[Dict]:
        """A quantity that differs is a question about the take-off, never about the price."""
        return [
            {
                "item_key": v["item_key"], "source": v["source"],
                "recommendation": (
                    f"{v['severity'].upper()}: the drawings show {v['drawing_quantity']:g} {v['unit']}".rstrip()
                    + f" of {v['description']} and the bill {v['boq_quantity']:g} ({v['variance_pct']:+.1f}%)."
                ),
                "severity": v["severity"],
                "action_items": ["Check the drawing take-off and its revision", "Check the bill quantity and what it includes"],
                "variance_pct": v["variance_pct"],
            }
            for v in quantities if v["severity"] != "low"
        ]

    # ── a plain expression ─────────────────────────────────────────────────

    def _work_expression(self, expression: Any) -> Dict:
        """Digits and + - * / // % ** ( ) only, worked exactly: (18.4 - 16) x 2850 is 6840."""
        if not isinstance(expression, str) or not expression.strip():
            raise _Refused("expression must be text such as (18.4 - 16) * 2850")
        if _LOOSE_COMMA.search(expression):
            raise _Refused("a comma only groups thousands here, as in 1,250; write a decimal with a point, as in 12.5")
        cleaned = expression.replace(",", "").replace("×", "*").replace("−", "-").replace("÷", "/").strip()
        if len(cleaned) > 500 or not re.fullmatch(r"[0-9+\-*/%().eE\s]+", cleaned):
            raise _Refused("expression must be arithmetic of up to 500 characters: digits and + - * / // % ** ( ) only")
        try:
            value = self._work_node(ast.parse(cleaned, mode="eval").body)
            float(value)  # past the largest float there is no figure to state
            answer = value.numerator if value.denominator == 1 else float(value)
            if value and not answer:
                raise _Refused("the figure is too small to state")
        except ZeroDivisionError:
            raise _Refused("the expression divides by zero") from None
        except (SyntaxError, RecursionError, MemoryError):
            raise _Refused("the expression is not complete arithmetic") from None
        except OverflowError:
            raise _Refused("the figure is too large to state") from None
        return {
            "status": "success", "expression": cleaned, "value": answer,
            "variances": [], "cost_impacts": [], "formulas": {"expression": cleaned},
        }

    @classmethod
    def _work_node(cls, node: ast.AST) -> Fraction:
        """One node of a parsed expression, each figure as it is written; no eval and no exec."""
        if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
            return Fraction(repr(node.value)) if math.isfinite(node.value) else cls._too_large()
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
            value = cls._work_node(node.operand)
            return -value if isinstance(node.op, ast.USub) else value
        if isinstance(node, ast.BinOp):
            left, right = cls._work_node(node.left), cls._work_node(node.right)
            if isinstance(node.op, ast.Pow):
                if abs(right) > 12 or abs(left) > 1_000_000:
                    raise _Refused("a power is worked up to an exponent of 12 on a figure of up to 1,000,000")
                if left < 0 and right.denominator != 1:
                    raise _Refused("a part power of a figure below 0 has no real value")
                return Fraction(left ** right)
            work = {ast.Add: lambda: left + right, ast.Sub: lambda: left - right, ast.Mult: lambda: left * right,
                    ast.Div: lambda: left / right, ast.FloorDiv: lambda: Fraction(left // right), ast.Mod: lambda: left % right}.get(type(node.op))
            if work is not None:
                return work()
        raise _Refused("expression must be arithmetic only")

    @staticmethod
    def _too_large() -> Fraction:
        raise _Refused("the figure is too large to state")
