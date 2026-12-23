"""What a drawing sheet says in words: its title block, its notes, its written dimensions, its tables and the sheets it
points to. Nothing that is written on the sheet is left out: a text that has no place among these is listed as it stands.

A field is read by its label and by where its value stands: after the label, in its own ruled box, in the next cell to the
right, or in the cell under it. No firm, person, place or numbering scheme is known here. What was not read from a label
says so in ``sources``, and what cannot be told is None, with the texts it could be beside it.
"""

from __future__ import annotations

import re
from typing import Any

from . import tables as ruled
from .cells import (
    GAP,
    WAYS,
    Rules,
    cells_of,
    follows,
    frame,
    joined,
    one_each,
    turned,
    under_headings,
)
from .checks import Refused
from .labels import (
    DATE,
    FIELDS,
    LABEL,
    SCALE,
    Found,
    Labelled,
    fields_from_text,
    inline,
    settle_sheet_no,
)
from .pdf import (
    MOST_PAGE_BYTES,
    MOST_RULE_BYTES,
    Reader,
    lift_marks,
    opened,
    page_of,
    ruled_lines,
)
from .references import points_on, references
from .scan import UNSURE

__all__ = ["FIELDS", "fields_from_text", "read", "read_page", "title_block", "together"]

_CODE = re.compile(r"(?<![A-Z0-9])[A-Z0-9]+(?:[-_./][A-Z0-9]+)+(?![A-Z0-9])")
_MEASURE = re.compile(r"\d+(?:[.,/]\d+)*(?:MM|CM|M|KG|KN|KV|V|A)?(?:/\d+(?:MM|CM|M|KV|V|A)?)*")
_TAG = re.compile(r"[A-Z0-9]{1,8}(?:-[A-Z0-9]{1,8}){1,4}")
_SIZE = re.compile(r"(?:[\u00d8\u2300\u03c6R]\s*)?\d[\d,.]*(?:\s*(?:MM|CM|M))?(?:\s*[X\u00d7]\s*\d[\d,.]*(?:\s*(?:MM|CM|M))?)*(?:\s*\(?TYP\.?\)?)?", re.IGNORECASE)
_POSITION = re.compile(r"\d+\+\d+(?:\.\d+)?|-?\d+\.\d+\s*,\s*-?\d+\.\d+")
#: A table that fills more of the sheet than this is the frame of the sheet, not a schedule on it.
_MOST_OF_A_SHEET = 0.5
#: A grid with fewer of its cells written in is the lines of a view.
_WRITTEN_IN = 0.6


READ_FROM_A_PICTURE = ("This page was read from a picture by tesseract: check what matters against the sheet. Words it was not sure of are in unsure_texts "
                       "of read; words that run up a sheet, or are smaller than it can read, are not found.")


#: Ruled tables are looked for on a page with no more drawing instructions than this, in bytes: past it that takes minutes.
MOST_TABLE_BYTES = 4_000_000


def _key(text: str) -> str:
    return "".join(text.split()).upper()


# ---------- one page ----------
class _Way:
    """The texts of a page that run one way, in the frame where they are level."""

    def __init__(self, name: str, runs: list[dict[str, Any]], rules: Rules, width: float, height: float) -> None:
        self.name = name
        self.rules = rules.turned(name)
        self.cells = one_each(runs) if name == "slant" else cells_of(frame(runs, name), 2.0, GAP, self.rules)
        self.goes_on: list[int | None] = [None] * len(self.cells) if name == "slant" else follows(self.cells, self.rules)
        for c in self.cells:
            c.setdefault("numbered", False)
        self.notes = under_headings(self.cells, self.goes_on, self.rules, self._opens_a_field)
        for i in range(len(self.cells)):
            if self._goes_on_in_words(i):
                self.notes.add(i)
        across = (width, height) if name in ("level", "over", "slant") else (height, width)
        self.labelled = Labelled(self.cells, self.rules, self.notes, *across)
        self.block: tuple[float, float, float, float] | None = None

    def _opens_a_field(self, i: int) -> bool:
        """The cell opens with a label, and is not the next line of a sentence that ran on to it."""
        cell, before = self.cells[i], self.goes_on[i]
        fields, waiting = inline(cell["text"])
        if cell["numbered"] or not (fields or waiting):
            return False
        return before is None or (self._strong(i) and not points_on(self.cells[before]["text"]))

    def _strong(self, i: int) -> bool:
        """A label with its colon and a value, such as "SCALE: 1:50"."""
        text = self.cells[i]["text"]
        m = LABEL.match(text.upper())
        return bool(m and re.match(r"\s*[:=]", text[m.end():]) and inline(text)[0])

    def _goes_on_in_words(self, i: int) -> bool:
        """The cell is the next line of a sentence, so a word in it that looks like a label is none: "... REFER TO" and then
        "DRAWING NO. A-101", or "TO BE" and then "APPROVED BY THE ENGINEER"."""
        if self.cells[i]["numbered"]:
            return True
        j = self.goes_on[i]
        if j is None:
            return False
        above = self.cells[j]["text"]
        if j in self.notes:
            return not self._strong(i) or points_on(above)
        if any(inline(above)):
            return False
        return points_on(above) or (len(re.findall(r"[^\W\d_]{2,}", above)) >= 4 and not self._strong(i))


def read_page(written: Any, rules: Rules, tables: list[dict[str, Any]], number_pattern: re.Pattern | None,
              codes: dict[str, str]) -> dict[str, Any]:
    """The title block of a page and all else that it says. Every run of text on the page is put in one place.

    ``written`` has the page's ``runs``, its ``width`` and ``height``, and whether they were read from a picture (``ocr``)."""
    width, height = written.width, written.height
    runs = [r for r in written.runs if r.get("sure", 100.0) >= UNSURE]
    said = _Said([r["text"].strip() for r in written.runs if r.get("sure", 100.0) < UNSURE])
    ways = [_Way(name, here, rules, width, height) for name in WAYS if (here := [r for r in runs if r["way"] == name])]
    hits: list[tuple[_Way, Found]] = []
    for way in ways:
        # one word that runs up the sheet is no title block; three fields that do are
        if way.name == "level" or (way.name != "slant" and len({f.field for f in way.labelled.found}) >= 3):
            hits += [(way, f) for f in way.labelled.found]
    fields, sources, others, used = _settle(hits, width, height)

    placed: set[int] = set()
    texts: list[str] = []  # words of the title block that no field holds
    other_fields: dict[str, Any] = {}
    empty: list[str] = []
    labels: dict[str, list[str]] = {}  # each field's labels, as the sheet writes them
    for way in ways:
        _place_fields(way, [f for w, f in hits if w is way], [f for w, f in used if w is way], placed, texts, other_fields, empty, labels)
    # a schedule keeps its cells together; the title block's own grid is the title block
    kept = _tables(tables, written, placed, runs)
    for way in ways:
        for i, c in enumerate(way.cells):
            if way.block is not None and placed.isdisjoint(c["runs"]) and i not in way.notes and _inside(c, way.block):
                texts.append(c["text"])
                placed.update(c["runs"])

    out: dict[str, Any] = {**dict.fromkeys(FIELDS), **fields}
    pointed: dict[tuple[str, str], str] = {}
    for way in ways:
        for paragraph in joined(way.cells, way.goes_on):
            for kind, target, raw in references(paragraph):
                pointed.setdefault((kind, target), raw)
    elsewhere = {target for _, target in pointed}
    candidates = _candidates(ways, width, height, placed, texts, elsewhere)
    if number_pattern is not None:
        _by_pattern(out, sources, number_pattern, ways, texts, elsewhere)
    # a label that stands there without a value: what it should say is not written in letters, and another code is not it
    blank = {way.labelled.read[i][1] for way in ways for i in way.labelled.empty if (way.block and _inside(way.cells[i], way.block)) or (
        way.name == "level" and (way.cells[i]["y0"] > 0.85 * height or way.cells[i]["x0"] >= 0.75 * width))}
    if out["drawing_number"] is None and len(candidates) == 1 and not {"drawing_number", "sheet_no", "document_no"} & (blank | set(others)):
        out["drawing_number"], sources["drawing_number"] = candidates[0], "the only code in the title block"
    for field, shape in (("scale", SCALE), ("date", DATE)):
        printed = {" ".join(m.group(0).split()) for text in texts for m in shape.finditer(text)}
        if out[field] is None and len(printed) == 1 and field not in blank | set(others):
            out[field], sources[field] = printed.pop(), f"the only {field} in the title block"
    if out["discipline"] is None and codes and out["drawing_number"]:
        named = [codes[s] for s in re.split(r"[-_./\s]+", out["drawing_number"].upper()) if s in codes]
        if named:
            out["discipline"], sources["discipline"] = named[0], "discipline_codes"
    if written.ocr:  # read from a picture: the label told which field it is, and tesseract what it says
        sources = {f: "ocr" if how == "label" else f"{how} (ocr)" for f, how in sources.items()}
        doubts = [((r["x0"] + r["x1"]) / 2, (r["y0"] + r["y1"]) / 2) for r in written.runs if r.get("sure", 100.0) < UNSURE and any(c.isalnum() for c in r["text"])]
        for way, f in used:
            at = way.labelled.place(f.label) if way.name == "level" else None
            if at and sources.get(f.field) == "ocr" and any(at[0] < x < at[2] and at[1] < y < at[3] for x, y in doubts):
                sources[f.field] = "ocr, and a word in its box was not read surely (unsure_texts)"

    for way in ways:
        left = [r for r in runs if r["way"] == way.name and r["id"] not in placed]
        for cell in one_each(left) if way.name == "slant" else cells_of(frame(left, way.name), 1.5, 30.0, way.rules):
            said.add(cell["text"])
    if "document_no" in labels:
        labels.setdefault("document_number" if "document_number" in others else "drawing_number", []).extend(labels.pop("document_no"))
    if "sheet_no" in labels:
        labels.setdefault("drawing_number" if fields.get("drawing_number") in [f.value for _, f in used if f.field == "sheet_no"] else "sheet_number", []).extend(
            labels.pop("sheet_no"))
    out.update(sources=sources, labels=labels, labels_without_value=empty, other_values=others, other_fields=other_fields,
               title_block_texts=texts, drawing_number_candidates=candidates,
               title_candidates=_titles(ways, texts, width, height, {v.upper() for v in fields.values() if v and len(v) >= 4}))
    out["_words"], out["_said"], out["_references"], out["_tables"] = {t.upper() for t in (*texts, *out["title_candidates"])}, said, pointed, kept
    return out


def _place_fields(way: _Way, found: list[Found], used: list[Found], placed: set[int], texts: list[str], other_fields: dict[str, Any], empty: list[str], labels: dict[str, list[str]]) -> None:
    """Put the labels and their values in their place, and what a value left of its cell among the title block's words."""
    cells = way.cells
    way.block = block = _block_of(way, used)
    # a label elsewhere on the sheet, such as the scale under a view, belongs to what stands there
    mine = [f for f in found if f in used or (block is not None and _inside(cells[f.label], block))]
    for i in dict.fromkeys(f.label for f in mine):
        if _left_over(cells[i]["text"], [f for f in mine if f.label == i and not f.cells]):
            texts.append(cells[i]["text"])
        placed.update(cells[i]["runs"])
    for f in mine:
        label = cells[f.label]["text"] if f.cells else _label_in(cells[f.label]["text"], f.field)
        if label not in labels.setdefault(f.field, []):
            labels[f.field].append(label)
        for j in f.cells:
            placed.update(cells[j]["runs"])
            if _key(cells[j]["text"]).rstrip(".,;:=") not in _key(f.value):
                texts.append(cells[j]["text"])  # "1:500 @ A1": the scale holds a part of it
    if block is None:
        return
    for label, value, i, held in way.labelled.other_fields(lambda c: _inside(c, block)):
        ids = [r for j in (i, *held) for r in cells[j]["runs"]]
        if placed.isdisjoint(ids):
            placed.update(ids)
            before = other_fields.get(label)
            other_fields[label] = value if before in (None, value) else [*(before if isinstance(before, list) else [before]), value]
    for i, c in enumerate(cells):
        if placed.isdisjoint(c["runs"]) and i not in way.notes and _inside(c, block) and (way.labelled.is_label[i] or i in way.labelled.other):
            empty.append(c["text"])
            placed.update(c["runs"])


def _label_in(text: str, field: str) -> str:
    return next((text[m.start():m.end()] for m in LABEL.finditer(text.upper()) if m.lastgroup == field), text)


def _inside(cell: dict[str, Any], box: tuple[float, float, float, float]) -> bool:
    return box[0] <= (cell["x0"] + cell["x1"]) / 2 <= box[2] and box[1] <= (cell["y0"] + cell["y1"]) / 2 <= box[3]


def _block_of(way: _Way, mine: list[Found]) -> tuple[float, float, float, float] | None:
    """The place of the title block: round the labels that gave a field, and no wider than they and their boxes stand."""
    boxes = []
    if len({f.field for f in mine if f.ruled}) >= 3:
        mine = [f for f in mine if f.ruled]
    if len({f.field for f in mine}) < 2:
        # a form that is hardly filled in is told by its labels, each in its ruled cell
        bare = {way.labelled.read[i][1]: at for i in way.labelled.empty if (at := way.labelled.place(i))}
        if len(bare) < 3:
            return None
        boxes += bare.values()
    for f in mine:
        boxes += [tuple(way.cells[i][k] for k in ("x0", "y0", "x1", "y1")) for i in (f.label, *f.cells)]
        at = way.labelled.place(f.label)
        if at:
            boxes.append(at)
    whole = min(b[0] for b in boxes) - 10, min(b[1] for b in boxes) - 10, max(b[2] for b in boxes) + 10, max(b[3] for b in boxes) + 10
    # a ruled cell with a label that touches it is a part of it
    more = [at for i in range(len(way.cells)) if (way.labelled.is_label[i] or i in way.labelled.other) and (at := way.labelled.place(i))]
    first, grown = whole, True  # it goes on in its own strip, up or along, and not into the views beside it
    while grown:
        grown = False
        for at in list(more):
            touches = at[0] <= whole[2] and at[2] >= whole[0] and at[1] <= whole[3] and at[3] >= whole[1]
            in_line = (at[0] >= first[0] - 5 and at[2] <= first[2] + 5) or (
                first[2] - first[0] > first[3] - first[1] and at[1] >= first[1] - 5 and at[3] <= first[3] + 5)
            if touches and in_line:
                more.remove(at)
                whole, grown = (min(whole[0], at[0]), min(whole[1], at[1]), max(whole[2], at[2]), max(whole[3], at[3])), True
    return whole


def _left_over(text: str, found: list[Found]) -> bool:
    """A labelled line holds more words than its labels and their values."""
    rest = LABEL.sub(" ", text.upper())
    for f in found:
        for word in f.value.upper().split():
            rest = rest.replace(word, " ", 1)
    return bool(found) and re.search(r"\w", rest) is not None


def _settle(hits: list[tuple[_Way, Found]], width: float, height: float) -> tuple[dict[str, str], dict[str, str], dict[str, list[str]],
                                                                                  list[tuple[_Way, Found]]]:
    """``(fields, sources, other values, the finds that were used)``. Where labels give one field several values the one in the title block's
    usual place is it, along the foot of the sheet or down its right side; the rest are given beside it. Two different drawing
    numbers there are both left to whoever reads the answer."""
    def usual(way: _Way, f: Found) -> bool:
        c = way.cells[f.label]
        x0, y0, _, _ = turned((c["x0"], c["y0"], c["x1"], c["y1"]), {"up": "down", "down": "up"}.get(way.name, way.name))
        return y0 > 0.85 * height or x0 >= 0.75 * width

    by_field: dict[str, list[tuple[_Way, Found]]] = {}
    for way, f in hits:
        by_field.setdefault(f.field, []).append((way, f))
    sheet_no, document = by_field.pop("sheet_no", []), by_field.pop("document_no", [])
    fields: dict[str, str] = {}
    sources: dict[str, str] = {}
    others: dict[str, list[str]] = {}
    used: list[tuple[_Way, Found]] = []
    for field, found in by_field.items():
        here = [(w, f) for w, f in found if usual(w, f)]
        first = sorted(here or found, key=lambda hit: not hit[1].ruled)  # a value in its label's own box is the surest
        everything = list(dict.fromkeys(f.value for _, f in [*first, *found]))
        used += [hit for hit in first if hit[1].value == first[0][1].value or field == "drawing_number"]
        # two values that no ruled cell ties to their label: which is right is not told
        unclear = field == "drawing_number" or (field != "date" and not first[0][1].ruled)
        if unclear and len({f.value for _, f in first}) > 1:
            others[field] = everything
            continue
        fields[field] = first[0][1].value
        sources[field] = "label" if here else "label, outside the title block's usual places"
        if len(everything) > 1:
            others[field] = everything[1:]
    if sheet_no:
        values = list(dict.fromkeys(f.value for _, f in sheet_no))
        trial = {"sheet_no": values[0], "drawing_number": fields.get("drawing_number") or others.get("drawing_number")}
        field = "drawing_number" if settle_sheet_no(trial) else "sheet_number"
        if field not in fields:
            fields[field], sources[field] = values[0], "label"
        if more := [v for v in values if v != fields[field]]:
            others.setdefault(field, []).extend(more)
        used += sheet_no
    if document:
        values = list(dict.fromkeys(f.value for _, f in document))
        if "drawing_number" in fields or "drawing_number" in others:
            others["document_number"] = values
        elif len(values) == 1:
            fields["drawing_number"], sources["drawing_number"] = values[0], "label"
        else:
            others["drawing_number"] = values
        used += document
    return fields, sources, others, used


def _candidates(ways: list[_Way], width: float, height: float, placed: set[int], texts: list[str], elsewhere: set[str]) -> list[str]:
    """Every code along the foot and down the right side that could be the sheet's number. One that a note points to is
    another sheet's."""
    known = {_key(t) for t in texts}
    out: dict[str, None] = {}
    for way in ways:
        for i, c in enumerate(way.cells):
            if i in way.notes or (not placed.isdisjoint(c["runs"]) and _key(c["text"]) not in known):
                continue
            if way.name == "level" and not (c["y0"] > 0.85 * height or c["x0"] >= 0.80 * width):
                continue
            for m in _CODE.finditer(c["text"].upper()):
                code = m.group(0)
                if (len(code) >= 5 and re.search("[A-Z]", code) and re.search(r"\d", code) and not DATE.search(code)
                        and not _MEASURE.fullmatch(code) and code not in elsewhere):
                    out.setdefault(code)
    return list(out)


def _by_pattern(out: dict[str, Any], sources: dict[str, str], pattern: re.Pattern, ways: list[_Way], texts: list[str], elsewhere: set[str]) -> None:
    """The project's own form of a number: the labelled number when it has it, else the only one that no note points to."""
    own = pattern.search(out["drawing_number"] or "")
    if own and own.group(0):
        out["drawing_number"], sources["drawing_number"] = own.group(0), "number_pattern"
        return
    for where in (texts, [c["text"] for way in ways for i, c in enumerate(way.cells) if i not in way.notes]):
        hits = list(dict.fromkeys(m.group(0) for text in where for m in pattern.finditer(text) if m.group(0) and m.group(0).upper() not in elsewhere))
        if hits:
            out["drawing_number"] = hits[0] if len(hits) == 1 else None
            sources.pop("drawing_number", None)
            if len(hits) == 1:
                sources["drawing_number"] = "number_pattern"
            return


def _titles(ways: list[_Way], texts: list[str], width: float, height: float, values: set[str]) -> list[str]:
    """The words of the title block that could be a title, largest first. Where no label tells where it stands, those along the
    foot of the sheet and down its right side."""
    if not any(way.block for way in ways):
        texts = texts + [c["text"] for way in ways if way.name == "level" for i, c in enumerate(way.cells)
                         if i not in way.notes and not way.labelled.is_label[i] and (c["y0"] > 0.85 * height or c["x0"] >= 0.80 * width)]
    size = {c["text"]: c["size"] for way in ways for c in way.cells}
    out = [t for t in dict.fromkeys(sorted(texts, key=lambda t: -size.get(t, 0.0)))
           if len(re.findall(r"[^\W\d_]", t)) >= 4 and not _CODE.fullmatch(t.upper()) and not any(v in t.upper() for v in values)
           and not DATE.search(t) and not SCALE.fullmatch(t) and "\\" not in t and not references(t) and not re.search(r"WWW\.|@|\bNOTES?\b", t.upper())]
    return out


def _tables(found: list[dict[str, Any]], written: Any, placed: set[int], runs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The schedules among the ruled grids of a page. The words in their cells are the table's and are given there only."""
    out = []
    for table in found:
        cells = [c for row in (table["header"], *table["rows"]) for c in row if c]
        rows = table["row_count"] + bool(table["header"])
        x0, y0, x1, y1 = written.place(table["bbox"])
        if (table["column_count"] < 2 or rows < 2 or len(cells) < _WRITTEN_IN * table["column_count"] * rows
                or (x1 - x0) * (y1 - y0) > _MOST_OF_A_SHEET * written.width * written.height):
            continue
        inside = [r for r in runs if x0 <= (r["x0"] + r["x1"]) / 2 <= x1 and y0 <= (r["y0"] + r["y1"]) / 2 <= y1]
        if not inside or any(r["id"] in placed for r in inside):
            continue
        keys = [_key(c) for c in cells]
        placed.update(r["id"] for r in inside if any(_key(r["text"]) in k for k in keys))
        out.append(table)
    return out


class _Said:
    """The texts outside the title block, sorted by their form alone: a size, a tag, a position, a sentence."""

    def __init__(self, unsure: list[str]) -> None:
        self.notes: list[str] = []
        self.dimensions: list[str] = []
        self.positions: list[str] = []
        self.tags: dict[str, int] = {}
        self.short: dict[str, int] = {}
        self.repeated: dict[str, int] = {}
        self.unsure = unsure
        self._known: set[str] = set()

    def add(self, text: str) -> None:
        text = " ".join(text.split())
        if _POSITION.fullmatch(text):
            self.positions.append(text)
        elif _SIZE.fullmatch(text):
            self.dimensions.append(text)
        elif all(_TAG.fullmatch(t) and any(c.isdigit() for c in t) for t in text.split()):
            for tag in text.split():
                self.tags[tag] = self.tags.get(tag, 0) + 1
        elif len(text) <= 2:
            self.short[text] = self.short.get(text, 0) + 1
        elif text in self._known:  # the very same words: a note that differs by one figure is another note
            self.repeated[text] = self.repeated.get(text, 0) + 1
        else:
            self._known.add(text)
            self.notes.append(text)


# ---------- all pages ----------
def _read_pages(path: str, page: int | None, number_pattern: re.Pattern | None, codes: dict[str, str], reader: Reader,
                max_page_bytes: int = MOST_PAGE_BYTES) -> tuple[list[dict[str, Any]], dict[int, str], int]:
    out, unread = [], {}
    codes = {k.strip().upper(): v.strip() for k, v in codes.items()}
    with opened(path) as doc:
        for number in [page] if page is not None else range(1, doc.page_count + 1):
            sheet = page_of(doc, number)
            written = reader.written(sheet)
            if written.unread or not written.runs:
                unread[number] = written.unread or ("This page is empty." if written.blank else "This page has no text.")
            if not written.runs:
                continue
            lift_marks(sheet)  # when the words were read before, from another opening of the file, the marks are still on this one
            ruled_here, unlooked = ruled_lines(sheet, max(max_page_bytes, MOST_RULE_BYTES))
            if unlooked:
                unread[number] = (f"{unread[number]} " if number in unread else "") + unlooked
            rules = Rules((written.point(a), written.point(b)) for a, b in [*ruled_here, *written.lines])
            grids: list[dict[str, Any]] = []
            most = min(max_page_bytes, MOST_TABLE_BYTES) if max_page_bytes == MOST_PAGE_BYTES else max_page_bytes
            if not written.ocr and len(sheet.read_contents() or b"") > most:
                unread[number] = (f"{unread[number]} " if number in unread else "") + (
                    "Its drawing instructions are too many to look for ruled tables; the words of its tables are among the notes, "
                    "and a number in one can stand among the candidates. "
                    "Give a higher max_page_bytes, or ask for the tables of this page.")
            elif not written.ocr:
                grids = ruled.tables_on(sheet)
            out.append({**read_page(written, rules, grids, number_pattern, codes), "page": number, "read_by_ocr": written.ocr,
                        **({"note": READ_FROM_A_PICTURE} if written.ocr else {})})
        count = doc.page_count
    if not out:
        raise Refused(next(iter(unread.values())))
    # in a set of sheets the words that are not on every sheet are the likelier title
    everywhere = set.intersection(*(p["_words"] for p in out)) if len(out) > 1 else set()
    for p in out:
        p["title_candidates"].sort(key=lambda t: t.upper() in everywhere)
    return out, unread, count


def _shown(page: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in page.items() if not k.startswith("_")}


def title_block(path: str, *, page: int = 1, number_pattern: re.Pattern | None = None, discipline_codes: dict[str, str] | None = None,
                ocr: bool = True, ocr_language: str = "eng", max_page_bytes: int = MOST_PAGE_BYTES) -> dict[str, Any]:
    """The title block of one sheet, read as ``read`` does it: a word that stands in a schedule is no part of it."""
    pages, unread, _ = _read_pages(path, page, number_pattern, discipline_codes or {}, Reader(ocr, ocr_language), max_page_bytes)
    return one_title_block(pages[0], unread.get(page, ""))


def one_title_block(page: dict[str, Any], unread: str = "") -> dict[str, Any]:
    sheet = _shown(page)
    found = sum(1 for f in FIELDS if sheet[f] is not None)
    if not found and not sheet["drawing_number_candidates"] and not sheet["other_values"]:
        raise Refused("No title block was found on the page: no label such as DRAWING NO, TITLE, SCALE or REV has a value there."
                      + (f" {unread}" if unread else ""))
    return {"status": "success", "fields_found": found, **sheet, **({"not_read": unread} if unread else {})}


def read(path: str, *, page: int | None = None, number_pattern: re.Pattern | None = None, discipline_codes: dict[str, str] | None = None,
         reader: Reader | None = None, max_page_bytes: int = MOST_PAGE_BYTES) -> dict[str, Any]:
    """Every sheet's title block, and the notes, dimensions, tags, tables, markups and references of the drawing."""
    pages, unread, count = _read_pages(path, page, number_pattern, discipline_codes or {}, reader or Reader(), max_page_bytes)
    return {**together(pages, count), "errors": [f"page {n}: {why}" for n, why in unread.items()],
            "markups": ruled.markups(path, page=page)["markups"]}


def together(pages: list[dict[str, Any]], count: int) -> dict[str, Any]:
    """The sheets of a drawing as one answer. ``drawing`` holds the first sheet's title block and what all of them say."""
    many = len(pages) > 1
    drawing: dict[str, Any] = {k: v for k, v in _shown(pages[0]).items() if k != "page"}
    drawing["drafter"] = drawing["drawn_by"]
    drawing.update(notes=[], dimensions=[], positions=[], tags={}, short_texts={}, notes_repeated={}, unsure_texts=[], cross_refs=[], n_pages=count)
    seen = set()
    for p in pages:
        said, before = p["_said"], f"[Sheet {p['page']}] " if many else ""
        for key, texts in (("notes", said.notes), ("dimensions", said.dimensions), ("positions", said.positions), ("unsure_texts", said.unsure)):
            drawing[key] += [before + t for t in texts]
        for key, counted in (("tags", said.tags), ("short_texts", said.short), ("notes_repeated", said.repeated)):
            for text, n in counted.items():
                drawing[key][text] = drawing[key].get(text, 0) + n
        for (kind, target), raw in p["_references"].items():
            if (kind, target) not in seen:
                seen.add((kind, target))
                drawing["cross_refs"].append({"ref_type": kind, "target_drawing": target, "raw": raw, "page": p["page"]})
    drawing["cad_tags_filtered_count"] = sum(drawing["tags"].values())
    drawing["notes_repeated_count"] = sum(drawing["notes_repeated"].values())
    drawing["short_texts_count"] = sum(drawing["short_texts"].values())
    tables = [t for p in pages for t in p["_tables"]]
    return {"drawing": drawing, "sheets": [_shown(p) for p in pages], "tables": tables, "text": _as_text(drawing, tables)}


def _as_text(drawing: dict[str, Any], tables: list[dict[str, Any]]) -> str:
    """The drawing in words, for a search index."""
    head = drawing["drawing_number"] or "Drawing"
    if drawing["drawing_title"]:
        head += f" -- {drawing['drawing_title']}"
    more = [v for v in (drawing["discipline"], drawing["revision"] and f"Rev {drawing['revision']}") if v]
    lines = [head + (f" ({', '.join(more)})" if more else "")]
    facts = [f"{name}: {drawing[key]}" for name, key in (("Scale", "scale"), ("Date", "date"), ("Project", "project_name"),
                                                         ("Sheet", "sheet_number")) if drawing[key]]
    if facts:
        lines.append(" | ".join(facts))
    if drawing["title_block_texts"]:
        lines += ["", "Also in the title block:", *(f"- {t}" for t in drawing["title_block_texts"])]
    if drawing["notes"]:
        lines += ["", "Notes:", *(f"- {n}" for n in drawing["notes"])]
    for table in tables:
        lines += ["", "Table:", *(" | ".join(row) for row in (table["header"], *table["rows"]) if row)]
    if drawing["cross_refs"]:
        lines += ["", "References:", *(f"- {r['ref_type']}: {r['target_drawing']} ({r['raw']})" for r in drawing["cross_refs"])]
    return "\n".join(lines)
