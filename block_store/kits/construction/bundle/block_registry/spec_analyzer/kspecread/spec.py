"""What a specification says, as facts: each figure, grade, standard and date with the sentence it stands in.

Nothing here says that a thing is asked for or ruled out: "Grade 40 bars are not to be used" gives the grade, the sentence
and the words that decide ("are not"). What a grade or a standard is by its own standard is added where it is known
(grades.py). Standard library only; ``read_pdf`` needs pymupdf.
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .facts import read_facts
from .grades import lookup_grade, lookup_standard
from .onecall import NotOneCall, one_call

_REBAR = re.compile(r"\b(?:rebars?|reinforc\w+|bars?|A615|A706|A996)\b", re.IGNORECASE)
_TITLE = r"[A-Z][A-Z \t,/&\-]{3,60}"
_SECTIONS = [re.compile(p, re.MULTILINE) for p in (
    rf"\bSECTION[ \t]+\d[\d \t.]{{0,14}}[-\u2013\u2014:][ \t]*({_TITLE})", rf"^[ \t]*(\d{{2}}[ \t]+\d{{2}}[ \t]+\d{{2}})[ \t]+({_TITLE})",
    rf"\b(?:PART|ARTICLE)[ \t]+\d+[:\s]+({_TITLE})",
)]
HOW_TO_USE = ("Give this list to your language model with the sentences: it says what each one means and quotes the sentence. Without a model a person reads the "
              "list. The block does not say what is asked for, forbidden, a most or a least.")
#: Fields of the first version that said what a text asks for. They are None, never empty, so that nobody takes them for "nothing is asked for".
NOT_SAID = ("grade_requirements", "material_specs", "compliance_flags")


def read_spec(text: str | list[str]) -> dict[str, Any]:
    """The facts of a specification, its standards once each, and its sections. ValueError for a text that holds nothing."""
    read = read_facts(text)
    standards: dict[str, dict[str, Any]] = {}
    for fact in read["facts"]:
        if fact["kind"] == "standard":
            known = lookup_standard(fact["value"])
            row = standards.setdefault(fact["value"], {"reference": fact["value"], "times": 0, **({"resolved": known} if known else {})})
            row["times"] += 1
        elif fact["kind"] == "grade":
            code = fact["value"]
            known = lookup_grade(code) or (lookup_grade(f"Grade {code}") if re.fullmatch(r"\d{2,3}", code) and _REBAR.search(fact["sentence"]) else None)
        else:
            continue
        if known:
            fact["resolved"] = known
    whole = text if isinstance(text, str) else "\n".join(text)
    sections: list[str] = []
    for pattern in _SECTIONS:
        for m in pattern.finditer(whole):
            title = " ".join(g.strip(" -\t") for g in m.groups() if g).strip()
            if len(title) > 3 and title not in sections:
                sections.append(title)
    return {**read, "standards_referenced": list(standards.values()), "sections_found": len(sections), "sections": sections,
            "how_to_use": HOW_TO_USE, **dict.fromkeys(NOT_SAID)}


def read_pdf(path: str | Path, most: int = 100) -> dict[str, Any]:
    """``texts``, one for each page that was read, how many pages were read and are in the file, and the pages without text
    (a scan). ValueError for a file that is cut short; ImportError without pymupdf."""
    import pymupdf as fitz  # its old name prints a warning on standard output from 1.28.2 on

    with fitz.open(path) as doc:
        in_file = len(doc)
        if doc.is_pdf and doc.is_repaired and not _has_its_end(path):
            raise ValueError("the file is cut short, its end is missing, so sentences in it can be missing too; export or copy it again")
        texts = [doc[i].get_text() for i in range(min(in_file, most))]
    return {"texts": texts, "page_count": len(texts), "pages_in_file": in_file,
            "pages_without_text": [n for n, t in enumerate(texts, start=1) if not t.strip()]}


def _has_its_end(path: str | Path) -> bool:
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
        inside = {"file_path": inside} if isinstance(inside, os.PathLike) else {"text": inside}
    try:
        given = one_call(inside, beside, TAKES, SAME)
    except NotOneCall as exc:
        return {}, refused(str(exc))
    if "file_path" in given and "text" in given:
        return {}, refused("both file_path and a text are given, and which of the two is the specification is not told. Give one")
    return given, None


def wrong_input(file_path: Any, text: Any, most: Any) -> dict[str, Any] | None:
    """The refusal of input that cannot be read; None when it can.

    A file is taken as a ``pathlib.Path`` only, from the product's own code. A path in text is what a request can send, and it
    could name any file on the machine."""
    if file_path is not None:
        if isinstance(file_path, str):
            return refused("file_path as text is not read: a request can send it, and it can name a file that is not the caller's. The product's own code hands "
                           "the file as a pathlib.Path; for a request, read the PDF with a pdf block and give its text")
        if not isinstance(file_path, os.PathLike):
            return refused("file_path must be the pathlib.Path of a PDF file, given by the product's own code")
        if not os.path.exists(file_path):
            return refused(f"File not found: {file_path}")
        if isinstance(most, bool) or not str(most).isdecimal() or int(most) < 1:
            return refused("max_pages must be a whole number of 1 or more")
        return None
    if text and not isinstance(text, str):
        return refused(f"The spec text must be text, not {type(text).__name__}")
    if not text or not text.strip():
        return refused("Provide the text of a specification, or a PDF as file_path, a pathlib.Path")
    return None


def no_text(pages: int, why: str) -> dict[str, Any]:
    """A scan nobody could read is not a specification without figures."""
    return refused(f"The PDF gives no text: its {pages} page(s) hold no text layer and {why}. Nothing was read.", page_count=pages)


def answer(text: str | None, pages: dict[str, Any] | None = None) -> dict[str, Any]:
    """``read_spec`` with what was not read of the file: a part of a specification must not pass for the whole of it."""
    out = {"status": "success", **read_spec(pages["texts"] if pages else text), "page_count": pages["page_count"] if pages else 0}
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
    """A specification from a text, or from a PDF that the product's own code hands as a ``pathlib.Path``."""
    wrong = wrong_input(file_path, text, most)
    if wrong:
        return wrong
    if file_path is None:
        return answer(text)
    try:
        pages = read_pdf(file_path, int(most))
    except ImportError:
        return refused("pymupdf is not installed: pip install pymupdf")
    except Exception as exc:  # noqa: BLE001 - whatever the PDF library raises on a file, the file cannot be read
        return refused(f"PDF extraction failed: {exc}")
    if not any(t.strip() for t in pages["texts"]):
        return no_text(pages["page_count"], "this block does no OCR: read it with an ocr block and give the text")
    return answer(None, pages)
