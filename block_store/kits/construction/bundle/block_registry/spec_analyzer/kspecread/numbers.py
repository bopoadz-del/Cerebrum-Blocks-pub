"""What number a figure or a row of words says, or why that is not certain.

    amount("1,250.5", hand)   -> 1250.5
    amount("1.250", hand)     -> no number: the point can group thousands; it may be 1.25 or 1250
    worded("twenty-one days") -> 21

Standard library only.
"""

from __future__ import annotations

import re
from decimal import Decimal

from .units import GAP

_FLAGS = re.IGNORECASE
_SP = r"[ \t\u00a0\u202f\r\n\f]"
#: No quantity of anything built is larger; a figure past it is a code, or a slip of the pen.
_LARGEST = Decimal(10) ** 18
_GROUPED = re.compile(r"[1-9]\d{0,2}(?:,\d{3})+(?:\.\d+)?|[1-9]\d?(?:,\d{2})+,\d{3}(?:\.\d+)?")
_GROUPED_BY_POINTS = re.compile(r"[1-9]\d{0,2}(?:\.\d{3}){2,}(?:,\d+)?|[1-9]\d{0,2}(?:\.\d{3})+,\d+")
#: The figures of a text that can be read in one way only: they tell how it writes its decimals.
_COMMA_HAND = re.compile(r"(?<![\d.,])(?:0,\d|\d{1,3}(?:\.\d{3})+,\d|\d{1,3}(?:\.\d{3}){2,}(?![\d.]))")
_POINT_HAND = re.compile(rf"(?<![\d.,])(?:0\.\d|\d{{1,3}}(?:,\d{{3}})+\.\d|\d{{1,3}}(?:,\d{{3}}){{2,}}(?![\d,])|\d+\.\d{{1,2}}{GAP}?(?:mm|cm|m|m2|m3|kg|t|MPa|kN)\b|\d+\.\d{{1,2}}{GAP}?%)")


class Hand:
    """Whether a text stands its decimals behind a point or behind a comma, where its own figures tell."""

    def __init__(self, text: str) -> None:
        comma, point = bool(_COMMA_HAND.search(text)), bool(_POINT_HAND.search(text))
        self.comma, self.point = comma and not point, point and not comma


def too_large(value: Decimal) -> bool:
    return abs(value) > _LARGEST


def grouped_by_points(written: str) -> bool:
    """ "1.250.000" is a figure; "3.2.4" is the number of a clause."""
    return bool(_GROUPED_BY_POINTS.fullmatch(written))


def amount(written: str, hand: Hand, money: bool = False, times: bool = False) -> tuple[Decimal | None, str, list[Decimal]]:
    """(the number, or None; why it is not certain; what it may be). ``times``: a multiplier follows, so what stands behind
    a point is a decimal."""
    plain = re.sub(r"\d", lambda m: str(int(m.group(0))), written)  # the digits of other hands
    plain = plain.replace("\u2019", "'").replace("\u066b", ".").replace("\u066c", ",")
    if "/" in plain:
        return None, "the figure is written as a fraction or beside a slash", []
    if "^" in plain:
        return None, "the figure is written as a power", []
    value = None
    if re.search(r"[\u00a0\u202f]", plain):
        if not re.fullmatch(r"[1-9]\d{0,2}(?:[\u00a0\u202f]\d{3})+(?:[.,]\d+)?", plain):
            return None, "the gaps in the figure do not group its thousands", []
        value = Decimal(re.sub(r"[\u00a0\u202f]", "", plain).replace(",", "."))
    elif re.fullmatch(r"\d+|\d*\.\d+", plain):
        value = Decimal(plain)
        if re.fullmatch(r"[1-9]\d{0,2}\.\d{3}", plain) and not times and (money or not hand.point):
            return None, "the point can group thousands or stand before the decimals", [value, Decimal(plain.replace(".", ""))]
    elif re.fullmatch(r"[1-9]\d{0,2}(?:'\d{3})+(?:\.\d+)?", plain):
        value = Decimal(plain.replace("'", ""))
    elif _GROUPED.fullmatch(plain):
        value = Decimal(plain.replace(",", ""))
        if re.fullmatch(r"\d{1,3},\d{3}", plain) and (times or hand.comma):
            return None, "the comma can group thousands or stand before the decimals", [Decimal(plain.replace(",", ".")), value]
    elif _GROUPED_BY_POINTS.fullmatch(plain):
        value = Decimal(plain.replace(".", "").replace(",", "."))
    elif re.fullmatch(r"\d+,\d+", plain):
        value = Decimal(plain.replace(",", "."))
        if not hand.comma:
            return None, "the comma does not group thousands: it can be a decimal comma, or part two figures", [value]
    if value is None:
        return None, "the points and commas in the figure do not say where its decimals start", []
    return (None, "larger than any quantity", []) if too_large(value) else (value, "", [])


# ── Multipliers ──────────────────────────────────────────────────────────────
WORD_TIMES = {"hundred": 100, "thousand": 10**3, "million": 10**6, "milliard": 10**9, "billion": 10**9, "trillion": 10**12, "lakh": 10**5, "crore": 10**7}
SHORT_TIMES = {"k": 10**3, "mn": 10**6, "mio": 10**6, "mln": 10**6, "m": 10**6, "mm": 10**6, "mrd": 10**9, "bn": 10**9, "b": 10**9, "tn": 10**12, "t": 10**12,
               "cr": 10**7}
_TIMES = "|".join(WORD_TIMES)
TIMES_WORD = re.compile(rf"(?:{_SP}{{0,4}}|-)(?P<w>{_TIMES})s?\b", _FLAGS)
_TIMES_SHORT = re.compile(rf"(?P<gap>{GAP}{{0,2}})(?P<l>k|mn|mio|mln|mm|mrd|m|bn|b|tn|t|cr)(?![A-Za-z0-9\u00b2\u00b3])(?P<stroke>(?=/[A-Za-z]))?", _FLAGS)
_PART = re.compile(rf"(?:{_SP}{{0,3}},{_SP}{{0,3}}|{_SP}{{1,3}})(?:and\s+)?(?P<n>\d[\d.,]*|(?:[a-z]+[\s\-]+){{1,5}}?)\s*(?P<w>{_TIMES})s?\b", _FLAGS)


def times_behind(text: str, end: int) -> tuple[int, int]:
    """(the multiplier written behind a figure in words, 1 for none; where it ends): "2 hundred thousand" is 2 times 100,000."""
    factor = 1
    m = TIMES_WORD.match(text, end)
    while m and (factor == 1 or WORD_TIMES[m.group("w").lower()] > factor):
        factor, end = factor * WORD_TIMES[m.group("w").lower()], m.end()
        m = TIMES_WORD.match(text, end)
    return factor, end


def short_times(text: str, end: int, money: bool) -> re.Match[str] | None:
    """The "M" of "SAR 45M/year". With no currency in front, a letter before a stroke is a unit's: "50 t/h"."""
    short = _TIMES_SHORT.match(text, end)
    return short if short and (money or short.group("stroke") is None) else None


def in_parts(text: str, start: int, end: int, hand: Hand) -> tuple[int, Decimal | None] | None:
    """(where it ends, what the parts are together) of "3 million 250 thousand"; None for a figure in one part."""
    factor, end_of_first = times_behind(text, end)
    if factor == 1:
        return None
    total, last, at, parts = amount(text[start:end], hand, times=True)[0], factor, end_of_first, 1
    while True:
        m = _PART.match(text, at)
        if not m:
            break
        times, behind = times_behind(text, m.start("w"))  # "two hundred thousand"
        if times >= last:
            break
        front = m.group("n").strip(" \t\r\n-")
        said = worded(front) if not front[0].isdigit() else []
        if not front[0].isdigit() and not (said and said[0][:2] == (0, len(front))):
            break  # "2 million people and one hundred doors"
        value = amount(front, hand, times=True)[0] if front[0].isdigit() else said[0][2]
        last, at, parts = times, behind, parts + 1
        total = None if total is None or value is None else (total * factor if parts == 2 else total) + value * last
    return (at, total) if parts > 1 else None


# ── Numbers in words ─────────────────────────────────────────────────────────
_ONES = {w: n for n, w in enumerate("one two three four five six seven eight nine ten eleven twelve thirteen fourteen fifteen sixteen seventeen eighteen nineteen".split(), 1)}
_TENS = {w: n * 10 for n, w in enumerate("twenty thirty forty fifty sixty seventy eighty ninety".split(), 2)}
_BIG = {w: WORD_TIMES[w] for w in ("thousand", "lakh", "million", "crore", "billion", "trillion")}
ANY_WORD = re.compile(rf"\b(?:{'|'.join((*_ONES, *_TENS, *_BIG, 'hundred', 'half', 'dozen'))})\b", _FLAGS)
_NEXT_WORD = re.compile(r"(?:\s+|\s?-\s?)(?P<and>and\s+)?(?P<w>[a-z]+)\b", _FLAGS)
_SHARE = re.compile(r"[\s\-]+(?:thirds?|quarters?|half|halves|fifths?|sixths?|eighths?|tenths?)\b|\s+and\s+(?:a|one)[\s\-]+(?:half|quarter|third)\b", _FLAGS)


def worded(text: str) -> list[tuple[int, int, Decimal | None]]:
    """(start, end, the number) of each number written in words; None for one that is no whole number ("half", "a dozen")."""
    found: list[tuple[int, int, Decimal | None]] = []
    done = 0
    for m in ANY_WORD.finditer(text):
        if m.start() < done:
            continue
        word, start, end = m.group(0).lower(), m.start(), m.end()
        article = re.search(r"\ban?\s+$", text[max(0, start - 4):start], _FLAGS)
        if article and (word in ("half", "dozen", "hundred") or word in _BIG):
            start -= len(article.group(0))
        if word in ("half", "dozen"):
            found.append((start, end, None))
        else:
            value, end = _number_from(text, word, end)
            share = _SHARE.match(text, end)
            found.append((start, share.end(), None) if share else (start, end, Decimal(value)))
        done = found[-1][1]
    return found


def _number_from(text: str, word: str, end: int) -> tuple[int, int]:
    """The number that starts with ``word``, as far as the words behind it go on with it: "two and four days" are two."""
    total, part = (_BIG[word], 0) if word in _BIG else (0, 100 if word == "hundred" else _ONES.get(word) or _TENS[word])
    last, big = word, _BIG.get(word, 0)
    while True:
        n = _NEXT_WORD.match(text, end)
        if not n:
            return total + part, end
        word, joined, after_big = n.group("w").lower(), bool(n.group("and")), last == "hundred" or last in _BIG
        if joined and not after_big:
            return total + part, end
        if word == "hundred" and 0 < part < 20 and not joined:
            part *= 100
        elif word in _BIG and not joined and part and (not big or _BIG[word] < big):
            total, part, big = total + part * _BIG[word], 0, _BIG[word]
        elif word in _BIG and not joined and not part and _BIG[word] > big:
            total, big = total * _BIG[word], 0  # "a thousand million"
        elif word in _ONES and (after_big or (last in _TENS and _ONES[word] < 10)):
            part += _ONES[word]
        elif word in _TENS and after_big:
            part += _TENS[word]
        else:
            return total + part, end
        last, end = word, n.end()
