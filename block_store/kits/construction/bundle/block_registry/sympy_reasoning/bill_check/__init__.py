"""The bill against what it is measured by.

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

from .onecall import NotOneCall, alike, one_call, plain_name

__all__ = ["answer"]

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


#: ISO 4217: the currencies whose amounts have not two decimals. The Store's app/core/money_steps.py holds the same table.
_DECIMALS = {code: places for places, codes in {
    0: "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF",
    3: "BHD IQD JOD KWD LYD OMR TND",
    4: "CLF UYW",
}.items() for code in codes.split()}


def _decimals(currency: Any) -> int:
    """How many decimals an amount has; two in a currency that is not named, or not in the table."""
    return _DECIMALS.get(str(currency or "").strip().upper(), 2)


def _state_impacts(variances: List[Dict]) -> Tuple[List[Dict], List[str], str]:
    """Each exact cost impact rounded where it stands, to the decimals of its own currency. Gives the impacts, the largest
    first, a note for each that is less than its money goes, and how they were rounded."""
    worth = [(v, v["cost_impact"]) for v in variances if v["cost_impact"] is not None]
    rounded: Dict[str, int] = {}
    notes: List[str] = []
    for v, exact in worth:
        name, places = str(v["currency"]).strip().upper(), _decimals(v["currency"])
        v["cost_impact"] = _rounded(exact, places)
        rounded[name or "no currency named"] = places
        if exact and not v["cost_impact"]:
            notes.append(f"{v['item_key']} (item {', '.join(map(str, v['item_numbers']))}): its cost impact of {float(exact):.6g} is less than "
                         f"{name or 'an amount without a currency'} is stated in ({places} decimals), so it is given as 0")
    impacts = [
        {"item_key": v["item_key"], "source": v["source"], "cost_impact": v["cost_impact"], "currency": v["currency"],
         "direction": "over" if exact > 0 else "under", "severity": v["severity"]}
        for v, exact in sorted(worth, key=lambda pair: abs(pair[1]), reverse=True) if exact
    ]
    return impacts, notes, "; ".join(f"{name}: {places} decimals" for name, places in sorted(rounded.items()))


def _shown(value: float) -> str:
    """A figure in a sentence, with every digit it has: 1,234,567.5."""
    whole, point, part = f"{value:,.6f}".rstrip("0").partition(".")
    return whole + point * bool(part) + part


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


#: The fields that are read of a bill's line, of a benchmark and of an item on the drawings. What else stands there is named
#: under ``not_used``: a unit that nobody reads would let two figures be compared that are not of one kind.
_OF_A_LINE = ("item_key", "description", "item", "quantity", "unit", "rate", "unit_cost", "currency")
_OF_A_BENCHMARK = ("avg_cost", "std_dev", "unit", "currency")
_OF_A_DRAWING = ("qty", "unit")
#: Other names of one field, as they stand at the head of a bill's column.
_ALSO = {"units": "unit", "uom": "unit", "unit_of_measure": "unit", "unit_of_measurement": "unit"}
_QUANTITY = ("quantity", "qty")


def _read(row: Dict, fields: Tuple[str, ...], what: str) -> Tuple[Dict, List[str]]:
    """(the row under the names that are read, the names in it that nobody reads). A name is taken however it is written,
    "Unit" as "unit"; a field that is given twice and not alike is refused, for only one could count."""
    out: Dict[str, Any] = {}
    first: Dict[str, str] = {}
    unread: List[str] = []
    for raw, value in row.items():
        field = _ALSO.get(plain_name(raw), plain_name(raw))
        if field in _QUANTITY:
            field = next((name for name in _QUANTITY if name in fields), field)
        if value is None or (isinstance(value, str) and not value.strip()):
            if field in fields:
                out.setdefault(field, value)
            continue
        if field not in fields:
            unread.append(str(raw)[:60])
        elif field not in first:
            out[field], first[field] = value, str(raw)[:60]
        elif not (alike(out[field], value) or (field in ("unit", "currency") and _named(out, field) == _named({field: value}, field))):
            raise _Refused(f"{what} gives its {field} twice and not alike, as {first[field]!r} and as {str(raw)[:60]!r}: give one")
    return out, unread


def _read_all(source: Dict, fields: Tuple[str, ...], what: str, unread: set) -> Dict:
    """Every record of the benchmarks or of the drawings, by ``_read``; a plain figure stays as it is."""
    out = {}
    for name, held in source.items():
        if isinstance(held, dict):
            held, more = _read(held, fields, f"{what} of {name}")
            unread.update(more)
        out[name] = held
    return out


_SEVERITIES = ("low", "medium", "high", "critical")


def _severity(variance_pct: Fraction, threshold: Fraction, z: Optional[Fraction] = None) -> str:
    """One severity for a variance, wherever it is shown: its size, one step up when it lies past two standard
    deviations of the benchmark. A wide spread never takes a large variance down."""
    size = (abs(variance_pct) > threshold) + (abs(variance_pct) > threshold * 2)
    return _SEVERITIES[size + (z is not None and abs(z) > 2)]


#: One unit under the names a bill gives it. No unit is converted: another size of unit is another unit here.
_ONE_UNIT = {name: unit for unit, names in {
    "m3": "cum cbm cubicmetre cubicmetres cubicmeter cubicmeters",
    "m2": "sqm squaremetre squaremetres squaremeter squaremeters",
    "m": "lm rm rmt lin.m metre metres meter meters linearmetre linearmetres linearmeter linearmeters runningmetre runningmetres",
    "ft3": "cft cuft cubicfoot cubicfeet",
    "ft2": "sft sqft sf squarefoot squarefeet",
    "ft": "lft lf foot feet",
    "t": "mt tonne tonnes metricton metrictons metrictonne metrictonnes",
    "kg": "kgs kilogram kilograms",
    "l": "ltr litre litres liter liters",
    "nr": "no nos number each ea pc pcs piece pieces unit units",
    "h": "hr hrs hour hours",
    "day": "d days",
    "sum": "ls lumpsum lsum",
}.items() for name in names.replace(".", "").split()}


def _named(value: Any, field: str) -> str:
    """The unit (or the currency) a row names, in one spelling; "" when it names none."""
    text = str((value.get(field) if isinstance(value, dict) else None) or "").strip().lower()
    if field != "unit":
        return text
    text = re.sub(r"[\s.^_]", "", text.replace("²", "2").replace("³", "3"))
    return _ONE_UNIT.get(text, text)


def _differs(item: Any, other: Any, field: str) -> bool:
    """Both name a unit (or a currency) and not the same one."""
    mine, theirs = _named(item, field), _named(other, field)
    return bool(mine and theirs and mine != theirs)


# ── the bill against the benchmarks and the drawings ───────────────────────


def _compare(data: Dict, params: Dict) -> Dict:
    items = data.get("boq_data")
    if items in (None, "", [], {}):
        raise _Refused("nothing to compare: give boq_data, a list of items, or an expression to work")
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise _Refused("boq_data must be a list of items, each an object with item_key or description")
    unread: Dict[str, set] = {"boq_data": set(), "historical_benchmarks": set(), "drawing_data": set()}
    benchmarks = _read_all(_object(data.get("historical_benchmarks"), "historical_benchmarks"), _OF_A_BENCHMARK, "the benchmark", unread["historical_benchmarks"])
    drawings = _read_all(_object(data.get("drawing_data"), "drawing_data"), _OF_A_DRAWING, "the drawing", unread["drawing_data"])
    lines: List[Dict] = []
    two_prices: List[str] = []
    for place, item in enumerate(items, 1):
        line, more = _read(item, _OF_A_LINE, f"item {place} of boq_data")
        unread["boq_data"].update(more)
        lines.append(line)
    items = lines
    threshold = _figure(params.get("variance_threshold_pct", 10.0), "variance_threshold_pct")
    if threshold is None:
        raise _Refused("variance_threshold_pct must be a number")

    costs: List[Dict] = []
    not_compared: List[Dict] = []
    drawn: Dict[str, List[Tuple[int, str, Dict]]] = {}  # the name on the drawings -> the bill's lines of it
    for place, item in enumerate(items, 1):
        key, on_benchmark, on_drawing = _matches(item, place, benchmarks, drawings)
        if on_benchmark is not None:
            row, reason = _cost_variance(item, place, key, benchmarks[on_benchmark], threshold)
            costs.extend([row] if row else [])
            not_compared.extend([{"item_key": key, "reason": reason}] if reason else [])
        if on_drawing is not None:
            drawn.setdefault(on_drawing, []).append((place, key, item))
        if (on_benchmark is not None or on_drawing is not None) and _two_prices(item, key):
            two_prices.append(f"{key} (item {place}) gives a rate of {item['rate']} and a unit_cost of {item['unit_cost']}: "
                              "the unit_cost is held against the benchmark, and what a quantity is worth is worked with the rate")
        if on_benchmark is None and on_drawing is None:
            not_compared.append({"item_key": key, "reason": "no benchmark and no drawing quantity is given for it"})
        elif on_drawing is None and drawings:
            not_compared.append({"item_key": key, "reason": "it is in the bill and not on the drawings"})
    not_compared.extend({"item_key": str(name), "reason": f"it is on the drawings{_shown_there(drawings[name])} and not in the bill"} for name in drawings if name not in drawn)
    quantities: List[Dict] = []
    for name, lines in drawn.items():
        row, reason = _quantity_variance(lines, drawings[name], threshold)
        quantities.extend([row] if row else [])
        not_compared.extend([{"item_key": lines[0][1], "reason": reason}] if reason else [])
    if not costs and not quantities:
        why = "; ".join(f"{n['item_key']}: {n['reason']}" for n in not_compared[:5]) + (f"; and {len(not_compared) - 5} more" if len(not_compared) > 5 else "")
        raise _Refused(f"nothing to compare with: {why}")

    costs.sort(key=lambda v: abs(v["variance_pct"]), reverse=True)
    quantities.sort(key=lambda v: abs(v["variance_pct"]), reverse=True)
    variances = costs + quantities
    impacts, too_small, rounding = _state_impacts(variances)
    notes = two_prices + too_small
    return {
        "status": "success",
        "recommendations": _recommend_on_cost(costs, data.get("spec_data"), drawings) + _recommend_on_quantity(quantities),
        "variances": variances,
        "cost_impacts": impacts,
        "items_analyzed": len(items),
        "items_compared": len({n for v in variances for n in v["item_numbers"]}),
        "not_compared": not_compared,
        **({"not_used": {where: sorted(names) for where, names in unread.items() if names}} if any(unread.values()) else {}),
        **({"notes": notes} if notes else {}),
        "high_variance_count": sum(1 for v in variances if v["severity"] in ("high", "critical")),
        "formulas": {
            **{name: str(expr) for name, expr in _symbolic().items()},
            "quantity_variance_pct": "(drawing - bill)/bill*100",
            "quantity_cost_impact": "(drawing - bill)*rate",
            **({"cost_impact_rounding": f"half up on the exact figure, to the decimals of the currency ({rounding})"} if rounding else {}),
            "severity": (f"medium over {float(threshold):g}%, high over {float(threshold * 2):g}%; "
                         "one step up when the z-score is past 2"),
        },
    }


def _two_prices(line: Dict, key: str) -> bool:
    """A line that gives a price for one unit under both names, and not the same one."""
    rate, cost = (_figure(line.get(name), f"{name} of {key}") for name in ("rate", "unit_cost"))
    return rate is not None and cost is not None and rate != cost


def _shown_there(drawing: Any) -> str:
    """ " (500 t)": the quantity on the drawings as it is given, for whoever has to look for it in the bill."""
    held = drawing if isinstance(drawing, dict) else {"qty": drawing}
    said = " ".join(str(v)[:40] for v in (held.get("qty"), held.get("unit")) if v not in (None, ""))
    return f" ({said})" if said else ""


def _matches(item: Dict, place: int, benchmarks: Dict, drawings: Dict) -> Tuple[str, Optional[str], Optional[str]]:
    """The item's key, and the name it goes by among the benchmarks and on the drawings (None when it is not there)."""
    given = [str(item[f]).strip() for f in ("item_key", "description", "item") if str(item.get(f) or "").strip()]
    if not given:
        raise _Refused(f"item {place} of boq_data has no item_key and no description")
    names = [given[0], *(n.lower().replace(" ", "_") for n in given), *given]
    held = [next((n for n in names if source.get(n) is not None), None) for source in (benchmarks, drawings)]
    return given[0] if item.get("item_key") else names[1], held[0], held[1]


def _rate(item: Dict, key: str, first: str, second: str) -> Optional[Fraction]:
    """The line's price for one unit, under either name. A price of 0 is a figure: only one that is not given falls
    through to the other name."""
    figure = _figure(item.get(first), f"{first} of {key}")
    return _figure(item.get(second), f"{second} of {key}") if figure is None else figure


def _cost_variance(item: Dict, place: int, key: str, benchmark: Any, threshold: Fraction) -> Tuple[Optional[Dict], str]:
    if not isinstance(benchmark, dict):
        raise _Refused(f"the benchmark of {key} must be an object with avg_cost")
    actual = _rate(item, key, "unit_cost", "rate")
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
        "item_number": place, "item_numbers": [place], "actual_cost": float(actual), "benchmark_avg": float(average),
        "variance_pct": _rounded(pct, 2), "z_score": None if z is None else _rounded(z, 3),
        "severity": _severity(pct, threshold, z), "quantity": None if quantity is None else float(quantity),
        "cost_impact": impact,
        "unit": item.get("unit") or benchmark.get("unit") or "", "currency": item.get("currency") or benchmark.get("currency") or "",
    }, "" if quantity is not None else "no quantity is given, so the cost variance has no cost impact"


def _quantity_variance(lines: List[Tuple[int, str, Dict]], drawing: Any, threshold: Fraction) -> Tuple[Optional[Dict], str]:
    """The drawing's quantity less the bill's, as a share of the bill's. The drawings give an item once and a bill may
    hold it in several lines, so the lines of one item are taken together."""
    key, first = lines[0][1], lines[0][2]
    shown = _figure(drawing.get("qty") if isinstance(drawing, dict) else drawing, f"drawing quantity of {key}")
    billed = [_figure(item.get("quantity"), f"quantity of {name}") for _, name, item in lines]
    rates = [_rate(item, name, "rate", "unit_cost") for _, name, item in lines]
    if shown is None:
        return None, "the drawing gives no quantity"
    several = f"the bill has {len(lines)} lines of it (items {', '.join(str(place) for place, *_ in lines)})"
    if len(lines) > 1 and None in billed:
        return None, f"{several} and not every one has a quantity, so there is no total to compare with the drawing's"
    if not any(billed):
        return None, "the bill has no quantity to compare with the drawing's"
    for _, _, item in lines:
        if _differs(item, drawing, "unit"):
            return None, f"the bill is in {item['unit']} and the drawing in {drawing['unit']}"
        other = next((i for _, _, i in lines if _differs(item, i, "unit")), None)
        if other is not None:
            return None, f"{several}, in {item['unit']} and in {other['unit']}"
    one_price = len(set(rates)) == 1 and not any(_differs(first, item, "currency") for _, _, item in lines)
    total = sum(billed)
    pct = (shown - total) / total * 100
    rate = rates[0] if one_price else None
    reason = "" if rate is not None else (
        ("no rate is given" if set(rates) == {None} else f"{several} and not one rate for all") + ", so the quantity variance has no cost impact")
    return {
        "item_key": key, "description": first.get("description", key), "source": "bill_vs_drawing",
        "item_number": lines[0][0], "item_numbers": [place for place, *_ in lines],
        "boq_quantity": float(total), "drawing_quantity": float(shown), "qty_diff": float(shown - total),
        "variance_pct": _rounded(pct, 2), "severity": _severity(pct, threshold), "quantity": float(total),
        "rate": None if rate is None else float(rate),
        "cost_impact": None if rate is None else (shown - total) * rate,
        "unit": next((str(d["unit"]) for d in [*(i for *_, i in lines), drawing] if isinstance(d, dict) and d.get("unit")), ""),
        "currency": next((str(i["currency"]) for *_, i in lines if i.get("currency")), "") if one_price else "",
    }, reason


# ── what to look at ────────────────────────────────────────────────────────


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
        over, pct, z, serious = v["variance_pct"] > 0, abs(v["variance_pct"]), v["z_score"], v["severity"] in ("high", "critical")
        if over:
            actions = ["Re-tender to 3+ suppliers", "Check market rates"]
            actions += ["Negotiate volume discount", "Escalate to Project Director"] if serious else []
            actions += ["Verify spec compliance against quoted grade"] if spec_data else []
        else:
            actions = ["Verify specification compliance", "Check material grade"]
            actions += ["Audit scope inclusion", "Request material approval submission"] if serious else []
            actions += ["Cross-check quantities against drawings"] if drawings else []
        wide = z is not None and abs(z) <= 1 
        actions += ["Check the benchmark: its own prices are spread this wide"] if wide else []
        recs.append({
            "item_key": v["item_key"], "source": v["source"],
            "recommendation": (
                f"{v['severity'].upper()}: {v['description']} is {pct:.1f}% {'over' if over else 'under'} benchmark"
                + (f" (z={z:.2f})" if z is not None else "")
                + f". Review pricing and {'re-tender' if over else 'verify scope'}."
            ),
            "severity": v["severity"], "action_items": actions, "variance_pct": v["variance_pct"],
            "recommendation_score": None if v["quantity"] is None else round(pct * v["quantity"], 2),
            "statistics": {"mean_variance_pct": _rounded(mean, 2), "std_variance_pct": round(spread, 2)},
        })
    return recs


def _recommend_on_quantity(quantities: List[Dict]) -> List[Dict]:
    """A quantity that differs is a question about the take-off, never about the price."""
    return [
        {
            "item_key": v["item_key"], "source": v["source"],
            "recommendation": (
                f"{v['severity'].upper()}: the drawings show {_shown(v['drawing_quantity'])} {v['unit']}".rstrip()
                + f" of {v['description']} and the bill {_shown(v['boq_quantity'])}"
                + (f" in {len(v['item_numbers'])} lines" if len(v["item_numbers"]) > 1 else "") + f" ({v['variance_pct']:+.1f}%)."
            ),
            "severity": v["severity"],
            "action_items": ["Check the drawing take-off and its revision", "Check the bill quantity and what it includes"],
            "variance_pct": v["variance_pct"],
        }
        for v in quantities if v["severity"] != "low"
    ]


# ── a plain expression ─────────────────────────────────────────────────────


def _work_expression(expression: Any) -> Dict:
    """Digits and + - * / // % ** ( ) only, worked exactly: (18.4 - 16) x 2850 is 6840."""
    if not isinstance(expression, str) or not expression.strip():
        raise _Refused("expression must be text such as (18.4 - 16) * 2850")
    if _LOOSE_COMMA.search(expression):
        raise _Refused("a comma only groups thousands here, as in 1,250; write a decimal with a point, as in 12.5")
    cleaned = expression.replace(",", "").replace("×", "*").replace("−", "-").replace("÷", "/").strip()
    if len(cleaned) > 500 or not re.fullmatch(r"[0-9+\-*/%().eE\s]+", cleaned):
        raise _Refused("expression must be arithmetic of up to 500 characters: digits and + - * / // % ** ( ) only")
    try:
        value = _work_node(ast.parse(cleaned, mode="eval").body, cleaned)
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


def _work_node(node: ast.AST, text: str) -> Fraction:
    """One node of a parsed expression, each figure as it is written; no eval and no exec."""
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)) and not isinstance(node.value, bool):
        if not math.isfinite(node.value):
            raise _Refused("the figure is too large to state")
        written = ast.get_source_segment(text, node) or repr(node.value)  # as it is written: a float keeps 17 digits of it
        if not node.value and re.search("[1-9]", re.split("[eE]", written)[0]):
            raise _Refused("the figure is too small to state")
        return Fraction(written)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, (ast.UAdd, ast.USub)):
        value = _work_node(node.operand, text)
        return -value if isinstance(node.op, ast.USub) else value
    if isinstance(node, ast.BinOp):
        left, right = _work_node(node.left, text), _work_node(node.right, text)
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


_BILL = ("boq_data", "historical_benchmarks", "drawing_data", "spec_data")
TAKES = ("expression", *_BILL, "variance_threshold_pct")
#: Names of one field.
SAME = (("expression", "expr"),)


def answer(request: Any, params: Optional[Dict] = None, threshold: Any = 10.0) -> Dict:
    """One request: a bill with what it is measured by, or an expression. ``request`` is the input, which may be what a request
    sent; ``params`` is what the product says beside it. Where the two differ it is refused. ``threshold``: the variance, in
    percent, when the call names none."""
    try:
        data = one_call(request, params, TAKES, SAME)
        expression = data.get("expression")
        if expression is None:
            return _compare(data, {"variance_threshold_pct": data.get("variance_threshold_pct", threshold)})
        if any(name in data for name in _BILL):
            return {"status": "error", "error": "give an expression to work, or a bill to compare, not both"}
        return _work_expression(expression)
    except NotOneCall as why:
        return {"status": "error", "error": str(why)}
    except _Refused as why:
        return {"status": "error", "error": str(why)}
    except ImportError:
        return {"status": "error", "error": "sympy is not installed; the comparison needs it"}
