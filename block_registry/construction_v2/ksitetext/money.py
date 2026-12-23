"""The contract sum a text states, whole: its figure, its "million", its currency and whether it is a limit.

    contract_sums("The contract sum is USD 2.5 million.")
    -> stated: 2.5 million, amount 2500000, USD

A figure that can be read two ways ("1.250" is one and a quarter or 1,250), or that other words part from "contract sum",
is listed as not read. A currency that the text does not name is None. Standard library only.
"""

from __future__ import annotations

import re
from decimal import Decimal
from typing import Any

from .quantities import number, sentences
from .wording import direction

_FLAGS = re.IGNORECASE
_NAMED = re.compile(r"\bcontract(?:['\u2019]s)?\s+(?:value|sum|price|amount)\b", _FLAGS)
_CURRENCY = r"[$€£¥₹]|(?-i:\b[A-Z]{3}\b)|(?-i:\b(?:Rs|SR|Dhs?|QR|KD|BD|RO|US\$))\.?"
_TIMES = {
    "k": 10**3, "thousand": 10**3, "m": 10**6, "mm": 10**6, "mn": 10**6, "mio": 10**6, "mln": 10**6, "mil": 10**6, "million": 10**6, "millions": 10**6,
    "b": 10**9, "bn": 10**9, "mrd": 10**9, "milliard": 10**9, "billion": 10**9, "billions": 10**9, "tn": 10**12, "trillion": 10**12,
    "lakh": 10**5, "lakhs": 10**5, "crore": 10**7, "crores": 10**7, "cr": 10**7,
}
_AMOUNT = re.compile(
    rf"(?P<before>{_CURRENCY})?\s*(?P<figure>\d+(?:[.,'\u2019]\d+|[ \u00a0\u202f]\d{{3}}(?!\d))*)"
    rf"(?:\s?(?P<times>{'|'.join(sorted(_TIMES, key=len, reverse=True))})\b\.?)?(?:\s*(?P<after>{_CURRENCY}))?", _FLAGS)
_IN_WORDS = re.compile(r"\b(?:one|two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|"
                       r"ninety)\b[\w\s\-]{0,120}?\b(?:hundred|thousand|million|billion|lakh|crore)s?\b", _FLAGS)
#: What may stand between "contract sum" and its figure and changes nothing of it.
_BETWEEN = re.compile(
    r"(?:\s|[:=(\-–—,]|\b(?:is|are|was|be|shall|will|of|the|a|an|sum|amount|amounts|amounting|total|totals|totalling|equal|equals|to|at|fixed|"
    r"agreed|stated|stands|being|in|for|lump|accepted|original|revised|excluding|including|incl|excl|vat|tax|taxes|approximately|about|approx|"
    r"not|exceed|exceeds|exceeding|more|less|than|up|maximum|minimum|max|min|limited|capped|least|most|no|greater|lower|higher|over)\b\.?)*", _FLAGS)


def amount(figure: str, multiplied: bool = False) -> tuple[Decimal | None, str]:
    """(the figure as a number, or why it is not certain). ``multiplied``: a word such as "million" follows it, so what
    stands behind a point or a comma can only be decimals when it is short."""
    plain = figure.replace("\u2019", "'")
    spaced = re.search(r"[ \u00a0\u202f]", plain)
    if spaced and not re.fullmatch(r"\d{1,3}(?:[ \u00a0\u202f]\d{3})+(?:[.,]\d{1,2})?", plain):
        return None, "the gaps in the figure do not group its thousands"
    if spaced and re.fullmatch(r"\d{1,3}[ \u00a0\u202f]\d{3}", plain):
        return None, "a gap in the figure: it can be one figure or two"
    if spaced:
        return Decimal(re.sub(r"[ \u00a0\u202f]", "", plain).replace(",", ".")), ""
    if re.fullmatch(r"\d+", plain):
        return Decimal(plain), ""
    if re.fullmatch(r"[1-9]\d{0,2}(?:'\d{3})+(?:\.\d+)?", plain):
        return Decimal(plain.replace("'", "")), ""
    if re.fullmatch(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|[1-9]\d?(?:,\d{2})+,\d{3}(?:\.\d+)?", plain):
        if multiplied and re.fullmatch(r"\d{1,3},\d{3}", plain):
            return None, "the comma can group thousands or stand before the decimals"
        return Decimal(plain.replace(",", "")), ""
    if re.fullmatch(r"[1-9]\d{0,2}(?:\.\d{3}){2,}(?:,\d+)?|[1-9]\d{0,2}(?:\.\d{3})+,\d+", plain):
        return Decimal(plain.replace(".", "").replace(",", ".")), ""
    if re.fullmatch(r"\d+,\d{1,2}", plain):
        return Decimal(plain.replace(",", ".")), ""
    if re.fullmatch(r"\d+\.\d+", plain):
        if re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", plain) and not multiplied:
            return None, "the point can group thousands or stand before the decimals"
        return Decimal(plain), ""
    return None, "the points and commas in the figure do not say where its decimals start"


def contract_sums(text: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(every contract sum the text states, the figures beside "contract sum" that were not read, with the reason)."""
    stated: list[dict[str, Any]] = []
    unread: list[dict[str, Any]] = []
    for _start, sentence in sentences(text):
        line = re.sub(r"\s", " ", sentence)
        named = list(_NAMED.finditer(line))
        for at, name in enumerate(named):
            end = named[at + 1].start() if at + 1 < len(named) else len(line)
            found = _AMOUNT.search(line, name.end(), end)
            if found is None:
                worded = _IN_WORDS.search(line, name.end(), min(end, name.end() + 160))
                if worded:
                    unread.append({"raw": worded.group(0).strip(), "reason": "the figure is written in words", "context": re.sub(r"\s+", " ", line).strip()[:400]})
                continue
            between = line[name.end():found.start()]
            raw = found.group(0).strip()
            coin = found.group("before") or found.group("after")
            context = re.sub(r"\s+", " ", line).strip()[:400]
            if not coin and (not found.group("times") or found.group("times") == "m") and re.match(r"\s*(?:[A-Za-z%°])", line[found.end():]):
                continue  # "fixed for 24 months", "clause 5 of": no amount of money, and listed as a quantity where it is one
            said, _rest, _read = direction(line[:found.start()], line[found.end():])
            if not _BETWEEN.fullmatch(between):
                why = "other words stand between it and the contract sum"
            elif "bound_unsure" in said or "negated" in said or "negated_unsure" in said:
                why = 'the sentence holds a "not", and the words leave open what it says of the figure'
            else:
                worth, why = amount(found.group("figure"), bool(found.group("times")))
                if not why:
                    times = found.group("times")
                    row = {"written": (found.group("figure") + (line[found.end("figure"):found.end("times")] if times else "")).strip(),
                           "amount": number(worth * _TIMES[times.lower()] if times else worth), "currency": coin, "context": context}
                    stated.append({**row, **({"bound": said["bound"]} if "bound" in said else {})})
                    continue
            unread.append({"raw": raw, "reason": why, "context": context})
    return stated, unread
