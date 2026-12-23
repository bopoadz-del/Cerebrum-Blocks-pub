"""What a specification asks for: strengths, grades, standards, materials and duties, and what it rules out.

A strength keeps its unit and its direction (at least, at most). What a sentence says shall not be ("shall not be Grade
40") is under ``excluded`` and never among what is asked for. Where the words leave open what a "not" is about, or a code
has two readings ("M20" is a grade of concrete and the size of a bolt), it is under ``not_read`` with the reason.
Standard library only; ``read_pdf`` needs pymupdf.
"""

from __future__ import annotations

import os
import re
from bisect import bisect_right
from typing import Any

from .grades import lookup_grade, lookup_standard
from .onecall import NotOneCall, one_call
from .quantities import read_quantities, sentences, unit_of
from .wording import direction, stated

_FLAGS = re.IGNORECASE

# ── Standards ────────────────────────────────────────────────────────────────
#: The bodies whose names are words or short: read in capitals only.
_CAPITALS = ("BS EN ISO", "DIN EN ISO", "NF EN ISO", "BS EN", "DIN EN", "NF EN", "EN ISO", "BS ISO", "ISO/IEC", "BS", "EN", "DIN", "IEC", "IEEE",
             "AS/NZS", "AS", "IS", "CSA", "JIS", "GB", "UL", "API", "SBC", "GSO", "ASME", "ANSI", "AWS", "ASCE")
_ANY_CASE = ("ISO", "ACI", "AISC", "SASO", "NFPA", "AASHTO", "NEMA", "ASHRAE")
_PARTS = r"(?:(?:[-\u2013/]\d+[A-Z]?)|(?:\.\d+)|(?:/[A-Z]\d+(?:\.\d+)*[A-Z]?))*(?::\d{4})?(?:\s?\+\s?A\d+(?::\d{4})?)*(?:\(\d{4}\))?"
_BODIES = "|".join(re.escape(b).replace(r"\ ", r"\s+") for b in _CAPITALS)
_OTHERS = "|".join(_ANY_CASE)
_STANDARD = re.compile(rf"\b(?P<body>{_BODIES}|(?i:{_OTHERS}))\s+(?P<number>(?:[A-Z]{{1,2}}\s?)?\d+[A-Z]?{_PARTS})(?![A-Za-z0-9])")
_ASTM_NUMBER = r"[A-Z]\d+[A-Z]?(?:/[A-Z]?\d+[A-Z]?)?(?:-\d{2,4}[a-z]?)?(?:\(\d{4}\))?(?![A-Za-z0-9])"
_ASTM = re.compile(rf"\bASTM\s+(?P<number>{_ASTM_NUMBER})", _FLAGS)
_ASTM_NEXT = re.compile(rf"\s*(?:,\s*(?:and\s+|or\s+)?|&\s*|and\s+|or\s+)(?P<number>(?-i:{_ASTM_NUMBER}))", _FLAGS)
_IBC = re.compile(r"\bIBC\s+(?P<number>\d{4})(?!\d|\.\d)", _FLAGS)
#: "THE COVER IS 40 MM": what stands behind the number is a unit, so it is no standard.
_UNIT_BEHIND = re.compile(r"\s*(?P<unit>[A-Za-z%°²³/\d]{1,12})")

# ── Grades ───────────────────────────────────────────────────────────────────
_CODE = r"(?-i:[A-Z]{0,3}\d+[A-Za-z]{0,3}(?:[./\-][A-Z]?\d+[A-Z]?)*(?:\+[A-Z]+)?|(?:IX|IV|V?I{1,3}|V|X)[AB]?|[A-Z])(?![A-Za-z0-9])"
_GRADE = re.compile(rf"\b(?P<word>grade|class|type)s?\s*[:\-]?\s*(?P<code>{_CODE})", _FLAGS)
_GRADE_NEXT = re.compile(rf"\s*(?:,\s*(?:and\s+|or\s+)?|and\s+|or\s+)(?P<code>{_CODE})", _FLAGS)
#: Codes that say what they are without the word "grade".
_BARE = re.compile(r"\b(?:C\d{2,3}/\d{2,3}|B\d{3}[ABC]|S\d{3}(?:JR|J0|J2|K2|NL|N|ML|M|W)?|Fe\s?\d{3}[A-Z]?|C\d{2,3}|M\d{2,3}|A\d{2,3}(?=\s+steel))(?![\w/])")
_CONCRETE = re.compile(r"\b(?:concrete|cement|mix(?:es)?|grout|screed|blinding|mortar|slabs?|footings?|foundations?|rafts?|precast|compressive)\b", _FLAGS)
_FASTENER = re.compile(r"\b(?:bolts?|anchors?|threads?|threaded|studs?|screws?|nuts?|rods?|dowels?|washers?|holes?)\b", _FLAGS)
_REBAR = re.compile(r"\b(?:rebars?|reinforc\w+|bars?|A615|A706|A996)\b", _FLAGS)

# ── Strengths ────────────────────────────────────────────────────────────────
_PRIME = r"['\u2018\u2019\u2032`]"
_SYMBOL = re.compile(rf"\b(?:(?P<concrete>f\s?{_PRIME}?\s?c{_PRIME}?[kum]?)|(?P<steel>f{_PRIME}?y[kd]?))"
                     r"(?:\s*(?:[=:≥≤<>]|\b(?:is|of|shall|must|be|to|not|no|less|more|than|at|least|most|minimum|maximum|min|max)\b\.?))*\s*$", _FLAGS)
_STRENGTH_WORDS = re.compile(r"\b(?:compressive|concrete|grout|mortar)\b", _FLAGS)
_OTHER_STRENGTH = re.compile(r"\b(?:strength|yield|tensile|flexural|bond|shear)\b", _FLAGS)

# ── Materials, duties, sections ──────────────────────────────────────────────
_SHALL = r"\s+(?:shall\s+be\s+)?"
_MATERIALS = [(re.compile(p, _FLAGS), name) for p, name in (
    (r"\b(?:reinforcing|reinforcement)\s+(?:steel|bars?)\b", "rebar"), (r"\bconcrete\b", "concrete"), (r"\bstructural\s+steel\b", "structural_steel"),
    (r"\b(?:portland\s+)?cement\b", "cement"), (r"\baggregates?\b", "aggregate"), (r"\bwaterproof(?:ing)?\b(?:\s+(?:membrane|material|system)s?\b)?", "waterproofing"),
    (r"\binsulation\b", "insulation"), (r"\bpaint(?:ing)?\b(?:\s+(?:system|coat|finish)(?:s|es)?\b)?", "paint"),
)]
_FORBIDS = re.compile(r"\b(?:(?:shall|must|should|may|will|can|is|are|do|does)\s+(?:not|never)|cannot)\b(?!\s+(?:be\s+)?(?:less|more|exceed|over|under|below|above|"
                      r"\w+er\s+than)\b)", _FLAGS)
_DUTIES = [(re.compile(p.replace(" ", r"\s+"), _FLAGS), p.replace(r"s?", ""), name) for p, name in (
    ("shall conform to", "conformance"), ("shall comply with", "compliance"), ("shall be in accordance with", "accordance"),
    ("minimum requirement", "minimum_requirement"), ("not less than", "minimum_value"), ("not exceed", "maximum_value"),
    ("must be approved", "approval_required"), ("submittals? required", "submittal"), ("shop drawing", "shop_drawing"),
    ("test certificate", "test_certificate"), ("material approval", "material_approval"), ("mock-up", "mockup_required"),
)]
_TITLE = r"[A-Z][A-Z \t,/&\-]{3,60}"
_SECTIONS = [re.compile(p, re.MULTILINE) for p in (
    rf"\bSECTION[ \t]+\d[\d \t.]{{0,14}}[-\u2013\u2014:][ \t]*({_TITLE})", rf"^[ \t]*(\d{{2}}[ \t]+\d{{2}}[ \t]+\d{{2}})[ \t]+({_TITLE})",
    rf"\b(?:PART|ARTICLE)[ \t]+\d+[:\s]+({_TITLE})",
)]


def _line(text: str, most: int = 400) -> str:
    whole = re.sub(r"\s+", " ", text).strip()
    return whole if len(whole) <= most else whole[:most].rstrip() + " ..."


def _around(sentence: str, start: int, end: int) -> str:
    """The sentence; of a very long one the part around the find."""
    return _line(sentence) if len(sentence) <= 400 else _line(sentence[max(0, start - 160):end + 160])


class _Places:
    """The places of a sentence that are taken; asked in the time of the place, however many there are."""

    def __init__(self, length: int, places: list[tuple[int, int]] = ()) -> None:
        self.taken = bytearray(length)
        for start, end in places:
            self.take(start, end)

    def take(self, start: int, end: int) -> None:
        self.taken[start:end] = b"\x01" * (min(end, len(self.taken)) - start)

    def free(self, start: int, end: int) -> bool:
        return self.taken.find(1, start, end) < 0


def _standards_in(line: str) -> list[tuple[int, int, str, str, str, str]]:
    """(start, end, type, number, the standard's whole name, "" or why it is not certain) of each standard a sentence names."""
    found: list[tuple[int, int, str, str, str, str]] = []
    for m in _ASTM.finditer(line):
        at: re.Match[str] | None = m
        while at:
            number = at.group("number").upper() if at is m else at.group("number")
            found.append((at.start("number") if at is not m else at.start(), at.end(), "astm_standard", number, f"ASTM {number}", ""))
            at = _ASTM_NEXT.match(line, at.end())
    for m in _IBC.finditer(line):
        found.append((m.start(), m.end(), "ibc_standard", m.group("number"), f"IBC {m.group('number')}", ""))
    places = _Places(len(line), [(s, e) for s, e, *_rest in found])
    shouted = line.isupper()
    for m in _STANDARD.finditer(line):
        body, number = re.sub(r"\s+", " ", m.group("body")).upper(), m.group("number")
        behind = _UNIT_BEHIND.match(line, m.end())
        why = ""
        if body in ("IS", "AS", "EN", "GB"):
            if (behind and unit_of(behind.group("unit"))) or not re.search(r"\d{2}", number):
                continue
            if shouted and body in ("IS", "AS"):
                why = f"in a sentence of capitals {body} can be the word or the name of a standard"
        if places.free(m.start(), m.end()):
            places.take(m.start(), m.end())
            found.append((m.start(), m.end(), f"{re.sub(r'[ /]', '_', body.lower())}_standard", number, f"{body} {number}", why))
    return sorted(found)


def _grades_in(line: str, held: _Places) -> list[tuple[int, int, str, str]]:
    """(start, end, code, "" or why the code is not certain) of each grade a sentence names. ``held`` are places that are
    something else: a standard's number, a length."""
    found: list[tuple[int, int, str, str]] = []
    for m in _GRADE.finditer(line):
        at: re.Match[str] | None = m
        first = m.group("code")
        while at and held.free(at.start("code"), at.end("code")):
            code = at.group("code")
            if at is not m and (not any(c.isdigit() for c in first) or re.sub(r"\d.*", "", code) != re.sub(r"\d.*", "", first)):
                break  # "Grade 40 and A615"
            found.append((at.start() if at is m else at.start("code"), at.end(), code, ""))
            held.take(at.start("code"), at.end())
            at = _GRADE_NEXT.match(line, at.end())
    for m in _BARE.finditer(line):
        code = m.group(0)
        if not held.free(m.start(), m.end()):
            continue
        why = ""
        if re.fullmatch(r"[CM]\d{2,3}", code):
            near = line[max(0, m.start() - 200):m.end() + 200]
            if code[0] == "M" and _FASTENER.search(near):
                continue  # the size of a bolt
            if not _CONCRETE.search(near):
                why = f"{code} can be a grade of concrete or {'the size of a bolt' if code[0] == 'M' else 'the size of a section'}: nothing beside it says which"
        found.append((m.start(), m.end(), code, why))
    return sorted(found)


def _limits(before: str, after: str) -> dict[str, Any]:
    """The direction of a grade ("not lower than C30", "Grade 60 or higher")."""
    said, _rest, _read = direction(re.sub(r"\b(?:grade|class|type)s?\s*[:\-]?\s*$", "", before, flags=_FLAGS), after)
    return {k: v for k, v in said.items() if k.startswith("bound")}


def _strength(row: dict[str, Any], text: str) -> dict[str, Any] | None:
    """The entry of a figure in a unit of strength; None for another figure."""
    if row["kind"] != "pressure":
        return None
    symbol = _SYMBOL.search(text[max(0, row["start"] - 60):row["start"]])
    around = " ".join(str(row.get(k) or "") for k in ("item", "before", "after"))
    if symbol:
        kind = "concrete_strength" if symbol.group("concrete") else "rebar_yield"
    else:
        kind = "concrete_strength" if _STRENGTH_WORDS.search(around) else "strength" if _OTHER_STRENGTH.search(around) else ""
    if not kind:
        return None  # a pressure of water or wind; it is among the quantities
    # As it is written, without the unit: "4,000", "25 to 30".
    written = re.sub(r"\s*[A-Za-z][A-Za-z0-9/^²]*\s*$", "", row["raw"]).strip() or row["raw"]
    entry = {"type": kind, "value": written, "amount": row["value"], "unit": row["unit"]}
    if symbol:
        entry["symbol"] = symbol.group("concrete") or symbol.group("steel")
    if row["value"] is None:
        entry.update(low=row["low"], high=row["high"])
    for name in ("base_value", "base_low", "base_high"):
        if row.get(name) is not None:
            entry[{"base_value": "mpa", "base_low": "mpa_low", "base_high": "mpa_high"}[name]] = round(row[name] / 1000, 4)
    entry.update({k: row[k] for k in ("bound", "bound_unsure", "bound_words", "negated_unsure") if k in row})
    return entry


def read_spec(text: str) -> dict[str, Any]:
    """Everything the text of a specification asks for, rules out or leaves open. ValueError for a text that holds nothing."""
    read = read_quantities(text)
    parts = sentences(text)
    starts = [start for start, _line_ in parts]
    rows: dict[int, list[dict[str, Any]]] = {}
    for row in read["quantities"]:
        rows.setdefault(bisect_right(starts, row["start"]) - 1, []).append(row)
    asked: dict[tuple[Any, ...], dict[str, Any]] = {}
    ruled_out: dict[tuple[Any, ...], dict[str, Any]] = {}
    not_read: list[dict[str, Any]] = [*read["not_read"]]
    materials: dict[tuple[str, str], dict[str, Any]] = {}
    forbidden: dict[tuple[str, str], dict[str, Any]] = {}
    duties: list[dict[str, Any]] = []
    waived: list[dict[str, Any]] = []

    def put(entry: dict[str, Any], said: str) -> None:
        key = tuple(str(entry.get(k)) for k in ("type", "value", "unit", "bound"))
        if said == "unsure":
            not_read.append({"raw": entry.get("reference") or entry["value"], "context": entry["context"],
                             "reason": 'the sentence holds a "not", and the words leave open whether this is asked for'})
        else:
            (ruled_out if said == "excluded" else asked).setdefault(key, entry)

    for at, (start, sentence) in enumerate(parts):
        flat = re.sub(r"\s", " ", sentence)
        here = rows.get(at, [])
        held = _Places(len(flat), [(r["start"] - start, r["end"] - start) for r in here])

        def said_of(begin: int, end: int, line: str = flat) -> str:
            return stated(line[max(0, begin - 400):begin], line[end:end + 400])

        for row in here:
            entry = _strength(row, text)
            if entry:
                entry["context"] = _around(sentence, row["start"] - start, row["end"] - start)
                put(entry, "excluded" if row.get("negated") else "named")
        for m in re.finditer(rf"\bf\s?{_PRIME}?\s?(?:c{_PRIME}?[kum]?|y[kd]?)\s*=\s*(?P<n>\d[\d.,]*)", flat, _FLAGS):
            if held.free(m.start("n"), m.start("n") + 1):
                not_read.append({"raw": m.group(0), "reason": "no unit that is known here stands behind it: MPa, N/mm2, psi, ksi, kg/cm2", "context": _around(sentence, m.start(), m.end())})
        for begin, end, kind, number, name, why in _standards_in(flat):
            held.take(begin, end)
            entry = {"type": kind, "value": number, "reference": name, "context": _around(sentence, begin, end)}
            if why:
                not_read.append({"raw": name, "reason": why, "context": entry["context"]})
            else:
                put(entry, said_of(begin, end))
        for begin, end, code, why in _grades_in(flat, held):
            entry = {"type": "grade", "value": code, "context": _around(sentence, begin, end)}
            if why:
                not_read.append({"raw": code, "reason": why, "context": entry["context"]})
                continue
            entry.update(_limits(flat[max(0, begin - 400):begin], flat[end:end + 80]))
            known = lookup_grade(code) or (lookup_grade(f"Grade {code}") if re.fullmatch(r"\d{2,3}", code) and _REBAR.search(flat[max(0, begin - 200):end + 200]) else None)
            if known:
                entry["resolved"] = known
            put(entry, "named" if "bound" in entry else said_of(begin, end))
        for pattern, name in _MATERIALS:
            m = pattern.search(flat)
            if m is None:
                continue
            rest = flat[m.end():].strip(" :,;-.")
            if len(rest) < 5:
                continue
            row = {"material_type": name, "specification": _line(re.sub(r"^shall\s+be\s+(?:of\s+)?", "", rest, flags=_FLAGS), 500), "full_match": _line(flat[m.start():], 600)}
            barred = _FORBIDS.search(rest) or stated(flat[:m.start()], "") == "excluded"
            (forbidden if barred else materials).setdefault((name, row["specification"]), row)
        for pattern, words, name in _DUTIES:
            for m in pattern.finditer(flat):
                flag = {"flag_type": name, "keyword": words, "context": _around(sentence, m.start(), m.end())}
                limit = name in ("minimum_value", "maximum_value")
                said = "named" if limit else stated(flat[max(0, m.start() - 400):m.start()], re.sub(r"^s\b", "", flat[m.end():m.end() + 400]))
                if said == "named":
                    duties.append(flag)
                else:
                    waived.append({**flag, "said": "not asked for" if said == "excluded" else "unsure"})
    sections: list[str] = []
    for pattern in _SECTIONS:
        for m in pattern.finditer(text):
            title = " ".join(g.strip(" -\t") for g in m.groups() if g).strip()
            if len(title) > 3 and title not in sections:
                sections.append(title)
    norms_named: dict[str, dict[str, Any]] = {}
    for entry in asked.values():
        if "reference" in entry and entry["reference"] not in norms_named:
            known = lookup_standard(entry["reference"])
            norms_named[entry["reference"]] = {"type": entry["type"], "value": entry["value"], "reference": entry["reference"], **({"resolved": known} if known else {})}
    return {
        "grade_requirements": list(asked.values()), "standards_referenced": list(norms_named.values()), "material_specs": list(materials.values()),
        "compliance_flags": duties, "excluded": list(ruled_out.values()), "material_prohibitions": list(forbidden.values()),
        "compliance_not_asked_for": waived, "not_read": not_read,
        "quantities": [{k: q[k] for k in ("kind", "value", "low", "high", "unit", "per", "bound", "bound_unsure", "bound_words", "negated", "item", "raw") if q.get(k) is not None}
                       for q in read["quantities"]],
        "sections_found": len(sections), "sections": sections,
    }


def read_pdf(path: str, most: int = 100) -> dict[str, Any]:
    """``text``, how many pages were read and are in the file, and the pages without text (a scan). ValueError for a file
    that is cut short; ImportError without pymupdf."""
    import pymupdf as fitz  # its old name prints a warning on standard output from 1.28.2 on

    with fitz.open(path) as doc:
        in_file = len(doc)
        if doc.is_pdf and doc.is_repaired and not _has_its_end(path):
            raise ValueError("the file is cut short, its end is missing, so requirements in it can be missing too; export or copy it again")
        texts = [doc[i].get_text() for i in range(min(in_file, most))]
    return {"text": "\n".join(texts), "page_count": len(texts), "pages_in_file": in_file,
            "pages_without_text": [n for n, t in enumerate(texts, start=1) if not t.strip()]}


def _has_its_end(path: str) -> bool:
    """A PDF ends with %%EOF; one that was cut short has lost it, and pages or their text with it."""
    with open(path, "rb") as file:
        file.seek(max(0, os.path.getsize(path) - 4096))
        return b"%%EOF" in file.read()


def refused(message: str, **more: Any) -> dict[str, Any]:
    return {"status": "error", "error": message, **more}


TAKES = ("file_path", "text", "max_pages")
#: Names of one field: a Store that is handed a bare text or an address puts it under ``text``.
SAME = (("text", "input", "url"),)


def gather(inside: Any, beside: Any) -> tuple[dict[str, Any], dict[str, Any] | None]:
    """``(fields, the refusal or None)`` of a call. ``inside`` is the input, the text or a record, and may be what a request sent;
    ``beside`` is what the product says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, dict):
        inside = {"text": inside}
    try:
        given = one_call(inside, beside, TAKES, SAME)
    except NotOneCall as exc:
        return {}, refused(str(exc))
    whole = [place for place in (inside, beside) if place and place.get("file_path") is not None and any(place.get(n) is not None for n in SAME[0])]
    if "file_path" in given and "text" in given and not whole:
        return {}, refused("file_path is said in the input and the text beside it, or the other way round, and which of the two is the "
                           "specification is not told. Give one")
    return given, None


def wrong_input(file_path: Any, text: Any, most: Any) -> dict[str, Any] | None:
    """The refusal of input that cannot be read; None when it can."""
    if file_path is not None and (not isinstance(file_path, str) or not file_path.strip()):
        return refused("file_path must be the path of a PDF file")
    if file_path:
        if not os.path.exists(file_path):
            return refused(f"File not found: {file_path}")
        if isinstance(most, bool) or not str(most).isdecimal() or int(most) < 1:
            return refused("max_pages must be a whole number of 1 or more")
        return None
    if text and not isinstance(text, str):
        return refused(f"The spec text must be text, not {type(text).__name__}")
    if not text or not text.strip():
        return refused("Provide file_path (PDF) or raw spec text as input")
    return None


def no_text(pages: int, why: str) -> dict[str, Any]:
    """A scan nobody could read is not a specification without requirements."""
    return refused(f"The PDF gives no text: its {pages} page(s) hold no text layer and {why}. Nothing was analysed.", page_count=pages)


def answer(text: str, pages: dict[str, Any] | None = None) -> dict[str, Any]:
    """``read_spec`` with what was not read of the file: a part of a specification must not pass for the whole of it."""
    out = {"status": "success", **read_spec(text), "page_count": pages["page_count"] if pages else 0}
    notes = []
    if pages and pages["pages_in_file"] > pages["page_count"]:
        out["pages_in_file"] = pages["pages_in_file"]
        notes.append(f"Only the first {pages['page_count']} of {pages['pages_in_file']} pages were read: give a higher max_pages.")
    if pages and pages.get("pages_without_text"):
        out["pages_without_text"] = pages["pages_without_text"]
        notes.append(f"{len(pages['pages_without_text'])} page(s) hold no text layer and were not read; they can be scans, drawings or empty.")
    if notes:
        out["note"] = " ".join(notes)
    return out


def analyse(file_path: Any = None, text: Any = None, most: Any = 100) -> dict[str, Any]:
    """A specification from a PDF or a text, as one record with ``status``."""
    wrong = wrong_input(file_path, text, most)
    if wrong:
        return wrong
    if not file_path:
        return answer(text)
    try:
        pages = read_pdf(file_path, int(most))
    except ImportError:
        return refused("pymupdf is not installed: pip install pymupdf")
    except Exception as exc:  # noqa: BLE001 - whatever the PDF library raises on a file, the file cannot be read
        return refused(f"PDF extraction failed: {exc}")
    if not pages["text"].strip():
        return no_text(pages["page_count"], "this block does no OCR: read it with an ocr block and give the text")
    return answer(pages["text"], pages)
