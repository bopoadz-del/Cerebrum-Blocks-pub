"""What a document-analysis block reads from a text, whole: every entry, each quantity with its unit, one caller's rules.

Mixed into the v2 domain blocks before DomainBlockV2, whose list of entries ends at 50 and whose quantities are told apart
by their number alone.
"""

from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List

#: A number as it is written, thousands marks and decimals and a scale word included: "1,250", "12.5", "1.2 million".
NUMBER = r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)((?:\s*(?:thousand|million|billion))?)"
_SENTENCE_END = re.compile(r"(?<=[.!?])\s+|\n+")


class WholeExtraction:
    """See the module."""

    def _deduplicate_entities(self, items: List[Dict]) -> List[Dict]:
        """Each entry once. The same number in another unit is another entry; none is left out."""
        seen, unique = set(), []
        for item in items:
            key = (str(item.get("value", "")).strip().lower(), str(item.get("unit", "")).strip().lower())
            if key[0] and key not in seen:
                seen.add(key)
                unique.append(item)
        return unique

    def _quantities_in(self, text: str, kind: str, units: str) -> List[Dict[str, Any]]:
        """Every "number unit" of ``units`` (a regular expression) in the text."""
        return self._deduplicate_entities([
            {
                "type": kind,
                "value": " ".join((match.group(1) + match.group(2)).split()),
                "unit": match.group(3).lower(),
                "confidence": 0.85,
                "context": text[max(0, match.start() - 20):match.end() + 20],
            }
            for match in re.finditer(NUMBER + rf"\s*-?\s*({units})(?![A-Za-z])", text, re.IGNORECASE)
        ])

    @staticmethod
    def _where_said(text: str, risks: Dict[str, Dict[str, Any]]) -> List[Dict[str, str]]:
        """The sentence of every word the risk scores count. The score is a count of words: whether the sentence tells of a
        risk, or that there is none, is for its reader."""
        words: Iterable[str] = {word for found in risks.values() for word in found.get("indicators", [])}
        return [
            {"word": word, "sentence": sentence.strip()}
            for sentence in _SENTENCE_END.split(text) if sentence.strip()
            for word in sorted(words) if word in sentence.lower()
        ]
