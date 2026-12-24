"""The facts of a text: every figure, grade, standard, date and duration in it, each with the whole sentence it stands in.

    read_facts("Do not place more than 50 m3 per day.")["facts"][0]
    -> value 50, unit "m3/day", sentence "Do not place more than 50 m3 per day.",
       words_that_decide ["Do not", "more than", "per day"], meaning "for the reader of the sentence"

What a sentence means is not said here: whether a thing is asked for or forbidden, a most or a least, the contract sum or
another amount. That is for the reader: a product's own language model, which is given each fact with its sentence and
quotes the sentence for what it says, or a person. ``words_that_decide`` are the words to look at, in the order written.

What cannot be read in one way is under ``not_read`` with its sentence, the reason and, where that can be told, the numbers
it may be. No digit of the text is in neither list. ``named`` holds the materials, papers, clauses and parties a sentence
names. This is one file in every block that reads text; a test holds them alike. Standard library only.
"""

from __future__ import annotations

import re
from typing import Any

from .deciding import words_that_decide
from .figures import finished, read_figures
from .numbers import Hand
from .sentences import Part, divide, join

MEANING = "for the reader of the sentence"
#: A sentence is given whole; one with a great many figures and no end is given in parts, or each figure would carry it all.
_WHOLE, _MOST, _STEP, _MORE = 600, 500_000, 1000, 400
_SMALL = 400  # of the part beside one that has no end

_NAMED = [(kind, name, re.compile(rf"\b(?:{pattern})\b", re.IGNORECASE)) for kind, name, pattern in (
    ("material", "concrete", r"concrete"), ("material", "rebar", r"rebars?|reinforcing\s+(?:steel|bars?)|reinforcement(?:\s+(?:steel|bars?))?"),
    ("material", "structural steel", r"structural\s+steel(?:work)?"), ("material", "steel", r"steel"), ("material", "cement", r"cement"),
    ("material", "aggregate", r"aggregates?"), ("material", "sand", r"sand"), ("material", "brick", r"bricks?|brickwork"), ("material", "block", r"blocks?|blockwork"),
    ("material", "glass", r"glass|glazing"), ("material", "aluminium", r"alumini?um"), ("material", "timber", r"timber|plywood"),
    ("material", "insulation", r"insulation"), ("material", "membrane", r"membranes?"), ("material", "waterproofing", r"waterproof(?:ing)?"),
    ("material", "tile", r"til(?:es?|ing)"), ("material", "gypsum", r"gypsum"), ("material", "paint", r"paint(?:s|ing)?"),
    ("paper", "shop drawing", r"shop\s+drawings?"), ("paper", "submittal", r"submittals?|submissions?"), ("paper", "test certificate", r"(?:mill\s+)?(?:test\s+)?certificates?"),
    ("paper", "material approval", r"materials?\s+approvals?"), ("paper", "mock-up", r"mock-?\s?ups?"), ("paper", "sample", r"samples?"),
    ("check", "test", r"tests?|tested|testing"), ("check", "inspection", r"inspect(?:s|ed|ions?|ing)?"), ("check", "witness", r"witness(?:es|ed|ing)?"),
    ("check", "hold point", r"hold[\s-]+points?"),
    ("clause", "payment", r"payments?"), ("clause", "liquidated damages", r"liquidated(?:\s+and\s+ascertained)?\s+damages|delay\s+damages|(?-i:LA?Ds?)"),
    ("clause", "retention", r"retention|retainage"), ("clause", "termination", r"terminat\w+"), ("clause", "advance payment", r"advance\s+payments?|mobili[sz]ation\s+advance"),
    ("clause", "performance bond", r"performance\s+(?:bond|security|guarantee)"), ("clause", "contract sum", r"contract(?:['\u2019]s)?\s+(?:value|sum|price|amount)"),
    ("clause", "variation", r"variations?(?:\s+orders?)?|change\s+orders?"), ("clause", "extension of time", r"extensions?\s+of\s+time|(?-i:EOT)"),
    ("clause", "completion", r"(?:substantial|practical|sectional)\s+completion|taking[\s-]over|handover"), ("clause", "milestone", r"milestones?"),
    ("party", "contractor", r"(?:sub-?)?contractors?(?!['\u2019])|builder"), ("party", "employer", r"employer|owner|client"), ("party", "engineer", r"engineer|consultant|architect"),
)]


def _flat(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


class _Around:
    """What is given with every fact of one part: its sentence, and the lines beside it that it may belong to."""

    def __init__(self, parts: list[Part], at: int, facts: int) -> None:
        part = parts[at]
        self.text, self.beside = part.text, {}
        self.whole = len(part.text) <= _WHOLE or len(part.text) * facts <= _MOST
        self.given: dict[int, dict[str, Any]] = {}
        if part.lead is not None and part.lead != at:
            self.beside["opened_by"] = _flat(parts[part.lead].text)[-_SMALL:]
        if at and not parts[at - 1].ended and at - 1 != part.lead:
            self.beside["line_before"] = _flat(parts[at - 1].text)[-_SMALL:]
        if not part.ended and at + 1 < len(parts) and parts[at + 1].lead != at:
            self.beside["line_after"] = _flat(parts[at + 1].text)[:_SMALL]

    def of(self, place: int) -> dict[str, Any]:
        step = 0 if self.whole else place // _STEP
        if step not in self.given:
            said = self.text
            if not self.whole:
                begin, end = max(0, step * _STEP - _MORE), min(len(said), (step + 1) * _STEP + _MORE)
                while begin and begin < step * _STEP and not said[begin - 1].isspace():
                    begin += 1
                while end < len(said) and end > (step + 1) * _STEP and not said[end].isspace():
                    end -= 1
                said = said[begin:end]
            row = {"sentence": _flat(said), **({} if self.whole else {"sentence_is_a_part": True}), **self.beside}
            told = [self.beside.get("opened_by"), self.beside.get("line_before"), row["sentence"], self.beside.get("line_after")]
            row["words_that_decide"], row["meaning"] = words_that_decide(" \n ".join(t for t in told if t)), MEANING
            self.given[step] = row
        return self.given[step]


def read_facts(text: str | list[str]) -> dict[str, list[dict[str, Any]]]:
    """``{"facts": [...], "not_read": [...], "named": [...]}`` of a text or of the texts of its pages, in the order written.

    Each row: ``kind`` (length, volume, money, time, percent, figure, grade, standard, date, code ...), ``value``, ``unit``,
    ``currency``, ``raw`` as written, ``sentence``, ``page`` (None for a text without pages), ``start`` and ``end`` in its page
    (in the text, without pages; ``ends_on_page`` where a page breaks inside it), ``words_that_decide`` and ``meaning``. A fact also has ``base_value`` in ``base_unit`` where
    a fixed factor gives it, ``per``, ``symbol`` ("f'c"), and ``together`` for a range, a tolerance or sides. A sentence that
    nothing ends has ``line_before`` and ``line_after``; an item of a list has ``opened_by``, the line that opens the list.
    A form feed in a text starts a new page. TypeError for what is no text, ValueError for a text that holds nothing."""
    if isinstance(text, str):
        pages = text.split("\f")
        numbered = len(pages) > 1
    elif isinstance(text, list) and all(isinstance(page, str) for page in text):
        pages, numbered = text, True
    else:
        raise TypeError(f"the text must be text, not {type(text).__name__}")
    if not any(page.strip() for page in pages):
        raise ValueError("the text is empty")
    body, printed = join(pages)
    hand = Hand(body.text)
    out: dict[str, list[dict[str, Any]]] = {"facts": [], "not_read": [], "named": []}

    def put(rows: list[tuple[int, int, str, dict[str, Any]]], around: _Around, where: Any) -> None:
        for start, end, name, fields in rows:
            page, begin = where(start)
            last, behind = where(end - 1)
            out[name].append({**fields, "page": page + 1 if numbered else None, "start": begin, "end": behind + 1,
                              **({"ends_on_page": last + 1} if last != page else {}), **around.of(start)})

    parts = divide(body.text)
    for at, part in enumerate(parts):
        rows = _rows(part.text, hand)
        if rows:
            put(rows, _Around(parts, at, len(rows)), lambda place, begin=part.start: body.at(begin + place))
    for page, begin, line in printed:
        rows = _rows(line, hand)
        if rows:
            put(rows, _Around([Part(0, line, True, None)], 0, len(rows)), lambda place, page=page, begin=begin: (page, begin + place))
    if printed:
        for rows in out.values():
            rows.sort(key=lambda r: (r["page"], r["start"]))
    return out


def _rows(text: str, hand: Hand) -> list[tuple[int, int, str, dict[str, Any]]]:
    rows = []
    if any(c.isdigit() for c in text) or _MAY_HOLD.search(text):
        for row in read_figures(text, hand):
            rows.append((*row["at"], "not_read" if row.get("why") or row["value"] is None else "facts", finished(row, text)))
    for kind, name, pattern in _NAMED:
        m = pattern.search(text)
        if m:
            rows.append((m.start(), m.end(), "named", {"kind": kind, "name": name, "raw": _flat(m.group(0))}))
    return rows


#: A sentence without a digit can still hold a grade, a fraction or a number in words.
_MAY_HOLD = re.compile(
    r"[\u00bc-\u00be\u2150-\u215e]|\b(?:grades?|class(?:es)?|types?|half|dozen|hundred|thousand|million|billion|trillion|lakh|crore|one|two|three|four|five|six|seven|eight|"
    r"nine|ten|eleven|twelve|\w+teen|twenty|thirty|forty|fifty|sixty|seventy|eighty|ninety)\b", re.IGNORECASE)
