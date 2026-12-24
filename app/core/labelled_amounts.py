"""The amounts of one kind in a document: a rent, a deposit, a unit price. Each is kept as it is stated, with its currency and
what it is per, and is known by the words that stand before or after it."""

from __future__ import annotations

import re
from typing import Any, Dict, List

from app.core.document_facts import parse_number
from app.core.stated_amounts import every_one


def amounts(text: str, kind: str, before: str = "", after: str = "", per: str = "") -> List[Dict[str, Any]]:
    """Every amount that has ``before`` in front of it, ``after`` behind it, or that is stated per ``per`` (patterns). One
    without a currency counts only behind its label, and says that none is stated."""
    found, start = [], 0
    while (number := parse_number(text, start)) is not None:
        begin, end = number["start"], number["end"]
        start = max(end, begin + 1)
        labelled = bool(before) and re.search(rf"(?:{before})(?:\s+(?:of|is|amounts?\s+to|in\s+the\s+(?:sum|amount)\s+of))?[\s:=\-(]*$", text[max(0, begin - 80):begin], re.IGNORECASE)
        behind = re.match(rf"[\s,(]*(?:{after})(?![A-Za-z])", text[end:end + 40], re.IGNORECASE) if after else None
        in_time = bool(per) and re.fullmatch(per, str(number.get("per") or ""), re.IGNORECASE)
        if number["percent"] or not (labelled or (number["currency"] and (behind or in_time))):
            continue
        end += behind.end() if behind and not in_time and not labelled else 0
        found.append({"type": kind, "value": " ".join(text[begin:end].split()).rstrip(".,;("), "confidence": 0.85,
                      "context": text[max(0, begin - 20):end + 20], "amount": number["value"],
                      "currency": number["currency"] or "not stated", **({"per": number["per"]} if number.get("per") else {})})
    return every_one(found)
