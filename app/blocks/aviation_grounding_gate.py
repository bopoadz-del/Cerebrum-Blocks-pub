"""Aviation Grounding Gate — safety-critical answer verifier.

Scope (enforced in code):
- READS: retrieved chunks, drafted answer, query
- WRITES: verdict only (pass / block / flag-as-estimate)
- NEVER: fabricates, alters, or infers numeric values; never invents citations;
  never mutates the answer text beyond attaching verdict/disclosure.
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from app.core.typed_block import TypedBlock, Schema, ContentType


# Safety-critical domains: figures here must have explicit citations.
SAFETY_CRITICAL_DOMAINS = {"fare", "weight", "fuel", "capacity", "cargo", "revenue", "loyalty"}

# Units/currencies we recognise and normalise.
_WEIGHT_UNITS = {
    "kgs",
    "kg", "kilogram", "kilograms",
    "lb", "lbs", "pound", "pounds",
    "ton", "tons", "tonne", "tonnes",
    "mt", "metric ton", "metric tons",
}
_FUEL_UNITS = {
    "l", "ltr", "litre", "litres", "liter", "liters",
    "us gal", "us gallon", "us gallons", "gal", "gallon", "gallons",
    "kg", "kilogram", "kilograms",
    "lb", "lbs",
}
_CURRENCY_UNITS = {
    "sar", "usd", "eur", "gbp", "aed", "qar", "bhd", "kwd", "omr",
    "$", "€", "£", "﷼",
}
_CAPACITY_UNITS = {
    "pax", "passenger", "passengers", "seat", "seats",
    "kg", "kilogram", "kilograms", "lb", "lbs", "ton", "tons",
}
_RATIO_UNITS = {
    "%", "percent", "percentage", "pct",
}
_LOYALTY_UNITS = {
    "miles", "mile", "points", "point",
}
_TIME_UNITS = {
    "hour", "hours", "hr", "hrs",
    "minute", "minutes", "min", "mins",
    "second", "seconds", "sec", "secs",
}

_UNIT_CATEGORY_MAP = {
    "weight": _WEIGHT_UNITS,
    "fuel": _FUEL_UNITS,
    "fare": _CURRENCY_UNITS,
    "capacity": _CAPACITY_UNITS,
    "cargo": _WEIGHT_UNITS | _FUEL_UNITS | _CAPACITY_UNITS,
    "ratio": _RATIO_UNITS,
    "loyalty": _LOYALTY_UNITS,
    "time": _TIME_UNITS,
}

#: One name for each unit, and every way of writing it: the figures are read by this table alone. Two units of one
#: kind are not one unit: 500 kg is not 500 lb, 2,500 USD is not 2,500 SAR.
_CURRENCIES = {
    "SAR": "sar, ﷼, saudi riyal, saudi riyals", "USD": "usd, $, dollar, dollars, us dollar, us dollars", "EUR": "eur, €, euro, euros",
    "GBP": "gbp, £, pound sterling, pounds sterling", "AED": "aed, dirham, dirhams, uae dirham, uae dirhams", "QAR": "qar, qatari riyal, qatari riyals",
    "BHD": "bhd, bahraini dinar, bahraini dinars", "KWD": "kwd, kuwaiti dinar, kuwaiti dinars", "OMR": "omr, omani rial, omani rials",
}
_MEASURES = {
    "kg": "kg, kgs, kilo, kilos, kilogram, kilograms, kilogramme, kilogrammes", "lb": "lb, lbs", "ton": "ton, tons",
    "gram": "gram, grams, gramme, grammes", "tonne": "t, mt, tonne, tonnes, metric ton, metric tons, metric tonne, metric tonnes",
    "litre": "l, litre, litres, liter, liters, ltr, ltrs", "%": "%, pct, percent, percentage, per cent",
    "US gallon": "us gal, us gallon, us gallons", "imperial gallon": "imperial gallon, imperial gallons",
    "passenger": "pax, passenger, passengers", "seat": "seat, seats", "point": "point, points", "piece": "pc, pcs, piece, pieces",
    "mile": "mile, miles", "nautical mile": "nm, nmi, nautical mile, nautical miles", "knot": "kt, kts, knot, knots",
    "km": "km, kms, kilometre, kilometres, kilometer, kilometers", "km/h": "km/h, kmh, kph", "mph": "mph",
    "metre": "m, metre, metres, meter, meters", "cm": "cm, cms, centimetre, centimetres, centimeter, centimeters",
    "mm": "mm, millimetre, millimetres, millimeter, millimeters", "foot": "ft, foot, feet", "inch": "inch, inches",
    "m2": "m2, m², sqm, square metre, square metres, square meter, square meters",
    "m3": "m3, m³, cbm, cubic metre, cubic metres, cubic meter, cubic meters",
    "second": "sec, secs, second, seconds", "minute": "min, mins, minute, minutes", "hour": "h, hr, hrs, hour, hours",
    "day": "day, days", "week": "week, weeks", "month": "month, months", "year": "year, years",
    "°C": "°c, celsius, degrees c, degrees celsius", "°F": "°f, fahrenheit, degrees f, degrees fahrenheit",
}
#: A word -> the units it can name. A pound is a weight or an amount of money, a riyal one of three: it is the unit
#: of a source that has any of them, and of no other.
_SAME_UNIT: Dict[str, frozenset] = {
    **{word: frozenset({name}) for table in (_CURRENCIES, _MEASURES) for name, words in table.items() for word in words.split(", ")},
    **dict.fromkeys(("pound", "pounds"), frozenset({"lb", "GBP"})),
    **dict.fromkeys(("riyal", "riyals", "rial", "rials"), frozenset({"SAR", "QAR", "OMR"})),
    **dict.fromkeys(("dinar", "dinars"), frozenset({"KWD", "BHD"})),
    **dict.fromkeys(("gal", "gallon", "gallons"), frozenset({"US gallon", "imperial gallon"})),
}


def _ways(words: Any) -> str:
    """A pattern of these ways of writing, the longest first."""
    return "|".join(re.escape(word).replace(r"\ ", r"\s+") for word in sorted(words, key=len, reverse=True))


class AviationGroundingGateBlock(TypedBlock):
    """Safety-critical grounding gate for aviation answers.

    Returns a verdict and, if allowed, the original answer decorated with
    mandatory disclosures.  The answer text is never rewritten or interpolated
    with document content.
    """

    name = "aviation_grounding_gate"
    version = "1.0.0"
    description = (
        "Safety-critical grounding gate: every figure must trace to a "
        "retrieved chunk with matching unit/currency semantics."
    )
    layer = 3
    tags = ["aviation", "safety", "grounding", "citations", "compliance"]
    requires = []

    input_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["answer", "citations", "query"],
        optional_fields=["query_type", "confidence_threshold", "domain_context"],
        format_hints={},
    )

    output_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["status", "verdict"],
        optional_fields=[
            "allowed_response",
            "blocked_reason",
            "required_disclaimers",
            "figure_checks",
            "citation_coverage",
        ],
        format_hints={},
    )

    default_config = {
        "confidence_threshold": 0.75,
        "flag_threshold": 0.5,
        "require_citations_for": list(SAFETY_CRITICAL_DOMAINS),
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"answer": "...", "citations": [...], "query": "..."}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "verdict", "type": "text", "label": "Verdict"},
                {"name": "allowed_response", "type": "text", "label": "Allowed Response"},
                {"name": "blocked_reason", "type": "text", "label": "Blocked Reason"},
            ],
        },
        "quick_actions": [
            {"icon": "🛡", "label": "Ground answer", "prompt": "Check this aviation answer for grounding."},
        ],
    }

    # ------------------------------------------------------------------
    # Public entry point
    # ------------------------------------------------------------------

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}

        # --- Input validation -------------------------------------------------
        # This is a safety-critical gate: it verifies an answer against
        # citations. If the input is malformed or there is no answer to verify,
        # it must REFUSE with a clear error and never return a "pass" verdict.
        if not isinstance(input_data, dict):
            return {
                "status": "error",
                "verdict": "block",
                "blocked_reason": "Invalid input: expected a JSON object with 'answer', 'citations' and 'query'.",
            }
        data = input_data

        answer = data.get("answer", "")
        if answer is not None and not isinstance(answer, str):
            return {
                "status": "error",
                "verdict": "block",
                "blocked_reason": "Invalid input: 'answer' must be a string.",
            }
        answer = (answer or "").strip()

        citations = data.get("citations", []) or []
        if not isinstance(citations, list):
            return {
                "status": "error",
                "verdict": "block",
                "blocked_reason": "Invalid input: 'citations' must be a list of chunks.",
            }

        query_raw = data.get("query", "")
        query = (query_raw if isinstance(query_raw, str) else "").strip()

        # A grounding gate verifies an answer; with no answer there is nothing to
        # ground, so it can never pass. Refuse empty/whitespace answers rather
        # than passing vacuously (success on nothing).
        if not answer:
            return {
                "status": "error",
                "verdict": "block",
                "blocked_reason": "No answer provided to verify; a grounding gate cannot pass an empty answer.",
            }

        query_type = (data.get("query_type") or params.get("query_type") or "general").lower()
        threshold = float(
            data.get("confidence_threshold")
            or params.get("confidence_threshold")
            or self.config.get("confidence_threshold", 0.75)
        )
        flag_threshold = float(self.config.get("flag_threshold", 0.5))

        # Decide whether this query type is safety-critical.
        is_safety_critical = query_type in SAFETY_CRITICAL_DOMAINS or any(
            term in query.lower() for term in SAFETY_CRITICAL_DOMAINS
        )

        # The figures the citations hold, each with its unit.
        sources = [(figure, text) for text in map(_chunk_text, citations) for figure in _extract_figures(text)]

        # Extract candidate figures from the answer.
        figures = _extract_figures(_without_marks(answer, len(citations)))

        figure_checks: List[Dict[str, Any]] = []
        worst_verdict = "pass"
        blocked_reasons: List[str] = []

        for figure in figures:
            check = self._check_figure(figure, sources, threshold)
            figure_checks.append(check)
            verdict = check["verdict"]
            if verdict == "block":
                worst_verdict = "block"
                blocked_reasons.append(check["reason"])
            elif verdict == "flag-as-estimate" and worst_verdict != "block":
                worst_verdict = "flag-as-estimate"

        # If there are no figures but the query is safety-critical and asks for
        # a figure, we must block/flag because the answer failed to deliver a
        # grounded number.
        if is_safety_critical and not figures and _implies_numeric_answer(query):
            worst_verdict = "block"
            blocked_reasons.append(
                "Safety-critical query expects a numeric figure, but none was found in the answer."
            )

        # Compute citation coverage as a simple presence metric.
        citation_coverage = self._citation_coverage(answer, citations)

        required_disclaimers = ["Verify before operational use."]
        if worst_verdict == "flag-as-estimate":
            required_disclaimers.append(
                "This answer contains estimates or figures with weak citation coverage."
            )

        if worst_verdict == "block":
            return {
                "status": "success",
                "verdict": "block",
                "allowed_response": None,
                "blocked_reason": " ".join(blocked_reasons) or "Grounding gate blocked the answer.",
                "required_disclaimers": required_disclaimers,
                "figure_checks": figure_checks,
                "citation_coverage": citation_coverage,
            }

        # Pass or flag-as-estimate: decorate the original answer with verdict
        # and disclosures.  We do NOT rewrite or interpolate answer content.
        decorated = _decorate_answer(answer, worst_verdict, required_disclaimers)

        return {
            "status": "success",
            "verdict": worst_verdict,
            "allowed_response": decorated,
            "blocked_reason": None,
            "required_disclaimers": required_disclaimers,
            "figure_checks": figure_checks,
            "citation_coverage": citation_coverage,
        }

    # ------------------------------------------------------------------
    # Internal checks
    # ------------------------------------------------------------------

    def _check_figure(
        self, figure: Dict[str, Any], sources: List[Tuple[Dict[str, Any], str]], threshold: float
    ) -> Dict[str, Any]:
        """Return a verdict for a single extracted figure.

        A figure is traced to a figure of the sources: the same number and the
        same unit. The number alone, where one of the two has no unit, is weak
        coverage. The number with another unit only is another figure.
        """
        value = figure["value"]
        unit = figure.get("unit")
        category = _unit_category(unit)
        mine = _SAME_UNIT.get(unit or "", frozenset())

        same_value = [(_SAME_UNIT.get(f["unit"] or "") or _unit_near(f, text, mine)) for f, text in sources if f["value"] == value]
        value_in_corpus = bool(same_value)
        unit_compatible = any(mine & theirs for theirs in same_value)
        other_units = sorted({name for theirs in same_value for name in theirs})

        # Build an evidence score.
        score = 0.0
        if unit_compatible:
            score = 1.0
        elif value_in_corpus and (not mine or not all(same_value)):
            score = 0.5
        elif not value_in_corpus and not unit and re.fullmatch(r"(?:19|20)\d\d|2100", figure["raw"]):
            score = 0.5  # a year as likely as a figure: not blocked, and not passed as traced

        if score >= threshold:
            verdict = "pass"
            reason = "Figure is supported by retrieved chunks."
        elif score >= self.config.get("flag_threshold", 0.5):
            verdict = "flag-as-estimate"
            reason = (
                f"Figure {value} has weak citation coverage "
                + (f"(unit={unit}, category={category or 'unknown'})." if unit else
                   "(no unit that is known here" + (f"; it is written {figure['written']!r})." if figure.get("written") else ")."))
            )
        else:
            verdict = "block"
            reason = (
                f"Figure {value} could not be traced to a retrieved chunk "
                f"with matching unit/currency semantics (unit={unit})."
                + (f" The sources hold it as {', '.join(other_units)}." if value_in_corpus and other_units else "")
            )

        return {
            "figure": figure,
            "value_in_corpus": value_in_corpus,
            "unit_compatible": unit_compatible,
            "score": round(score, 3),
            "verdict": verdict,
            "reason": reason,
        }

    def _citation_coverage(self, answer: str, citations: List[Any]) -> Dict[str, Any]:
        """Return a coarse coverage metric (not a substitute for figure checks)."""
        citation_texts = [_chunk_text(c) for c in citations]
        tokens = set(re.findall(r"\b\w+\b", answer.lower()))
        if not tokens:
            return {"answer_tokens": 0, "cited_tokens": 0, "coverage_ratio": 0.0}

        cited_tokens = set()
        for text in citation_texts:
            text_tokens = set(re.findall(r"\b\w+\b", text.lower()))
            cited_tokens.update(tokens & text_tokens)

        return {
            "answer_tokens": len(tokens),
            "cited_tokens": len(cited_tokens),
            "coverage_ratio": round(len(cited_tokens) / len(tokens), 3),
        }


# ----------------------------------------------------------------------
# Helpers
# ----------------------------------------------------------------------

def _chunk_text(citation: Any) -> str:
    """Normalise a citation object or string to plain text."""
    if isinstance(citation, str):
        return citation
    if isinstance(citation, dict):
        return str(citation.get("text") or citation.get("content") or "")
    return str(citation)


def _without_marks(answer: str, citations: int) -> str:
    """The answer with blanks in place of the numbers that are no figure: "[2]" or "[1, 3]", which
    name a citation that was given, and the number of a list's line."""
    def blank(mark: re.Match) -> str:
        named = [int(n) for n in re.findall(r"\d+", mark.group(0))]
        return " " * len(mark.group(0)) if all(1 <= n <= citations for n in named) else mark.group(0)

    answer = re.sub(r"\[\s*\d+(?:\s*[,;–-]\s*\d+)*\s*\]", blank, answer)
    return re.sub(r"(?m)^\s*\d{1,2}[.)](?=\s)", lambda mark: " " * len(mark.group(0)), answer)


def _extract_figures(text: str) -> List[Dict[str, Any]]:
    """Extract numeric figures with optional units from text.

    Handles units/currency symbols both before and after the number,
    e.g. "$2,500" and "2,500 SAR".
    """
    figures: List[Dict[str, Any]] = []

    # Number with optional thousands separator and decimal.
    # The whole number, with separators or without; a sign is one only where no word or number stands before it.
    value_re = r"(?:(?<![\w.,])[+-])?(?:\d{1,3}(?:,\d{3})+(?!\d)|\d+)(?:\.\d+)?|\.\d+"
    # A code or a word stands alone; a sign ("$") may touch what is beside it.
    letters, signs = [w for w in _SAME_UNIT if w[-1].isalnum()], [w for w in _SAME_UNIT if not w[-1].isalnum()]
    money = {word for words in _CURRENCIES.values() for word in words.split(", ") if " " not in word}
    currency_re = f"(?:(?<![^\\W\\d_])(?:{_ways(money.intersection(letters))})|{_ways(money.intersection(signs))})"
    unit_re = f"(?:(?:{_ways(letters)})(?![\\w²³])|{_ways(signs)})"

    # Pattern: optional leading unit, value, optional trailing unit.
    pattern = re.compile(
        rf"(?P<pre_unit>{currency_re})?\s*(?P<value>{value_re})\s*(?P<post_unit>{unit_re})?",
        re.IGNORECASE,
    )

    for match in pattern.finditer(text):
        raw_value = match.group("value").replace(",", "")
        try:
            value = float(raw_value)
        except ValueError:
            continue

        # Skip fiscal periods (Q1, Q2, H1, H2) and ordinals (1st, 2nd, 3rd).
        start, end = match.span("value")
        prefix = text[start - 1 : start] if start > 0 else ""
        suffix = text[end : end + 2]
        if prefix.upper() in {"Q", "H"}:
            continue
        if suffix.lower() in {"st", "nd", "rd", "th"}:
            continue

        # Prefer trailing unit; fall back to leading unit.
        pre, post = (" ".join((match.group(g) or "").lower().split()) for g in ("pre_unit", "post_unit"))
        unit = pre if pre and len(post) == 1 and post.isalpha() else post or pre  # "$5 m" is no length

        figures.append({
            "value": value,
            "raw": match.group("value"),
            "unit": unit or None,
            "span": match.span(),
            **({} if unit else {"written": " ".join(text[max(0, start - 12):end + 16].split())}),
        })

    return figures


def _unit_category(unit: Optional[str]) -> Optional[str]:
    """Map a unit string to a high-level category."""
    if not unit:
        return None
    unit_norm = unit.lower().strip()
    names = _SAME_UNIT.get(unit_norm, frozenset())
    for category, units in _UNIT_CATEGORY_MAP.items():
        if unit_norm in units or any(names & _SAME_UNIT.get(word, frozenset()) for word in units):
            return category
    return None


def _unit_near(figure: Dict[str, Any], text: str, unit: frozenset) -> frozenset:
    """``unit`` when a source figure with no unit of its own has it close by, as under a
    heading "Fare (SAR)"; a word of it, never a part of another word nor one letter."""
    if not unit or figure["unit"]:
        return frozenset()
    start, end = figure["span"]
    near = text[max(0, start - 50):end + 50].lower()
    words = [word for word, names in _SAME_UNIT.items() if names & unit and not (len(word) == 1 and word.isalpha())]
    return unit if re.search(rf"(?<![^\W\d_])(?:{_ways(words)})(?![^\W\d_])", near) else frozenset()


def _implies_numeric_answer(query: str) -> bool:
    """Heuristic: does the query ask for a figure?"""
    keywords = [
        "how much", "what is the fare", "price", "cost", "weight", "fuel",
        "capacity", "how many seats", "passengers", "cargo", "load factor",
        "yield", "revenue",
    ]
    q = query.lower()
    return any(kw in q for kw in keywords)


def _decorate_answer(answer: str, verdict: str, disclaimers: List[str]) -> str:
    """Attach verdict and disclosures without mutating answer content."""
    suffix_parts = [f"[grounding_verdict={verdict}]"]
    for disclaimer in disclaimers:
        suffix_parts.append(f"[disclaimer: {disclaimer}]")
    suffix = "\n\n" + "\n".join(suffix_parts)
    return answer + suffix
