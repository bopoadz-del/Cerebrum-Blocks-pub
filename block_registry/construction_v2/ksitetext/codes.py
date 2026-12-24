"""The standards, grades and dates a sentence names, each read whole.

``standards_in``, ``grades_in`` and ``dates_in`` each give ``(start, end, fields)`` for a find; ``fields`` holds ``why`` where
what is written can be read in more than one way. Nothing is said of whether a code is asked for. Standard library only.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

from .units import END, UNIT, unit_of

_FLAGS = re.IGNORECASE
Find = tuple[int, int, dict[str, Any]]


class Places:
    """The places of a sentence that are taken; asked in the time of the place, however many there are."""

    def __init__(self, length: int) -> None:
        self.taken = bytearray(length)

    def take(self, start: int, end: int) -> None:
        self.taken[start:end] = b"\x01" * (end - start)

    def free(self, start: int, end: int) -> bool:
        return self.taken.find(1, start, end) < 0


_UNIT_BEHIND = re.compile(rf"\s{{0,3}}(?P<unit>{UNIT}){END}", _FLAGS)


def _is_measured(line: str, end: int) -> bool:
    """Whether a unit stands behind: "IS 40 MM" and "grade 300 mm below" name no code."""
    m = _UNIT_BEHIND.match(line, end)
    return bool(m) and m.group("unit") not in ("in", "no", "each") and unit_of(m.group("unit")) is not None


# ── Standards ────────────────────────────────────────────────────────────────
#: The bodies whose names are words or short: read in capitals only.
_CAPITALS = ("BS EN ISO", "DIN EN ISO", "NF EN ISO", "BS EN", "DIN EN", "NF EN", "EN ISO", "BS ISO", "ISO/IEC", "BS", "EN", "DIN", "IEC", "IEEE", "AS/NZS", "AS",
             "IS", "CSA", "JIS", "GB", "UL", "API", "SBC", "GSO", "ASME", "ANSI", "AWS", "ASCE", "SANS", "NACE", "SSPC", "GOST", "UNE", "UNI", "IBC", "IRC", "CIRIA")
_ANY_CASE = ("ISO", "ACI", "AISC", "SASO", "NFPA", "AASHTO", "NEMA", "ASHRAE", "Eurocode")
_PARTS = r"(?:(?:[-\u2013/]\d+[A-Z]?)|(?:\.\d+)|(?:/[A-Z]\d+(?:\.\d+)*[A-Z]?))*(?::\d{4})?(?:\s?\+\s?A\d+(?::\d{4})?)*(?:\(\d{4}\))?"
_NUMBER = rf"(?:[A-Z]{{1,2}}\s?)?\d+[A-Z]?{_PARTS}(?![A-Za-z0-9])"
_BODIES = "|".join(re.escape(b).replace(r"\ ", r"\s+") for b in _CAPITALS)
_STANDARD = re.compile(rf"(?<![A-Za-z0-9])(?P<body>{_BODIES}|(?i:{'|'.join(_ANY_CASE)}))(?:\s+|\s*-\s*(?=\d)|(?=\d))(?P<number>{_NUMBER})")
_ASTM_NUMBER = r"[A-Z]\s?\d+[A-Z]?(?:\s?/\s?[A-Z]?\s?\d+[A-Z]?)?(?:-\d{2,4}[a-z]?)?(?:\(\d{4}\))?(?![A-Za-z0-9])"
_ASTM = re.compile(rf"(?<![A-Za-z])ASTM(?:\s+(?:designation|standard)s?:?)?\s*(?P<number>{_ASTM_NUMBER})", _FLAGS)
_NEXT = r"\s*(?:,\s*(?:and\s+|or\s+)?|&\s*|and\s+|or\s+)"
_ASTM_NEXT = re.compile(rf"{_NEXT}(?P<number>(?-i:{_ASTM_NUMBER}))", _FLAGS)
#: "ACI 301, 318 and 350": a number of three figures or more that nothing else is counted by.
_NUMBER_NEXT = re.compile(rf"{_NEXT}(?P<number>(?-i:\d{{3,}}[A-Z]?{_PARTS}(?![A-Za-z0-9])))(?=\s*(?:[.;:,)]|$|(?:and|or|for|as|shall|is|are|unless|where|in|with|to|apply|applies)\b))", _FLAGS)


def standards_in(line: str, held: Places) -> list[Find]:
    found: list[Find] = []

    def put(start: int, end: int, fields: dict[str, Any]) -> None:
        held.take(start, end)
        found.append((start, end, fields))

    for m in _ASTM.finditer(line):
        if not held.free(m.start(), m.end()):
            continue
        at: re.Match[str] | None = m
        while at:
            number = re.sub(r"\s", "", at.group("number")).upper() if at is m else re.sub(r"\s", "", at.group("number"))
            put(at.start("number") if at is not m else at.start(), at.end(), {"value": f"ASTM {number}"} | ({} if at is m else {"body_from": "ASTM"}))
            at = _ASTM_NEXT.match(line, at.end())
    shouted = line.isupper()
    for m in _STANDARD.finditer(line):
        body, number = re.sub(r"\s+", " ", m.group("body")), re.sub(r"\s+", " ", m.group("number"))
        body = body.title() if body.lower() == "eurocode" else body.upper()
        if not held.free(m.start(), m.end()):
            continue
        fields: dict[str, Any] = {"value": f"{body} {number}"}
        if body in ("IS", "AS", "EN", "GB", "UNI", "UNE"):
            if _is_measured(line, m.end()) or not re.search(r"\d{2}", number):
                continue
            if shouted and body in ("IS", "AS"):
                fields["why"] = f"in a sentence of capitals {body} can be the word or the name of a standard"
        put(m.start(), m.end(), fields)
        at = _NUMBER_NEXT.match(line, m.end())
        while at and "why" not in fields and held.free(at.start("number"), at.end("number")):
            put(at.start("number"), at.end("number"), {"value": f"{body} {at.group('number')}", "body_from": m.group("body")})
            at = _NUMBER_NEXT.match(line, at.end("number"))
    return found


# ── Grades ───────────────────────────────────────────────────────────────────
_CODE = (r"(?-i:[A-Z]{1,2}\s\d{2,3}(?:/\d{2,3})?|[A-Z]{0,3}\d+[A-Za-z]{0,3}(?:[./\-][A-Z]?\d+[A-Z]?)*(?:\+[A-Z]+)?|(?:IX|IV|V?I{1,3}|V|X)[AB]?|[A-Z])"
         r"(?![A-Za-z0-9])")
_GRADE = re.compile(rf"\b(?P<word>grades?|class(?:es)?|types?|gr)\b\.?\s*[:\-]?\s*(?P<code>{_CODE})", _FLAGS)
_GRADE_NEXT = re.compile(rf"{_NEXT}(?P<code>{_CODE})", _FLAGS)
#: Codes that say what they are without the word "grade".
_BARE = re.compile(r"(?<![\w/\-])(?:L?C\s?\d{2,3}/\d{2,3}|B\d{3}[ABC]R?|S\d{3}(?:JR|J0|J2|K2|NL|N|ML|M|W)?|Fe\s?\d{3}[A-Z]?|C\s?\d{2,3}|M\s?\d{2,3}|A\d{2,3}(?=\s+steel))(?![\w/])")
_CONCRETE = re.compile(r"\b(?:concrete|cement|mix(?:es)?|grout|screed|blinding|mortar|slabs?|footings?|foundations?|rafts?|precast|compressive)\b", _FLAGS)
_FASTENER = re.compile(r"\b(?:bolts?|anchors?|threads?|threaded|studs?|screws?|nuts?|rods?|dowels?|washers?|holes?)\b", _FLAGS)


def grades_in(line: str, held: Places) -> list[Find]:
    found: list[Find] = []
    for m in _GRADE.finditer(line):
        at: re.Match[str] | None = m
        first = m.group("code")
        while at and held.free(at.start("code"), at.end("code")):
            code = re.sub(r"\s+", " ", at.group("code"))
            if at is not m and (not any(c.isdigit() for c in first) or re.sub(r"\d.*", "", code) != re.sub(r"\d.*", "", first)):
                break  # "Grade 40 and A615"
            if code[-1].isdigit() and _is_measured(line, at.end()):
                break  # "a grade 300 mm below", "Grade 60 ksi"
            start = at.start() if at is m else at.start("code")
            found.append((start, at.end(), {"value": code}))
            held.take(start, at.end())
            at = _GRADE_NEXT.match(line, at.end())
    for m in _BARE.finditer(line):
        code = re.sub(r"\s+", " ", m.group(0))
        if not held.free(m.start(), m.end()):
            continue
        if re.fullmatch(r"[CM]\s?\d{2,3}", code):
            near = line[max(0, m.start() - 200):m.end() + 200]
            if (code[0] == "M" and _FASTENER.search(near)) or not _CONCRETE.search(near):
                continue  # the size of a bolt or a section, or nothing says what: it is listed as a code
        found.append((m.start(), m.end(), {"value": re.sub(r"(?<=C) (?=\d)", "", code)}))
        held.take(m.start(), m.end())
    return found


# ── Dates ────────────────────────────────────────────────────────────────────
_MONTHS = "january february march april may june july august september october november december".split()
_MONTH_OF = {name[:n]: at for at, name in enumerate(_MONTHS, 1) for n in range(3, len(name) + 1)} | {"sept": 9}
_MONTH = (r"(?-i:" + "|".join(f"{m.title()}|{m.upper()}|{m[:3].title()}\\.?|{m[:3].upper()}\\.?" for m in _MONTHS) + r"|Sept\.?|SEPT\.?)(?![A-Za-z])")
_YEAR = r"(?P<y>(?:1[89]|2[01])\d{2})(?!\d)"
_FREE = r"(?<![\w.,/\-])"
_DATES = [re.compile(p, _FLAGS) for p in (
    rf"{_FREE}{_YEAR}(?P<s>[-/.])(?P<m>\d{{1,2}})(?P=s)(?P<d>\d{{1,2}})(?![\w/]|[-.]\d)",
    rf"{_FREE}(?P<d>\d{{1,2}})(?:st|nd|rd|th)?[\s\-/]*(?:day\s+of\s+|of\s+)?(?P<w>{_MONTH})[\s,\-/]*{_YEAR}",
    rf"{_FREE}(?P<d>\d{{1,2}})(?:st|nd|rd|th)?[\-/ ](?P<w>{_MONTH})[\-/ '\u2019](?P<yy>\d{{2}})(?![\w.,:]|\s*(?:{UNIT}){END})",
    rf"(?<![A-Za-z])(?P<w>{_MONTH})\s*(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s*,?\s+{_YEAR}",
    rf"(?<![A-Za-z])(?P<w>{_MONTH})[\s,\-]*{_YEAR}",
    rf"{_FREE}(?P<d>\d{{1,2}})(?:st|nd|rd|th)?\s+(?:day\s+of\s+|of\s+)?(?P<w>{_MONTH})(?!\s+(?:be|not)\b)",
    rf"(?<![A-Za-z])(?P<w>(?!(?-i:May|MAY)){_MONTH})\s+(?P<d>\d{{1,2}})(?:st|nd|rd|th)?(?![\w.,/]\w|\w)",
    rf"{_FREE}(?P<a>\d{{1,2}})(?P<s>[/.\-])(?P<b>\d{{1,2}})(?P=s)(?P<y>(?:1[89]|2[01])\d{{2}})(?![\w/]|[-.]\d)",
    rf"{_FREE}(?P<a>\d{{1,2}})(?P<s>[/\-])(?P<b>\d{{1,2}})(?P=s)(?P<yy>\d{{2}})(?![\w/]|[-.]\d)",
)]
_CLOCK = re.compile(r"(?<![\w.,:/\-])(?P<h>[01]?\d|2[0-4]):(?P<m>[0-5]\d)(?::[0-5]\d)?(?![\d:])(?P<half>\s?(?:[ap]\.?m\b\.?|hrs?\b|hours?\b|h\b))?", _FLAGS)
_CLOCK_BEFORE = re.compile(r"\b(?:at|from|by|before|after|until|till|to|and|between|time)\s+$", _FLAGS)


def _day(year: int, month: int, day: int) -> str | None:
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def dates_in(line: str, held: Places) -> list[Find]:
    found: list[Find] = []
    for pattern in _DATES:
        for m in pattern.finditer(line):
            if not held.free(m.start(), m.end()):
                continue
            part = m.groupdict()
            year = int(part["y"]) if part.get("y") else 2000 + int(part["yy"]) if part.get("yy") else None
            month = _MONTH_OF[part["w"].strip(".").lower()] if part.get("w") else int(part["m"]) if part.get("m") else None
            day = int(part["d"]) if part.get("d") else None
            fields: dict[str, Any] = {}
            if part.get("a"):
                a, b = int(part["a"]), int(part["b"])
                ways = [w for w in dict.fromkeys((_day(year, b, a), _day(year, a, b))) if w]
                if not ways:
                    continue
                fields = {"value": ways[0]} if len(ways) == 1 else {"value": None, "may_be": ways, "why": "the day or the month can stand first"}
            elif year and month and day:
                fields = {"value": _day(year, month, day)}
            elif year and month:
                fields = {"value": f"{year:04d}-{month:02d}"}
            elif month and day and _day(2000, month, day):
                fields = {"value": f"--{month:02d}-{day:02d}", "without_year": True}
            if not fields or (fields["value"] is None and "why" not in fields):
                continue
            found.append((m.start(), m.end(), {"kind": "date", **fields}))
            held.take(m.start(), m.end())
    for m in _CLOCK.finditer(line):
        sure = m.group("half") or m.group("h")[0] == "0" or _CLOCK_BEFORE.search(line[max(0, m.start() - 12):m.start()])
        if sure and held.free(m.start(), m.end()):
            found.append((m.start(), m.end(), {"kind": "time of day", "value": m.group(0).strip()}))
            held.take(m.start(), m.end())
    return found
