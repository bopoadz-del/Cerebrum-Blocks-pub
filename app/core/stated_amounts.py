"""Amounts and measures as a document states them: the figure with its currency, multiplier, unit and what it is per.

"$25,000 per month" and "$25,000 per year" are two statements, and so are "10,000 ft" and "10,000 m".
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

from app.core.document_facts import parse_number

_ADVERB = re.compile(r"[ \t]*(hourly|daily|weekly|monthly|quarterly|annually|yearly|per annum|p\.a\.)(?![A-Za-z])", re.IGNORECASE)
_PER = {"hourly": "hour", "daily": "day", "weekly": "week", "monthly": "month", "quarterly": "quarter"}
_NUMBER = r"(?<![\d.,])(?P<number>[-\u2212]?(?:\d{1,3}(?:[, \u00a0\u202f]\d{3})+|\d+)(?:\.\d+)?)"


def money(text: str, kind: str) -> List[Dict[str, Any]]:
    """Every amount with a currency, as entities whose value is the whole statement."""
    found, start = [], 0
    while (number := parse_number(text, start)) is not None:
        begin, end = number["start"], number["end"]
        start = max(end, begin + 1)
        if not number["currency"]:
            continue
        per = number.get("per")
        adverb = None if per else _ADVERB.match(text, end)
        if adverb:
            per, end = _PER.get(adverb.group(1).lower(), "year"), adverb.end()
        found.append(_entity(kind, text, begin, end, amount=number["value"], currency=number["currency"], per=per))
    return every_one(found)


def measures(text: str, kind: str, units: str, after: str = "") -> List[Dict[str, Any]]:
    """Every number followed by one of ``units`` (a pattern, longest first), with ``after`` (say, what a depth is measured along)."""
    pattern = re.compile(_NUMBER + rf"[ \t]?(?P<unit>{units})(?![A-Za-z\d])" + (rf"(?:[ \t]*(?P<after>{after})(?![A-Za-z]))?" if after else ""))
    found = []
    for m in pattern.finditer(text):
        amount = float(re.sub(r"[, \u00a0\u202f]", "", m["number"]).replace("\u2212", "-"))
        found.append(_entity(kind, text, m.start(), m.end(), amount=amount, unit=m["unit"], along=m["after"] if after else None))
    return every_one(found)


def _entity(kind: str, text: str, begin: int, end: int, **facts: Any) -> Dict[str, Any]:
    return {"type": kind, "value": " ".join(text[begin:end].split()), "confidence": 0.85,
            "context": text[max(0, begin - 20):end + 20], **{k: v for k, v in facts.items() if v is not None}}


def every_one(items: Iterable[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each statement once, in the order of the document, and none left out: a list cut short is not the list."""
    seen: Dict[str, Dict[str, Any]] = {}
    for item in items:
        key = str(item.get("value", "")).strip().lower()
        if key:
            seen.setdefault(key, item)
    return list(seen.values())
