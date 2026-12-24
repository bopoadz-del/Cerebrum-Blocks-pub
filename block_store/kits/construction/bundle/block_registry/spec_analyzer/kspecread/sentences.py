"""A text as its sentences, each whole also where a line or a page ends inside it.

A PDF breaks a sentence at every line and at the foot of a page, and prints its header and its page number in between. A
sentence that is cut there loses its "not". So two lines are taken together unless something says that the first one is at
its end: a full stop, a colon before a list, an empty line, a new clause. What was in doubt is not hidden either: a part
that has no end keeps the part before and the part after it at its side (``Part.ended``), and an item of a list the line
that opens the list (``Part.lead``). Standard library only.
"""

from __future__ import annotations

import re
from bisect import bisect_right
from collections import Counter
from typing import NamedTuple

from .deciding import decides

#: Words after which a full stop ends nothing when a figure, a code or a small letter follows.
_SHORT = frozenset((
    "no", "nos", "nr", "approx", "ref", "fig", "figs", "incl", "excl", "e.g", "i.e", "eg", "ie", "cl", "sec", "gr", "art", "para", "vol", "dwg", "rev",
    "rs", "sr", "dh", "dhs", "mr", "mrs", "ms", "dr", "st", "eng", "messrs", "viz", "cf", "eq", "app", "ch", "pt", "ca", "vs", "dia", "diam", "u.s", "h.e",
))
#: ... and these only when no capital follows: "40 mm min. Cover" is at its end.
_OFTEN_LAST = frozenset(("max", "min", "etc", "thk", "wt", "ht", "ea", "pcs", "sq", "cu", "ltd", "co", "inc", "corp", "temp"))
#: A line that ends in one of these goes on in the next.
_GOES_ON = frozenset((
    "a an the of and or to for in into at on onto with from by is are was were be been being shall should must will would may might can could has have had "
    "per as that which who whose than then this these those it its their there where when while if but not no only also each every both between about "
    "approximately approx around over under above below using after before within during until nor neither never through including excluding across along "
    "against exceed exceeding exceeds least most less more greater fewer lower higher conform conforming comply complying accordance grade grades class type "
    "types use used cannot do does minimum maximum min max up equal either any all other such without except unless instead rather via "
    "astm aci bs en iso din iec nfpa aisc aashto asce aws ansi asme api csa jis ul "
    "usd eur gbp sar aed qar kwd bhd omr inr clause clauses section table drawing figure appendix annex no. nos. cl. gr. fig. sec. approx. max. min. ref."
).split())
_STATES = re.compile(
    r"\b(?:shall|must|should|may|will|can|cannot|could|would|is|are|was|were|be|been|has|have|had|does?|did|not|nor|never|none|neither|without|prohibit\w*|"
    r"forbid\w*|permit\w*|allow\w*|require\w*|us(?:e|es|ed|ing)|provide\w*|than|except|exclud\w*|instead|exceed\w*|from|where|when|if|unless)\b"
    r"|(?<!\d )(?<!\d)\bno\b(?!\.|\s*\d)|n['\u2019]t\b", re.IGNORECASE)
_NUMBERED = re.compile(r"(?:\d{1,3}(?:\.\d{1,3})+\.?|\d{1,3}[.)])\s+(?=[A-Z\"\u201c(])")
_ITEM = re.compile(r"\(?[a-z]{1,4}[.)]\s|\((?:[A-Z]|\d{1,3}|[ivxIVX]{1,5})\)\s?|\d{1,3}\)\s|[\u2022\u25cf\u25aa\u25a0\u2023\u25e6*]\s*|[-\u2013\u2014]\s+(?!\d)")
_BREAK = re.compile(r"[\n\f][\s\f]*|[.!?][\"'\u201d\u2019)\]]*(?=[ \t\u00a0])")
_END = re.compile(r"[.!?][\"'\u201d\u2019)\]]*$")
_LABEL = re.compile(r"(?:^|[\n\f])[ \t]*\(?(?:\d{1,3}(?:\.\d{1,3})*|[A-Za-z])\)?\.$")
_UNIT_FIRST = re.compile(r"(?:[kMG]?Pa|k?N/mm2|k?N/m2|psi|ksi|k?N|MN|kV|kVA|kW|MW|mm|cm|m[23\u00b2\u00b3]?|kg|%|\u00b0C|million|thousand|billion)(?![A-Za-z])")
_PAGE_NUMBER = re.compile(r"\W{0,3}(?:(?P<word>page|p\.|sheet)\s*)?(?P<n>\d{1,4})(?P<of>\s*(?:of|/)\s*\d{1,4})?\W{0,3}", re.IGNORECASE)
_BODY_LINE = re.compile(r"\b(?:grades?|class|type|astm|aci|bs|en|iso)\b|\d\s?(?:mm|cm|m|kg|t|mpa|kn|%|days?)\b", re.IGNORECASE)


class Part(NamedTuple):
    """A sentence, or a line that stands alone. ``start``: where it begins in the body."""

    start: int
    text: str
    ended: bool
    lead: int | None  # the place in the list of the line that opens the list this is an item of


class Body(NamedTuple):
    """The pages as one text without what is printed at the edge of each page, and the way back to the page."""

    text: str
    starts: list[int]
    places: list[tuple[int, int]]  # (page, where in the page) of each start

    def at(self, place: int) -> tuple[int, int]:
        n = bisect_right(self.starts, place) - 1
        page, begin = self.places[n]
        return page, begin + place - self.starts[n]


def _edge_lines(pages: list[str]) -> list[list[tuple[int, int]]]:
    """Where the running headers, footers and page numbers stand in each page. A line that can belong to a sentence is none."""
    edges: list[list[tuple[str, int, int]]] = []
    same: Counter[str] = Counter()
    alike: Counter[str] = Counter()
    offsets: Counter[tuple[str, int]] = Counter()
    for page, text in enumerate(pages):
        lines = [(m.start(), m.end()) for m in re.finditer(r"[^\n]*\S[^\n]*", text)]
        top = 1 if len(lines) == 2 else 2
        near = [("top", *at) for at in lines[:top]] + [("foot", *at) for at in lines[top:][-2:]] if len(lines) > 1 else []
        edges.append(near)
        for side, start, end in near:
            line = text[start:end].strip()
            same[line] += 1
            alike[re.sub(r"\d+", "#", line)] += 1
            number = _PAGE_NUMBER.fullmatch(line)
            if number:
                offsets[side, int(number.group("n")) - page] += 1
    out: list[list[tuple[int, int]]] = []
    for page, text in enumerate(pages):
        found = []
        for side, start, end in edges[page]:
            line = text[start:end].strip()
            number = _PAGE_NUMBER.fullmatch(line)
            if number:
                printed = number.group("word") or offsets[side, int(number.group("n")) - page] > 1
            else:
                printed = (same[line] > 1 or alike[re.sub(r"\d+", "#", line)] > 2) and len(line) > 3 and not decides(line) and not _BODY_LINE.search(line)
            if printed:
                found.append((start, end))
        out.append(found)
    return out


def join(pages: list[str]) -> tuple[Body, list[tuple[int, int, str]]]:
    """(the body, the lines at the edges of the pages as (page, where, text))."""
    edges = _edge_lines(pages) if len(pages) > 1 else [[] for _ in pages]
    parts: list[str] = []
    starts, places, printed, size = [], [], [], 0
    for page, text in enumerate(pages):
        at = 0
        for start, end in [*edges[page], (len(text), len(text))]:
            if start > at or not parts:
                starts.append(size)
                places.append((page, at))
                parts.append(text[at:start])
                size += start - at
            if end > start:
                printed.append((page, start, text[start:end]))
            at = end
        starts.append(size)
        places.append((page, len(text)))
        parts.append("\f")
        size += 1
    return Body("".join(parts), starts, places), printed


def _ends_nothing(before: str, after: str) -> bool:
    """Whether the full stop behind ``before`` is that of a short word or of a clause's number."""
    if _LABEL.search(before):
        return True
    if after[:1].islower():
        return True
    word = re.search(r"([A-Za-z][A-Za-z.]*)\.$", before[-16:])
    if not word:
        return False
    said = word.group(1).lower()
    if said in _SHORT:
        return said not in ("no", "nos", "nr", "app", "ch", "pt", "st") or bool(re.match(r"\(?[A-Z]{0,3}[-.]?\d", after)) or said == "st" and after[:1].isupper()
    if said in _OFTEN_LAST:
        return not after[:1].isupper()
    return len(said) == 1 and bool(re.search(r"(?:^|(?<![\dsSeE])\s)[A-Z]\.$", before[-16:]))  # "A. B. Example"; "Class A." and "35 °C." are at an end


def _line_break(before: str, gap: str, after: str, states: bool, in_list: bool) -> str:
    """What a break between two lines is: "end" of a sentence, "list" opens behind it, "cut" (a new part that nothing
    ended), or "" where the sentence goes on."""
    before = before.rstrip()
    if _END.search(before) and not _ends_nothing(before, after):
        return "end"
    item = _ITEM.match(after)
    last = re.search(r"([A-Za-z.']+|[,(/&\-\u2013\u2014$\u20ac\u00a3+=<>\u2264\u2265\u00b1])$", before)
    goes_on = bool(last) and (last.group(1)[0] in ",(/&-\u2013\u2014$\u20ac\u00a3+=<>\u2264\u2265\u00b1" or last.group(1).lower() in _GOES_ON)
    if goes_on or (after[:1].islower() and not item) or (before[-1:].isdigit() and _UNIT_FIRST.match(after)):
        return ""
    if before.endswith(":"):
        return "list"
    if _NUMBERED.match(after):
        return "cut"
    if item:
        return "" if states and not in_list else "cut"
    if "\f" in gap:
        return "" if states else "cut"
    if gap.count("\n") > 1:
        return "cut"
    line = after.split("\n", 1)[0]
    if sum(c.isalpha() for c in line) > 3 and line.isupper() and not before.rsplit("\n", 1)[-1].isupper():
        return "cut"  # a heading
    return "" if states else "cut"


def divide(body: str) -> list[Part]:
    """The parts of a text in the order written."""
    parts: list[Part] = []
    cut = line = 0
    states, lead = False, None

    def close(end: int, ended: bool) -> bool:
        nonlocal cut, states
        text = body[cut:end]
        real = bool(text.strip(" \t\r\n\f\u00a0"))
        if real:
            parts.append(Part(cut, text, ended, lead))
        cut, states = end, False
        return real

    for m in _BREAK.finditer(body):
        begin, end = m.span()
        sign = m.group(0)[0]
        if sign in "\n\f":
            if not states:
                states = bool(_STATES.search(body, max(line, cut), begin))
            line = end
            before, after = body[max(cut, begin - 80):begin], body[end:end + 80]
            if not before.strip():
                continue
            kind = _line_break(before, m.group(0), after, states, lead is not None)
            if not kind:
                continue
            real = close(begin, kind == "end")
            if kind == "list" and real:
                lead = len(parts) - 1
            elif kind == "end" and not (_ITEM.match(after) or _NUMBERED.match(after)):
                lead = None
        else:
            after = body[end:end + 24].lstrip()
            if _ends_nothing(body[max(cut, begin - 24):begin + 1], after):
                continue
            close(end, True)
            line = end
            if lead is not None and not _ITEM.match(after):
                lead = None
    close(len(body), bool(_END.search(body[-40:].rstrip())))
    return parts
