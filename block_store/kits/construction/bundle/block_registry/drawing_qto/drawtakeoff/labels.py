"""The labels of a title block and the value that stands after, beside or under each.

A value is looked for on its label's own line, then in the label's own ruled box, then in the box beside or under it. Where
no lines are ruled, the nearest text to the right or below is taken. No firm, person, place or numbering scheme is known.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any

from .cells import Rules
from .references import references

FIELDS = ("drawing_number", "drawing_title", "revision", "scale", "date", "drawn_by", "checked_by", "verified_by", "reviewed_by",
          "approved_by", "designed_by", "project_name", "client", "consultant", "contractor", "sheet_number", "discipline")
_LABELS = (
    ("drawing_number", r"(?:DRAWING|DRG|DWG)\.?\s*(?:NUMBER|NUM|NO|REF|#)\.?"),
    # some offices number the sheet and some write the drawing's number here: the value tells which
    ("sheet_no", r"(?:SHEET|SHT)\.?\s*(?:NUMBER|NUM|NO|#)\.?"),
    # the number of a plan or of a document is the drawing's own where no other label gives one
    ("document_no", r"(?:PLAN|DOCUMENT|DOC)\.?\s*(?:NUMBER|NUM|NO|REF|#)\.?"),
    ("drawing_title", r"(?:DRAWING\s+|SHEET\s+|DWG\.?\s+)?TITLE"),
    ("project_name", r"PROJECT(?:\s+(?:NAME|TITLE))?"),
    ("drawn_by", r"DRAWN(?:\s+BY)?|DRAFTED(?:\s+BY)?|DRAFTER|DRAFTSMAN"),
    ("checked_by", r"CHECKED(?:\s+BY)?|CHECKER"),
    ("verified_by", r"VERIFIED(?:\s+BY)?"),
    ("reviewed_by", r"REVIEWED(?:\s+BY)?"),
    ("approved_by", r"(?:APPROVED|AUTHORI[SZ]ED)(?:\s+BY)?"),
    ("designed_by", r"DESIGNED(?:\s+BY)?|DESIGNER"),
    ("scale", r"(?:ORIGINAL\s+)?SCALES?"),
    ("revision", r"REV(?:ISION)?\.?(?:\s*NO\.?)?"),
    ("date", r"DATE"),
    ("sheet_number", r"SHEET"),
    ("discipline", r"DISCIPLINE"),
    ("client", r"CLIENT|EMPLOYER|OWNER"),
    ("consultant", r"(?:(?:LEAD|MAIN|PRINCIPAL|DESIGN)\s+)?CONSULTANT|ENGINEER"),
    ("contractor", r"(?:MAIN\s+)?CONTRACTOR"),
)
LABEL = re.compile(r"(?<![A-Z0-9])(?:" + "|".join(f"(?P<{f}>{p})" for f, p in _LABELS) + r")(?![A-Z0-9])")
#: A label this reader has no field for: words that end with a colon, or one of the usual headings of a title block.
_OTHER = re.compile(r"((?:[^\W\d_][\w.&/()'\-]*\s+){0,4}[^\W\d_][\w.&/()'\-]*)\s*:\s*(.*)", re.DOTALL)
_OTHER_ALONE = re.compile(r"(?:PAPER\s+|SHEET\s+)?SIZE|STATUS|DESCRIPTION|SIGNATURE|SIGNED|INITIALS|AMENDMENTS?|PURPOSE OF ISSUE|ISSUED? FOR|KEY PLAN|LEGEND|"
                          r"FILE (?:NAME|PATH)|(?:JOB|CONTRACT|PROJECT) N(?:O|UMBER)\.?", re.IGNORECASE)
_FREE_SEPARATOR = re.compile(r"\s*[:=]\s*|\s+-\s+")
_SEPARATOR = re.compile(r"\s*[:=\-]\s*|\s*")
#: Fields whose value has a shape that can be checked, so that no separator is needed before it.
_SHAPED = frozenset({"drawing_number", "sheet_no", "document_no", "scale", "revision", "date", "sheet_number"})
PEOPLE = frozenset({"drawn_by", "checked_by", "verified_by", "reviewed_by", "approved_by", "designed_by"})
_MAY_WRAP = frozenset({"drawing_title", "project_name"})

SCALE = re.compile(r"(?<![\d:])1\s*:\s*\d[\d,]*(?![\d:])|N\.?T\.?S\.?(?![A-Z])|NOT\s+TO\s+SCALE|AS\s+(?:SHOWN|NOTED|INDICATED)", re.IGNORECASE)
_SCALE_WORD = re.compile(r"(?:AS\s+)?(?:SHOWN|NOTED|INDICATED)|VARIES", re.IGNORECASE)
DATE = re.compile(r"(?<!\d)(?:\d{1,2}[/.\-]\d{1,2}[/.\-](?:\d{4}|\d{2})|\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}|"
                  r"\d{1,2}[ \-](?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?[ \-]\d{2,4})(?!\d)", re.IGNORECASE)
_OF = re.compile(r"\d{1,4}\s*(?:OF|/)\s*\d{1,4}", re.IGNORECASE)
#: A sheet that is told by a number of its own and not by its place in a set: "A-101", "S4.1".
_CODED = re.compile(r"(?=[A-Z0-9\-_./]*\d)[A-Z]{1,5}[A-Z0-9]*(?:[-_./][A-Z0-9]+)*", re.IGNORECASE)
_SHEET = re.compile(r"\d{1,4}(?:\s*(?:OF|/)\s*\d{1,4})?(?![A-Z0-9])", re.IGNORECASE)
_NAME = re.compile(r"[^\W\d_][\w.'\-]*\.?", re.UNICODE)


def valid(field: str, value: str) -> str | None:
    """The value cut to what its field can hold; None when it holds no such thing."""
    value = " ".join(value.split()).strip(" :=")
    if not value or not re.search(r"\w", value):
        return None
    if field == "drawing_number":
        value = value.rstrip(".,;")
        fits = len(value) <= 60 and not re.fullmatch(r"[\d,]+\.\d+", value) and len(value.split()) <= 3 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 \-_./]*", value)
        return value if fits and any(c.isdigit() for c in value) and not _OF.fullmatch(value) else None
    if field == "sheet_no":
        return _OF.match(value).group(0) if _OF.match(value) else valid("drawing_number", value)
    if field == "document_no":
        return valid("drawing_number", value)
    if field == "sheet_number" and _CODED.fullmatch(value) and not _OF.fullmatch(value):
        return value
    if field == "revision":
        return value.upper() if re.fullmatch(r"[A-Za-z0-9]{1,3}(?:\.\d)?", value) else None
    if field in ("scale", "date", "sheet_number"):
        m = {"scale": SCALE, "date": DATE, "sheet_number": _SHEET}[field].match(value)
        if m is None and field == "scale":
            m = _SCALE_WORD.fullmatch(value)
        return m.group(0) if m else None
    if LABEL.fullmatch(value.upper()) or len(value) > 160:
        return None
    if field in PEOPLE and (len(value) > 40 or len(value.split()) > 5 or LABEL.match(value.upper())):
        return None  # a sentence is nobody's name, and nor is "SCALE A1"
    return value


def told_field(field: str, value: str) -> str:
    """The field a value belongs to: what stands by SHEET is a place in the set, or a number as by SHEET NO."""
    return "sheet_no" if field == "sheet_number" and re.search("[A-Za-z]", value) and not _OF.fullmatch(value) else field


def inline(text: str) -> tuple[dict[str, str], str | None]:
    """``(fields, the label that waits for its value)`` of one line that opens with a label."""
    upper = text.upper()
    if len(upper) != len(text) or not LABEL.match(upper):
        return {}, None
    marks = []
    for m in LABEL.finditer(upper):
        field, rest = m.lastgroup, text[m.end():]
        # a label word may stand inside a value ("PROJECT: ENGINEER HOUSE"): it opens a field only where a value follows it
        if not (m.start() == 0 or _FREE_SEPARATOR.match(rest) or (not rest.strip() and text[:m.start()].endswith("  "))
                or (field in _SHAPED and valid(field, _first(field, rest)))):
            continue
        marks.append((field, m.start(), m.end(), m.group(0)))
    if len(marks) > 1:  # "PROJECT MANAGEMENT CONSULTANT:" is a label of its own, not PROJECT and not CONSULTANT
        field, _, end, label = marks[0]
        rest = text[end:marks[1][1]]
        if re.search(r"\w", rest) and not rest.endswith("  ") and not _FREE_SEPARATOR.match(rest) and not (field in PEOPLE and label.endswith("BY")) and not (
                field in _SHAPED and valid(field, _first(field, rest))):
            return {}, None
    found: dict[str, str] = {}
    waiting = None
    for i, (field, _, end, label) in enumerate(marks):
        rest = text[end:marks[i + 1][1] if i + 1 < len(marks) else len(text)]
        free = _FREE_SEPARATOR.match(rest)
        if not rest.strip(" :=-."):
            waiting = field if i == len(marks) - 1 else None
            continue
        if free:
            value = valid(field, rest[free.end():])
        elif field in _SHAPED:
            value = valid(field, rest[_SEPARATOR.match(rest).end():])
            if value is not None and told_field(field, value) != field:
                value = None  # "SHEET A-102" with no colon points at another sheet
        elif field in PEOPLE and label.endswith("BY"):
            words = rest.split()
            value = valid(field, rest) if len(words) <= 4 and all(_NAME.fullmatch(w) for w in words) else None
        else:
            value = None  # a label word that goes on without a separator is a sentence, not a field
        if value is not None:
            found.setdefault(told_field(field, value), value)
    return found, waiting


def _first(field: str, rest: str) -> str:
    """The start of what follows a label, as far as its field's own shape can reach."""
    rest = rest[_SEPARATOR.match(rest).end():]
    if field in ("scale", "date", "sheet_number", "sheet_no"):
        return rest
    return rest.split(" ")[0] if rest else ""


def settle_sheet_no(fields: dict[str, Any]) -> bool:
    """What stood by SHEET NO, or by PLAN NO and DOCUMENT NO: "3 OF 12" is the sheet's place in the set, "A-101" the drawing's own number when no other
    label gives one. True when it was taken for the drawing's number."""
    value, document = fields.pop("sheet_no", None), fields.pop("document_no", None)
    if document is not None and not fields.get("drawing_number") and not (value and re.search("[A-Za-z]", value) and not _OF.fullmatch(value)):
        fields["drawing_number"] = document
    if value is None:
        return False
    if re.search("[A-Za-z]", value) and not _OF.fullmatch(value) and not fields.get("drawing_number"):
        fields["drawing_number"] = value
        return True
    if not fields.get("sheet_number"):
        fields["sheet_number"] = value
    return False


def fields_from_text(text: str) -> dict[str, Any]:
    """The labelled fields of a sheet's plain text, where a value stands on its label's own line. An empty label stays
    None: the next line may be another label's. The last one wins, for a title block mostly stands at the end."""
    out: dict[str, Any] = dict.fromkeys(FIELDS)
    for text_line in (text or "").splitlines():
        out.update(inline(text_line.strip())[0])
    settle_sheet_no(out)
    out["fields_found"] = sum(1 for f in FIELDS if out[f] is not None)
    return out


# ---------- labels in their places ----------
class Found:
    """One value a label gave: the cell of the label and the cells of the value."""

    def __init__(self, field: str, value: str, label: int, cells: list[int], ruled: bool = False) -> None:
        self.field, self.value, self.label, self.cells, self.ruled = told_field(field, value), value, label, cells, ruled


class Labelled:
    """The labels among the cells of one way, and what each of them gives. ``skip`` are the cells that belong to a note: a
    word such as APPROVED or DRAWING NO in a sentence is no label."""

    def __init__(self, cells: list[dict[str, Any]], rules: Rules, skip: set[int], width: float, height: float) -> None:
        self.cells, self.rules, self.width, self.height = cells, rules, width, height
        self.read = [({}, None) if i in skip else inline(c["text"]) for i, c in enumerate(cells)]
        self.is_label = [bool(r[0]) or r[1] is not None for r in self.read]
        self.other: dict[int, tuple[str, str]] = {}
        for i, c in enumerate(cells):
            if i in skip or self.is_label[i]:
                continue
            m = _OTHER.fullmatch(c["text"])
            if m and len(m.group(1)) <= 40 and not references(c["text"]):
                self.other[i] = (m.group(1), m.group(2).strip())
            elif _OTHER_ALONE.fullmatch(c["text"].strip(" .")):
                self.other[i] = (c["text"].strip(" ."), "")
        self.skip = skip
        self.found: list[Found] = []
        self.taken: set[int] = set()  # the cells that are some label's value
        self.empty: list[int] = []  # the labels that no value was found for
        for i in range(len(cells)):
            fields, waiting = self.read[i]
            self.found += [Found(f, v, i, []) for f, v in fields.items()]
            if waiting is not None:
                hit = self._value(i, waiting)
                if hit is None:
                    if not fields:
                        self.empty.append(i)
                else:
                    self.taken.update(hit.cells)
                    self.found.append(hit)

    def other_fields(self, inside: Callable[[dict[str, Any]], bool]) -> list[tuple[str, str, int, list[int]]]:
        """``(label, value, label cell, value cells)`` of the labels this reader has no field for."""
        out = []
        for i, (label, value) in self.other.items():
            if i in self.taken or not inside(self.cells[i]):
                continue
            if value:
                out.append((label, value, i, []))
                continue
            at = self.place(i)
            cells = [j for j in self._in(at) if j != i and self._free(j)] if at else []
            if at and not any(j != i and (self.is_label[j] or j in self.other) for j in self._in(at)) and 0 < len(cells) <= 6:
                self.taken.update(cells)
                out.append((label, " ".join(self.cells[j]["text"] for j in cells), i, cells))
        return out

    # ---------- where things stand ----------
    def _free(self, j: int) -> bool:
        return not self.is_label[j] and j not in self.other and j not in self.taken and j not in self.skip

    def _runs_on(self, j: int) -> bool:
        return j in self.skip and not self.cells[j]["numbered"] and j not in self.taken

    def place(self, i: int) -> tuple[float, float, float, float] | None:
        c = self.cells[i]
        return self._small(self.rules.box(c["x0"], c["y0"], c["x1"], c["y1"]))

    def _small(self, box: tuple[float, float, float, float] | None) -> tuple[float, float, float, float] | None:
        """The box, when it can be a cell of a title block and not a view or the frame of the sheet."""
        return box if box and box[2] - box[0] <= 0.5 * self.width and box[3] - box[1] <= 0.35 * self.height else None

    def _in(self, box: tuple[float, float, float, float]) -> list[int]:
        return [j for j, d in enumerate(self.cells) if box[0] <= (d["x0"] + d["x1"]) / 2 <= box[2] and box[1] <= (d["y0"] + d["y1"]) / 2 <= box[3]]

    # ---------- the value of a label that stands alone ----------
    def _value(self, i: int, field: str) -> Found | None:
        at = self.place(i)
        if at is None:
            return self._near(i, field, None)
        inside = [j for j in self._in(at) if j != i]
        if inside:
            return self._near(i, field, at)
        # the label has a box to itself: its value is in the box under it, or in the one beside it
        under = self._small(self.rules.box(at[0] + 1, at[3] + 1, at[2] - 1, at[3] + 2))
        if under and under[0] >= at[0] - 3 and under[2] <= at[2] + 3:
            cells = self._in(under)
            if cells:
                if not all(self._free(j) for j in cells):
                    return None
                below = self._small(self.rules.box(under[0] + 1, under[3] + 1, under[2] - 1, under[3] + 2))
                if field in _SHAPED and below and any(self._free(j) and valid(field, self.cells[j]["text"]) for j in self._in(below)):
                    return None  # the heading of a list: which of its rows is this sheet's is not told
                return self._take(i, field, cells, ruled=True)
        beside = self._small(self.rules.box(at[2] + 1, at[1] + 1, at[2] + 2, at[3] - 1))
        if beside and abs(beside[1] - at[1]) <= 3 and abs(beside[3] - at[3]) <= 3:
            cells = self._in(beside)
            if cells and all(self._free(j) for j in cells):
                return self._take(i, field, cells, ruled=True)
        return None

    def _take(self, i: int, field: str, cells: list[int], ruled: bool) -> Found | None:
        """The value from the cells of one box, top to bottom."""
        for j in cells:
            value = valid(field, self.cells[j]["text"])
            if value is not None:
                used = self._whole(j, cells) if field in _MAY_WRAP else [j]
                return Found(field, " ".join(self.cells[k]["text"] for k in used) if len(used) > 1 else value, i, used, ruled)
        return None

    def _whole(self, first: int, pool: list[int]) -> list[int]:
        """The cells of a title that stands in one ruled box, from its first words on: row by row, as long as the letters are
        about as large and the rows follow each other."""
        rows: list[list[int]] = []
        for k in sorted((k for k in pool if k == first or self._free(k) or self._runs_on(k)), key=lambda k: self.cells[k]["y1"]):
            if rows and self.cells[k]["y1"] - self.cells[rows[-1][0]]["y1"] <= 0.5 * max(self.cells[k]["size"], self.cells[rows[-1][0]]["size"]):
                rows[-1].append(k)
            else:
                rows.append([k])
        order = [k for row in rows for k in sorted(row, key=lambda k: self.cells[k]["x0"])]
        used = [first]
        for k in order[order.index(first) + 1:]:
            last, d = self.cells[used[-1]], self.cells[k]
            if not 0.6 <= (d["size"] or 1) / (self.cells[first]["size"] or 1) <= 1.6 or d["y1"] - last["y1"] > 3 * max(d["size"], last["size"]) + 4:
                break
            used.append(k)
        return used

    @staticmethod
    def _goes_on(last: dict[str, Any], d: dict[str, Any]) -> bool:
        """The next line of a title: under the last one, in letters of its size, and begun or centred in the same place."""
        drop, size = d["y0"] - last["y0"], max(d["size"], last["size"])
        if not 0.75 <= (d["size"] or 1) / (last["size"] or 1) <= 1.33 or not 0.5 < drop <= 2 * size + 4:
            return False
        middle = abs((d["x0"] + d["x1"]) - (last["x0"] + last["x1"])) / 2
        return abs(d["x0"] - last["x0"]) <= 10 or middle <= max(3.0, 0.5 * size)

    def _near(self, i: int, field: str, at: tuple[float, float, float, float] | None) -> Found | None:
        """The nearest text to the right of a label, or below it; within its ruled box when it has one."""
        cell = self.cells[i]
        pool = [j for j in (self._in(at) if at else range(len(self.cells))) if j != i]

        def right(d: dict[str, Any]) -> float | None:
            gap = d["x0"] - cell["x1"]
            far = at[2] - at[0] if at else max(60.0, 6 * cell["size"])
            level = abs(d["y1"] - cell["y1"]) <= 0.6 * max(d["size"], cell["size"]) or (
                at is not None and d["y0"] <= (cell["y0"] + cell["y1"]) / 2 <= d["y1"])
            return gap if -1 <= gap <= far and level and not (at is None and self._parted(cell, d)) else None

        def below(d: dict[str, Any]) -> float | None:
            drop = d["y0"] - cell["y0"]
            size = max(d["size"], cell["size"])
            reach = at[3] - at[1] if at else 2.5 * size + 4
            # a title is often set in the middle of its cell, and its label in the corner
            aside = 12 * cell["size"] if field in _MAY_WRAP else 10
            across = at is not None or (d["x0"] <= cell["x1"] + aside and d["x1"] >= cell["x0"] - 10)
            if not (0.5 < drop <= reach and across and d["y1"] > cell["y1"]):
                return None
            return None if at is None and self._parted(cell, d) else drop

        def nearest(distance: Callable[[dict[str, Any]], float | None]) -> int | None:
            near = [(d, abs(self.cells[j]["x0"] - cell["x0"]), j) for j in pool if (d := distance(self.cells[j])) is not None]
            j = min(near)[2] if near else None
            # when the next cell is a label, a note or another's value, this label's own cell is empty
            return j if j is not None and self._free(j) else None

        beside, under = nearest(right), nearest(below)
        order = [(beside, right), (under, below)]
        if beside is not None and under is not None and at is None and self._heads(beside):
            order.reverse()  # a row of headings with the values under them: the next heading is no value
        for j, _ in order:
            if j is None or (value := valid(field, self.cells[j]["text"])) is None:
                continue
            if j == under and field in _SHAPED and at is None and self._is_list(field, j):
                return None
            if j == under and self._one_phrase(i, field, j):
                return None
            used = self._whole(j, pool) if field in _MAY_WRAP and at is not None else [j]
            while field in _MAY_WRAP and at is None:
                following = [(self.cells[k]["y0"], k) for k in pool if k not in used and self._goes_on(self.cells[used[-1]], self.cells[k])
                             and not self._parted(self.cells[used[-1]], self.cells[k])]
                if not following or not self._free(min(following)[1]):
                    break
                used.append(min(following)[1])
            return Found(field, " ".join(self.cells[k]["text"] for k in used) if len(used) > 1 else value, i, used, at is not None)
        return None

    def _one_phrase(self, i: int, field: str, j: int) -> bool:
        """The words under a label without a colon are the rest of it: PROJECT and under it LOCATION, in the same letters."""
        a, b = self.cells[i], self.cells[j]
        return (field not in _SHAPED and field not in PEOPLE and not re.search(r"[:=]\s*$", a["text"]) and abs(a["size"] - b["size"]) <= 0.05 * a["size"]
                and b["y0"] - a["y0"] <= 1.6 * a["size"] and len(b["text"].split()) == 1)

    def _parted(self, a: dict[str, Any], b: dict[str, Any]) -> bool:
        """A ruled line runs between two texts, so they stand in two cells."""
        ya, yb = (a["y0"] + a["y1"]) / 2, (b["y0"] + b["y1"]) / 2
        left, right = sorted(((a["x0"] + a["x1"]) / 2, (b["x0"] + b["x1"]) / 2))
        return self.rules.between_rows(min(ya, yb), max(ya, yb), a["x0"], a["x1"]) or (
            self.rules.between_words(left, right, ya) and self.rules.between_words(left, right, yb))

    def _under(self, j: int) -> int | None:
        """The cell right under another one, in its column."""
        c = self.cells[j]
        near = [(d["y0"], k) for k, d in enumerate(self.cells) if k != j and 0.5 < d["y0"] - c["y0"] <= 2.5 * max(c["size"], d["size"]) + 4
                and d["x0"] <= c["x1"] and d["x1"] >= c["x0"] and d["y1"] > c["y1"]]
        return min(near)[1] if near else None

    def _heads(self, j: int) -> bool:
        k = self._under(j)
        return k is not None and self._free(k)

    def _is_list(self, field: str, j: int) -> bool:
        """The value under a label is followed by another of its kind: the label heads a list, and the first row of it is not
        this sheet's for being the first."""
        k = self._under(j)
        return k is not None and self._free(k) and valid(field, self.cells[k]["text"]) is not None and (
            field not in ("revision", "drawing_number") or re.search(r"\d", self.cells[k]["text"]) is not None or len(self.cells[k]["text"]) == 1)
