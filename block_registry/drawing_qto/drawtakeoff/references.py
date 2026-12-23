"""The other sheets that the words of a sheet point to: "SEE SHEETS A-101 AND A-102", "REFER TO DRG. NO. H-801"."""

from __future__ import annotations

import re

_SHEET = r"(?:(?:SHEETS?|DRAWINGS?)\b|(?:SHTS?|DWGS?|DRGS?)\b\.?)"
_NO = r"(?:\s*(?:NUMBERS?|NOS?)\b\.?)"
_CODE = r"(?=[A-Z0-9\-_/.]*\d)[A-Z0-9]+(?:[-_/.][A-Z0-9]+)*(?![A-Z0-9])(?!\s*(?:MM|CM|M|KG|NOS?)\b)"
_LINK = r"\s*(?:,\s*(?:AND|OR)?|&|\+|;|\bAND\b|\bOR\b|\bTO\b|\bTHROUGH\b)\s*"
_LIST = rf"(?P<targets>{_CODE}(?:{_LINK}(?:{_SHEET}{_NO}?\s*[:.\-]?\s*)?{_CODE})*)"
_POINTS = r"(?:SEE|REF(?:ER(?:RED|ENCE)?)?|READ(?:\s+WITH)?|CONJUNCTION\s+WITH|SHOWN|DETAILED|INDICATED|PER|ALSO|WITH)"
_REFERENCES = tuple((kind, re.compile(pattern + _LIST, re.IGNORECASE)) for kind, pattern in (
    ("match_line", rf"MATCH\s*LINE\b[\s:.,\-]*(?:FOR\s+REFERENCE\s+)?(?:(?:REFER(?:ENCE)?|SEE)\s+(?:TO\s+)?)?{_SHEET}{_NO}?\s*[:.\-]?\s*"),
    ("continuation", rf"\bCONT(?:INUED|'?D|\.)?\.?\s*ON\s*(?:{_SHEET}{_NO}?)?\s*[:.\-]?\s*"),
    # "SEE SHEET", "REFER TO DRAWINGS", "AS SHOWN ON DRG. NO.", "FOR DETAILS REFER TO THE STRUCTURAL DRAWING": at most four words between
    ("reference", rf"\b{_POINTS}\b\.?\s*(?:TO|ON|IN|WITH)?\s*(?:(?!{_SHEET})[A-Z0-9][A-Z0-9/&.\-]*\s+){{0,4}}?{_SHEET}{_NO}?\s*[:.\-]?\s*"),
))
_ONE = re.compile(_CODE, re.IGNORECASE)
_BETWEEN = re.compile(rf"(?<![A-Z0-9\-_/.]){_SHEET}(?![A-Z0-9\-_/]){_NO}?", re.IGNORECASE)
#: What may stand at the end of a line whose next line opens with a drawing's number.
_OPEN_END = re.compile(rf"(?:\b{_POINTS}\b\.?(?:\s+(?:TO|ON|IN|WITH|THE))*|\bCONT(?:INUED|'?D|\.)?\.?\s*ON|{_LINK})\s*$", re.IGNORECASE)


def references(text: str) -> list[tuple[str, str, str]]:
    """``(kind, sheet pointed to, the words)`` in order. A match line's own "refer to sheet" is not a second reference."""
    out: list[tuple[int, str, str, str]] = []
    taken: list[tuple[int, int]] = []
    for kind, shape in _REFERENCES:
        for m in shape.finditer(text):
            if any(m.start() < end and start < m.end() for start, end in taken):
                continue
            taken.append(m.span())
            for one in _ONE.finditer(_BETWEEN.sub(" ", m.group("targets"))):
                code = re.sub(r"(?<=\d)MATCH$", "", one.group(0).upper().rstrip("."))  # two callouts plotted one on the other
                out.append((m.start(), kind, code, " ".join(m.group(0).split())))
    return [(kind, target, words) for _, kind, target, words in sorted(out, key=lambda r: r[0])]


def points_on(line: str) -> bool:
    """The line ends where the number of another sheet should come: "... REFER TO"."""
    return bool(_OPEN_END.search(line))
