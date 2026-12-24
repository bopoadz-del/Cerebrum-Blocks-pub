"""The other sheets that the words of a sheet point to: "SEE SHEETS A-101 AND A-102", "REFER TO DRG. NO. H-801", "DETAIL 5/A-501".

A range ("A-101 THRU A-104") gives its two ends; the sheets between them are told by its words."""

from __future__ import annotations

import re

_SHEET = r"(?:(?:SHEETS?|DRAWINGS?)\b|(?:SHTS?|DWGS?|DRGS?)\b\.?)"
_NO = r"(?:\s*(?:NUMBERS?|NOS?)\b\.?)"
_CODE = r"(?=[A-Z0-9\-_/.]*\d)[A-Z0-9]+(?:[-_/.][A-Z0-9]+)*(?![A-Z0-9])(?!\s*(?:MM|CM|M|KG|NOS?)\b)"
_LINK = r"\s*(?:,\s*(?:AND|OR)?|&|\+|;|\bAND\b|\bOR\b|\bTO\b|\bTHROUGH\b|\bTHRU\b)\s*"
#: A dash or a stroke that stands free joins two numbers only when they are written alike: "S-101 - S-104", not "S-101 - 2ND FLOOR".
_FREE = r"\s+[-\u2013\u2014/]\s+|\s*(?:[\u2013\u2014\u2026]|\.{2,3})\s*"
_LIST = rf"(?P<targets>{_CODE}(?:(?:{_LINK}|{_FREE})(?:{_SHEET}{_NO}?\s*[:.\-]?\s*)?{_CODE})*)"
_POINTS = r"(?:SEE|REF(?:ER(?:RED|ENCE)?)?|READ(?:\s+WITH)?|CONJUNCTION\s+WITH|SHOWN|DETAILED|INDICATED|PER|ALSO|WITH)"
#: A number that has the form of a drawing's by itself, with no word that says so: letters, a separator and figures, or a letter and three
#: figures. The letters of a body that writes standards make no drawing: "REFER TO BS-8110".
_STANDARD = r"(?:AASHTO|ACI|AISC|AISI|ANSI|API|AS|ASCE|ASHRAE|ASME|ASTM|AWS|BS|CEN|CSA|DIN|EN|GB|IBC|IEC|IEEE|IS|ISO|JIS|NF|NFPA|NZS|SBC|UBC|UL)"
_OWN = rf"(?!{_STANDARD}[A-Z]?[-_. ]?\d)(?:(?=[A-Z0-9\-_.]*\d{{2}})[A-Z]{{1,3}}(?:[-_.][A-Z0-9]+)+|[A-Z]{{1,2}}\d{{3,4}}[A-Z]?)(?![A-Z0-9])"
_MARK = r"(?:\d{1,3}[A-Z]?|[A-Z]\d{0,2})\s*/\s*"  # the detail before its sheet
_OWNS = rf"(?P<targets>(?:{_MARK})?{_OWN}(?:(?:{_LINK}|{_FREE})(?:{_MARK})?{_OWN})*)"
_VIEW = r"(?:DETAILS?|DETS?|DTLS?|SECTIONS?|SECTS?|ELEVATIONS?|ELEVS?|VIEWS?|PLANS?)\b\.?\s*(?:(?:NUMBER|NO)\b\.?\s*)?"
_REFERENCES = tuple((kind, re.compile(pattern, re.IGNORECASE)) for kind, pattern in (
    ("match_line", rf"MATCH\s*LINE\b[\s:.,\-]*(?:FOR\s+REFERENCE\s+)?(?:(?:REFER(?:ENCE)?|SEE)\s+(?:TO\s+)?)?{_SHEET}{_NO}?\s*[:.\-]?\s*{_LIST}"),
    ("continuation", rf"\bCONT(?:INUED|'?D|\.)?\.?\s*ON\s*(?:{_SHEET}{_NO}?)?\s*[:.\-]?\s*{_LIST}"),
    ("continuation", rf"\bCONT(?:INUATION|INUED|'?D|\.)?\.?\s*(?:ON|SEE|REFER\s+TO)\s*(?:{_SHEET}{_NO}?\s*[:.\-]?\s*{_LIST}|{_OWNS.replace('targets', 'owns')})"),
    # "SEE SHEET", "REFER TO DRAWINGS", "AS SHOWN ON DRG. NO.", "FOR DETAILS REFER TO THE STRUCTURAL DRAWING": at most four words between
    ("reference", rf"\b{_POINTS}\b\.?\s*(?:TO|ON|IN|WITH)?\s*(?:(?!{_SHEET})[A-Z0-9][A-Z0-9/&.\-]*\s+){{0,4}}?{_SHEET}{_NO}?\s*[:.\-]?\s*{_LIST}"),
    # the mark of a detail or a section over the sheet it is drawn on
    ("detail", rf"\b{_VIEW}(?P<targets>{_MARK}{_OWN}(?:(?:{_LINK}|{_FREE}){_MARK}{_OWN})*)"),
    ("detail", rf"\b{_VIEW}[A-Z0-9]{{1,3}}\s*(?:ON|IN|,)\s*{_OWNS}"),
    # a number alone: no word says that it is a drawing's, only its form
    ("number", rf"\b(?:SEE(?:\s+ALSO)?|REF(?:ER(?:\s+(?:ALSO\s+)?TO)?)?|AS\s+PER)\b\.?:?\s*{_OWNS}"),
))
_ONE = re.compile(_CODE, re.IGNORECASE)
_BETWEEN = re.compile(rf"(?<![A-Z0-9\-_/.]){_SHEET}(?![A-Z0-9\-_/]){_NO}?", re.IGNORECASE)
#: What may stand at the end of a line whose next line opens with a drawing's number.
_OPEN_END = re.compile(rf"(?:\b{_POINTS}\b\.?(?:\s+(?:TO|ON|IN|WITH|THE))*|\bCONT(?:INUED|'?D|\.)?\.?\s*ON|{_LINK})\s*$", re.IGNORECASE)


def _alike(code: str) -> str:
    """How a number is written: a run of letters as one letter, a run of figures as one figure."""
    return re.sub(r"[A-Z]+", "A", re.sub(r"\d+", "9", code.upper()))


def _targets(words: str, marked: bool) -> list[str]:
    """The numbers of a list. ``marked``: one may have the mark of its detail before it."""
    out: list[str] = []
    end = 0
    words = _BETWEEN.sub(" ", words)
    for one in _ONE.finditer(re.sub(rf"(?<![A-Z0-9\-_/.]){_MARK}(?={_OWN})", " ", words, flags=re.IGNORECASE) if marked else words):
        code = re.sub(r"(?<=\d)MATCH$", "", one.group(0).upper().rstrip("."))  # two callouts plotted one on the other
        between = one.string[end:one.start()].strip()
        if out and between in ("-", "\u2013", "\u2014", "/", "..", "...", "\u2026") and (_alike(code) != _alike(out[-1]) or not re.search("[A-Z]", code)):
            break
        end = one.end()
        pair = code.split("/")  # "E-101/E-102" is two numbers, "MVP/ST/0042" is one
        both = len(pair) > 1 and len({_alike(p) for p in pair}) == 1 and re.search("[A-Z]", pair[0]) and re.search(r"\d", pair[0])
        out += pair if both else [code]
    return out


def references(text: str) -> list[tuple[str, str, str]]:
    """``(kind, sheet pointed to, the words)`` in order. A match line's own "refer to sheet" is not a second reference."""
    out: list[tuple[int, str, str, str]] = []
    taken: list[tuple[int, int]] = []
    for kind, shape in _REFERENCES:
        for m in shape.finditer(text):
            name = "targets" if m.groupdict().get("targets") else "owns"
            start, end = m.span(name)
            if any(start < b and a < end for a, b in taken):
                continue
            taken.append((start, end))
            out += [(start, kind, code, " ".join(m.group(0).split())) for code in _targets(m.group(name), kind in ("detail", "number") or name == "owns")]
    return [(kind, target, words) for _, kind, target, words in sorted(out, key=lambda r: r[0])]


def points_on(line: str) -> bool:
    """The line ends where the number of another sheet should come: "... REFER TO"."""
    return bool(_OPEN_END.search(line))
