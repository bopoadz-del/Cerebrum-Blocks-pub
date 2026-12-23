"""What a drawing sheet says in words: its title block, its notes, its written dimensions and the sheets it points to.

A field is read by its label and by where its value stands: after the label, in the next cell to the right, or in the cell
under it. No firm, person, place or numbering scheme is known here. What was not read from a label says so in ``sources``,
and what cannot be told is None.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable
from typing import Any

from . import scan
from .checks import Refused
from .pdf import LITTLE_TEXT, is_picture, opened, page_of, upright_spans

FIELDS = ("drawing_number", "drawing_title", "revision", "scale", "date", "drawn_by", "checked_by", "approved_by", "designed_by",
          "project_name", "client", "consultant", "contractor", "sheet_number", "discipline")
_LABELS = (
    ("drawing_number", r"(?:DRAWING|DRG|DWG|SHEET)\.?\s*(?:NUMBER|NUM|NO|#)\.?"),
    ("drawing_title", r"(?:DRAWING\s+|SHEET\s+|DWG\.?\s+)?TITLE"),
    ("project_name", r"PROJECT(?:\s+(?:NAME|TITLE))?"),
    ("drawn_by", r"DRAWN(?:\s+BY)?|DRAFTED(?:\s+BY)?|DRAFTER|DRAFTSMAN"),
    ("checked_by", r"CHECKED(?:\s+BY)?|CHECKER"),
    ("approved_by", r"(?:APPROVED|AUTHORI[SZ]ED)(?:\s+BY)?"),
    ("designed_by", r"DESIGNED(?:\s+BY)?|DESIGNER"),
    ("scale", r"SCALES?"),
    ("revision", r"REV(?:ISION)?\.?(?:\s*NO\.?)?"),
    ("date", r"DATE"),
    ("sheet_number", r"SHEET"),
    ("discipline", r"DISCIPLINE"),
    ("client", r"CLIENT|EMPLOYER|OWNER"),
    ("consultant", r"CONSULTANT|ENGINEER"),
    ("contractor", r"CONTRACTOR"),
)
_LABEL = re.compile(r"(?<![A-Z0-9])(?:" + "|".join(f"(?P<{f}>{p})" for f, p in _LABELS) + r")(?![A-Z0-9])")
_FREE_SEPARATOR = re.compile(r"\s*[:=]\s*|\s+-\s+")
_SEPARATOR = re.compile(r"\s*[:=\-]\s*|\s+|$")
#: Fields whose value has a shape that can be checked, so that no separator is needed before it.
_SHAPED = frozenset({"drawing_number", "scale", "revision", "date", "sheet_number"})
_PEOPLE = frozenset({"drawn_by", "checked_by", "approved_by", "designed_by"})
_MAY_WRAP = frozenset({"drawing_title", "project_name"})

_SCALE = re.compile(r"(?<![\d:])1\s*:\s*\d[\d,]*(?![\d:])|N\.?T\.?S\.?(?![A-Z])|NOT\s+TO\s+SCALE|AS\s+(?:SHOWN|NOTED|INDICATED)", re.IGNORECASE)
_DATE = re.compile(r"(?<!\d)(?:\d{1,2}[/.\-]\d{1,2}[/.\-](?:\d{4}|\d{2})|\d{4}[/.\-]\d{1,2}[/.\-]\d{1,2}|"
                   r"\d{1,2}[ \-](?:JAN|FEB|MAR|APR|MAY|JUN|JUL|AUG|SEP|OCT|NOV|DEC)[A-Z]*\.?[ \-]\d{2,4})(?!\d)", re.IGNORECASE)
_SHEET = re.compile(r"\d{1,4}(?:\s*(?:OF|/)\s*\d{1,4})?(?![A-Z0-9])", re.IGNORECASE)
_CODE = re.compile(r"(?<![A-Z0-9])[A-Z0-9]+(?:[-_./][A-Z0-9]+)+(?![A-Z0-9])")
_NAME = re.compile(r"[^\W\d_][\w.'\-]*\.?", re.UNICODE)

_TAG = re.compile(r"[A-Z0-9]{1,8}(?:-[A-Z0-9]{1,8}){1,4}")
_SIZE = re.compile(r"(?:[\u00d8\u2300\u03c6R]\s*)?\d[\d,.]*(?:\s*(?:MM|CM|M))?(?:\s*[X\u00d7]\s*\d[\d,.]*(?:\s*(?:MM|CM|M))?)*(?:\s*\(?TYP\.?\)?)?", re.IGNORECASE)
_POSITION = re.compile(r"\d+\+\d+(?:\.\d+)?|-?\d+\.\d+\s*,\s*-?\d+\.\d+")
_TARGET = r"(?P<target>(?=[A-Z0-9\-/.]*\d)[A-Z0-9]+(?:[-/.][A-Z0-9]+)*)"
_REFERENCES = tuple((kind, re.compile(pattern + _TARGET, re.IGNORECASE)) for kind, pattern in (
    ("match_line", r"MATCH\s*LINE\b[\s:.,\-]*(?:FOR\s+REFERENCE\s+)?(?:(?:REFER(?:ENCE)?|SEE)\s+(?:TO\s+)?)?(?:SHEET|DWG|DRAWING)\.?\s*(?:NO\.?)?\s*[:.\-]?\s*"),
    ("continuation", r"\bCONT(?:INUED|D|\.)?\.?\s*ON\s*(?:(?:SHEET|DWG|DRAWING)\.?\s*(?:NO\.?)?)?\s*[:.\-]?\s*"),
    ("reference", r"\bSEE\s+(?:SHEET|DWG|DRAWING)\.?\s*(?:NO\.?)?\s*[:.\-]?\s*"),
    ("reference", r"\bREF(?:ER)?\.?\s*(?:TO\s+)?(?:SHEET|DWG|DRAWING)\.?\s*(?:NO\.?)?\s*[:.\-]?\s*"),
))


# ---------- one label and its value ----------
def _valid(field: str, value: str) -> str | None:
    """The value cut to what its field can hold; None when it holds no such thing."""
    value = " ".join(value.split()).strip(" :=")
    if not value or not re.search(r"\w", value):
        return None
    if field == "drawing_number":
        fits = len(value) <= 40 and len(value.split()) <= 3 and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 \-_./]*", value)
        return value if fits and any(c.isdigit() for c in value) else None
    if field == "revision":
        return value.upper() if re.fullmatch(r"[A-Za-z0-9]{1,3}(?:\.\d)?", value) else None
    if field in ("scale", "date", "sheet_number"):
        m = {"scale": _SCALE, "date": _DATE, "sheet_number": _SHEET}[field].match(value)
        return m.group(0) if m else None
    if len(value) > 160 or _LABEL.fullmatch(value.upper()):
        return None
    return value


def _inline(text: str) -> tuple[dict[str, str], str | None]:
    """``(fields, the label that waits for its value)`` of one line that opens with a label."""
    upper = text.upper()
    if len(upper) != len(text) or not _LABEL.match(upper):
        return {}, None
    marks = []
    for m in _LABEL.finditer(upper):
        field, rest = m.lastgroup, text[m.end():]
        # a label word may stand inside a value ("PROJECT: ENGINEER HOUSE"): it opens a field only where a value follows it
        if not (m.start() == 0 or _FREE_SEPARATOR.match(rest) or (not rest.strip() and text[:m.start()].endswith("  "))
                or (field in _SHAPED and _valid(field, _first(field, rest)))):
            continue
        marks.append((field, m.start(), m.end(), m.group(0)))
    found: dict[str, str] = {}
    waiting = None
    for i, (field, _, end, label) in enumerate(marks):
        rest = text[end:marks[i + 1][1] if i + 1 < len(marks) else len(text)]
        free = _FREE_SEPARATOR.match(rest)
        if not rest.strip(" :=-"):
            waiting = field if i == len(marks) - 1 else None
            continue
        if free:
            value = _valid(field, rest[free.end():])
        elif field in _SHAPED:
            value = _valid(field, rest[_SEPARATOR.match(rest).end():])
        elif field in _PEOPLE and label.endswith("BY"):
            words = rest.split()
            value = _valid(field, rest) if len(words) <= 4 and all(_NAME.fullmatch(w) for w in words) else None
        else:
            value = None  # a label word that goes on without a separator is a sentence, not a field
        if value is not None:
            found.setdefault(field, value)
    return found, waiting


def _first(field: str, rest: str) -> str:
    """The start of what follows a label, as far as its field's own shape can reach."""
    rest = rest[_SEPARATOR.match(rest).end():]
    if field in ("scale", "date", "sheet_number"):
        return rest
    return rest.split(" ")[0] if rest else ""


def fields_from_text(text: str) -> dict[str, Any]:
    """The labelled fields of a sheet's plain text, where a value stands on its label's own line. An empty label stays
    None: the next line may be another label's. The last one wins, for a title block mostly stands at the end."""
    out: dict[str, Any] = dict.fromkeys(FIELDS)
    for text_line in (text or "").splitlines():
        out.update(_inline(text_line.strip())[0])
    out["fields_found"] = sum(1 for f in FIELDS if out[f] is not None)
    return out


# ---------- cells of a page ----------
def cells_of(runs: Iterable[dict[str, Any]], level: float, gap: float) -> list[dict[str, Any]]:
    """Runs of text joined where they stand on one line no further apart than ``gap``; top to bottom."""
    rows: list[list[dict[str, Any]]] = []
    for run in sorted(runs, key=lambda r: r["y0"]):
        if rows and abs(rows[-1][0]["y0"] - run["y0"]) <= level:
            rows[-1].append(run)
        else:
            rows.append([run])
    out = []
    for row in rows:
        row.sort(key=lambda r: r["x0"])
        parts = [row[0]]
        for run in [*row[1:], None]:
            if run is not None and run["x0"] - parts[-1]["x1"] <= gap:
                parts.append(run)
                continue
            text = parts[0]["text"]
            for a, b in itertools.pairwise(parts):
                apart = b["x0"] - a["x1"] >= 0.5 and not text[-1:].isspace() and not b["text"][:1].isspace()
                text += (" " if apart else "") + b["text"]
            out.append({"text": text.strip(), "x0": parts[0]["x0"], "x1": max(p["x1"] for p in parts), "y0": parts[0]["y0"],
                        "y1": max(p["y1"] for p in parts), "size": sum(p["size"] for p in parts) / len(parts)})
            parts = [run]
    return [c for c in out if c["text"]]


def _labelled(cells: list[dict[str, Any]]) -> tuple[dict[str, str], set[int], list[int]]:
    """``(fields, cells that are a label or its value, the label cells that gave a field)``."""
    read = [_inline(c["text"]) for c in cells]
    is_label = [bool(_LABEL.match(c["text"].upper())) and (bool(r[0]) or r[1] is not None) for c, r in zip(cells, read)]
    fields: dict[str, str] = {}
    used: set[int] = set()
    gave: list[int] = []

    def nearest(i: int, distance: Any) -> int | None:
        near = [(d, j) for j in range(len(cells)) if j != i and (d := distance(cells[j])) is not None]
        j = min(near)[1] if near else None
        # when the next cell is a label or another's value, this label's own cell is empty
        return None if j is None or is_label[j] or j in used else j

    for i, cell in enumerate(cells):
        if not is_label[i]:
            continue
        used.add(i)
        inline, waiting = read[i]
        for field, value in inline.items():
            fields.setdefault(field, value)
            gave.append(i)
        if waiting is None or waiting in fields:
            continue

        def right(d: dict[str, Any], cell: dict[str, Any] = cell) -> float | None:
            gap = d["x0"] - cell["x1"]
            return gap if 0 <= gap <= max(60.0, 6 * cell["size"]) and abs(d["y1"] - cell["y1"]) <= 0.6 * max(d["size"], cell["size"]) else None

        def below(d: dict[str, Any], cell: dict[str, Any] = cell) -> float | None:
            drop = d["y0"] - cell["y0"]
            size = max(d["size"], cell["size"])
            return drop if 0.5 < drop <= 2.5 * size + 4 and d["x0"] <= cell["x1"] + 10 and d["x1"] >= cell["x0"] - 10 else None

        for look in (right, below):
            j = nearest(i, look)
            value = _valid(waiting, cells[j]["text"]) if j is not None else None
            if value is None:
                continue
            used.add(j)
            while waiting in _MAY_WRAP:

                def goes_on(d: dict[str, Any], last: dict[str, Any] = cells[j]) -> float | None:
                    drop = d["y0"] - last["y0"]
                    alike = abs(d["x0"] - last["x0"]) <= 10 and 0.75 <= (d["size"] or 1) / (last["size"] or 1) <= 1.33
                    return drop if alike and 0.5 < drop <= 2 * max(d["size"], last["size"]) + 4 else None

                following = nearest(j, goes_on)
                if following is None:
                    break
                j = following
                used.add(j)
                value += " " + cells[j]["text"]
            fields[waiting] = value
            gave.append(i)
            break
    return fields, used, gave


# ---------- one page ----------
def _page(runs: list[dict[str, Any]], width: float, height: float, number_pattern: re.Pattern | None,
          codes: dict[str, str]) -> dict[str, Any]:
    """The title block of a page and what else it says."""
    cells = cells_of(runs, 2.0, 8.0)
    at_foot = [c["y0"] > 0.85 * height for c in cells]
    at_side = [c["x0"] >= 0.80 * width for c in cells]
    block = [i for i in range(len(cells)) if at_foot[i] or at_side[i]]
    fields, used, gave = _labelled([cells[i] for i in block])
    used, gave = {block[i] for i in used}, [block[i] for i in gave]
    sources = dict.fromkeys(fields, "label")
    # where a title block stands is told by its labels: along the foot of the sheet, down its right side, or both
    foot, side = sum(at_foot[i] for i in gave) >= 2, sum(at_side[i] and not at_foot[i] for i in gave) >= 2
    if not foot and not side:
        more, more_used, _ = _labelled(cells)
        for field, value in more.items():
            if field not in fields:
                fields[field], sources[field] = value, "label, outside the title block's usual places"
        used |= more_used
        foot = side = not fields
    zone = [i for i in block if (foot and at_foot[i]) or (side and at_side[i])] or block
    words = [cells[i]["text"] for i in zone]

    # every code along the foot and down the side: a sheet that names another sheet there has two, and which is its own is
    # for whoever reads the answer
    candidates = list(dict.fromkeys(m.group(0) for i in block if i not in used for m in _CODE.finditer(cells[i]["text"].upper())
                                    if len(m.group(0)) >= 5 and re.search("[A-Z]", m.group(0)) and re.search(r"\d", m.group(0))
                                    and not _DATE.search(m.group(0))))
    if number_pattern is not None:
        hits = [m.group(0) for text in (*words, *(c["text"] for c in cells)) for m in number_pattern.finditer(text) if m.group(0)]
        if hits:
            fields["drawing_number"], sources["drawing_number"] = hits[0], "number_pattern"
    if "drawing_number" not in fields and len(candidates) == 1:
        fields["drawing_number"], sources["drawing_number"] = candidates[0], "the only code in the title block"
    for field, shape in (("scale", _SCALE), ("date", _DATE)):
        printed = {" ".join(m.group(0).split()) for text in words for m in shape.finditer(text)}
        if field not in fields and len(printed) == 1:
            fields[field], sources[field] = printed.pop(), f"the only {field} in the title block"

    values = {v.upper() for v in fields.values() if len(v) >= 4}
    titles = [cells[i]["text"] for i in sorted((i for i in zone if i not in used), key=lambda i: -cells[i]["size"])]
    titles = [t for t in titles if len(re.findall(r"[^\W\d_]", t)) >= 4 and not _CODE.fullmatch(t.upper())
              and not any(v in t.upper() for v in values) and not _DATE.search(t) and not _SCALE.fullmatch(t) and "\\" not in t
              and not any(r.search(t) for _, r in _REFERENCES) and not re.search(r"WWW\.|@|\bNOTES?\b", t.upper())]
    if "discipline" not in fields and codes and "drawing_number" in fields:
        named = [codes[s] for s in re.split(r"[-_./\s]+", fields["drawing_number"].upper()) if s in codes]
        if named:
            fields["discipline"], sources["discipline"] = named[0], "discipline_codes"
    out: dict[str, Any] = {**dict.fromkeys(FIELDS), **fields}
    out["sources"] = sources
    out["drawing_number_candidates"], out["title_candidates"] = candidates[:20], titles[:10]
    out["_words"] = {t.upper() for t in words}
    in_block = {id(cells[i]) for i in used} | ({id(cells[i]) for i in zone} if gave else set())
    out["_said"] = _said(runs, [c for c in cells if id(c) in in_block])
    out["_references"] = _references(" ".join(r["text"] for r in runs))
    return out


def _references(text: str) -> dict[tuple[str, str], str]:
    """``{(kind, sheet pointed to): the words}``. A match line's own "refer to sheet" is not a second reference."""
    out: dict[tuple[str, str], str] = {}
    taken: list[tuple[int, int]] = []
    for kind, shape in _REFERENCES:
        for m in shape.finditer(text):
            if not any(m.start() < end and start < m.end() for start, end in taken):
                taken.append(m.span())
                out.setdefault((kind, m.group("target").upper()), " ".join(m.group(0).split()))
    return out


def _said(runs: list[dict[str, Any]], block: list[dict[str, Any]]) -> dict[str, Any]:
    """The texts outside the title block, sorted by their form alone: a size, a tag, a position, a sentence."""
    def held(run: dict[str, Any]) -> bool:
        x, y = (run["x0"] + run["x1"]) / 2, (run["y0"] + run["y1"]) / 2
        return any(c["x0"] - 0.5 <= x <= c["x1"] + 0.5 and c["y0"] - 0.5 <= y <= c["y1"] + 0.5 for c in block)

    out: dict[str, Any] = {"notes": [], "dimensions": [], "tags": {}, "positions": [], "repeated": 0, "short": 0}
    for cell in cells_of((r for r in runs if not held(r)), 1.5, 30.0):
        text = " ".join(cell["text"].split())
        if _POSITION.fullmatch(text):
            out["positions"].append(text)
        elif _SIZE.fullmatch(text):
            out["dimensions"].append(text)
        elif all(_TAG.fullmatch(t) and any(c.isdigit() for c in t) for t in text.split()):
            for tag in text.split():
                out["tags"][tag] = out["tags"].get(tag, 0) + 1
        elif len(text) <= 2:
            out["short"] += 1
        elif text in out["notes"]:
            out["repeated"] += 1  # the very same words: a note that differs by one figure is another note
        else:
            out["notes"].append(text)
    return out


def _settle_titles(pages: list[dict[str, Any]]) -> None:
    """A title no label names is the largest text of the title block that is not on every sheet of the set."""
    everywhere = set.intersection(*(p["_words"] for p in pages)) if len(pages) > 1 else set()
    for page in pages:
        if page["drawing_title"] is None and page["title_candidates"]:
            own = [t for t in page["title_candidates"] if t.upper() not in everywhere]
            page["drawing_title"] = (own or page["title_candidates"])[0]
            page["sources"]["drawing_title"] = "the largest text of the title block, not a label"


def _read_pages(path: str, page: int | None, number_pattern: re.Pattern | None, codes: dict[str, str], ocr: bool,
                language: str) -> tuple[list[dict[str, Any]], dict[int, str], int]:
    out, unread = [], {}
    codes = {k.strip().upper(): v.strip() for k, v in codes.items()}
    with opened(path) as doc:
        numbers = [page] if page is not None else range(1, doc.page_count + 1)
        for number in numbers:
            sheet = page_of(doc, number)
            runs, width, height = upright_spans(sheet)
            text = " ".join(r["text"] for r in runs)
            if len(text) < LITTLE_TEXT and (is_picture(sheet) or not runs):
                blank = not is_picture(sheet) and not sheet.get_contents()
                try:
                    if not ocr or blank:
                        raise Refused("This page is empty." if blank else "This page is a scan and was not read (ocr is off).")
                    read = scan.text_of(sheet, language)
                    if not read.strip():
                        raise Refused("This page is a scan and no text could be read on it.")
                except Refused as exc:
                    if not runs:
                        unread[number] = str(exc) if is_picture(sheet) or blank else (
                            "This page has no text: its letters are drawn as lines. Reading them needs the tesseract program."
                            if str(exc) == scan.NO_TESSERACT else str(exc))
                        continue
                else:
                    fields = fields_from_text(read)
                    fields.pop("fields_found")
                    notes = [n for t in read.splitlines() if (n := " ".join(t.split()))]
                    out.append({**fields, "sources": {f: "ocr" for f in FIELDS if fields[f] is not None}, "page": number,
                                "drawing_number_candidates": [], "title_candidates": [], "_words": set(), "_references": {},
                                "_said": {"notes": notes, "dimensions": [], "tags": {}, "positions": [], "repeated": 0, "short": 0}})
                    continue
            out.append({**_page(runs, width, height, number_pattern, codes), "page": number})
        count = doc.page_count
    if not out:
        raise Refused(next(iter(unread.values())))
    _settle_titles(out)
    return out, unread, count


def _shown(page: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in page.items() if not k.startswith("_")}


def title_block(path: str, *, page: int = 1, number_pattern: re.Pattern | None = None, discipline_codes: dict[str, str] | None = None,
                ocr: bool = True, ocr_language: str = "eng") -> dict[str, Any]:
    """The title block of one sheet."""
    pages, _, _ = _read_pages(path, page, number_pattern, discipline_codes or {}, ocr, ocr_language)
    sheet = _shown(pages[0])
    found = sum(1 for f in FIELDS if sheet[f] is not None)
    if not found and not sheet["drawing_number_candidates"]:
        raise Refused("No title block was found on the page: no label such as DRAWING NO, TITLE, SCALE or REV has a value there.")
    return {"status": "success", "fields_found": found, **sheet}


def read(path: str, *, page: int | None = None, number_pattern: re.Pattern | None = None,
         discipline_codes: dict[str, str] | None = None, ocr: bool = True, ocr_language: str = "eng") -> dict[str, Any]:
    """Every sheet's title block, and the notes, dimensions, tags and references of the drawing."""
    pages, unread, count = _read_pages(path, page, number_pattern, discipline_codes or {}, ocr, ocr_language)
    many = len(pages) > 1
    drawing: dict[str, Any] = {k: v for k, v in _shown(pages[0]).items() if k != "page"}
    drawing["drafter"] = drawing["drawn_by"]
    drawing.update(notes=[], dimensions=[], positions=[], tags={}, cross_refs=[], n_pages=count)
    seen = set()
    for p in pages:
        said, before = p["_said"], f"[Sheet {p['page']}] " if many else ""
        for key in ("notes", "dimensions", "positions"):
            drawing[key] += [before + t for t in said[key]]
        for tag, n in said["tags"].items():
            drawing["tags"][tag] = drawing["tags"].get(tag, 0) + n
        for (kind, target), raw in p["_references"].items():
            if (kind, target) not in seen:
                seen.add((kind, target))
                drawing["cross_refs"].append({"ref_type": kind, "target_drawing": target, "raw": raw, "page": p["page"]})
    drawing["cad_tags_filtered_count"] = sum(drawing["tags"].values())
    drawing["notes_repeated_count"] = sum(p["_said"]["repeated"] for p in pages)
    drawing["short_texts_count"] = sum(p["_said"]["short"] for p in pages)
    return {"drawing": drawing, "sheets": [_shown(p) for p in pages], "text": _as_text(drawing),
            "errors": [f"page {n}: {why}" for n, why in unread.items()]}


def _as_text(drawing: dict[str, Any]) -> str:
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
    if drawing["notes"]:
        lines += ["", "Notes:", *(f"- {n}" for n in drawing["notes"])]
    if drawing["cross_refs"]:
        lines += ["", "References:", *(f"- {r['ref_type']}: {r['target_drawing']} ({r['raw']})" for r in drawing["cross_refs"])]
    return "\n".join(lines)
