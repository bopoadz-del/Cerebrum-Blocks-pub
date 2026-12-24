"""What a construction text holds, as facts: each figure, grade, standard and date with the sentence it stands in.

It reads; it does not estimate and it does not judge. No quantity is worked out from another one, no figure is booked to a
trade, and nothing is said of what is asked for, forbidden, a limit or the contract sum: the sentence and its words that
decide are given for the reader. Standard library only.
"""

from __future__ import annotations

import re
from bisect import bisect_left
from typing import Any

from .facts import read_facts
from .onecall import NotOneCall, one_call

#: The kinds of document a caller may name. A schedule adds its activities; the others change nothing of what is read.
KINDS = ("drawing", "specification", "contract", "schedule", "generic",
         "ncr", "rfi", "payment", "change_order", "design_review", "risk")
_FLAGS = re.IGNORECASE

#: Words that a kind of document uses, in the order they are looked for. Each is a word of its own: "ncr" is not in "concrete".
_KIND_WORDS = (
    ("ncr", ("non-conformance", "nonconformance", "ncr", "disposition", "corrective action")),
    ("rfi", ("request for information", "rfi", "technical query")),
    ("payment", ("payment request", "interim payment", "certified amount")),
    ("change_order", ("variation order", "request for modification", "rfm", "scope change")),
    ("design_review", ("design review", "review comments", "design acceptance", "for comment")),
    ("risk", ("risk register", "risk score", "mitigation")),
    ("contract", ("contract sum", "contract price", "contract value", "contract amount", "agreement", "liquidated damages", "the employer", "the parties")),
    ("schedule", ("gantt", "milestone", "primavera", "activity id", "critical path")),
    ("drawing", ("drawing", "plan", "elevation", "section", "scale", "dimension")),
    ("specification", ("specification", "masterformat", "division", "material")),
    ("contract", ("contract", "clause", "shall", "party", "terms")),
    ("schedule", ("schedule", "activity", "duration")),
)
_MATERIALS = ("concrete", "steel", "rebar", "brick", "block", "glass", "aluminum", "aluminium", "timber", "insulation", "membrane", "tile",
              "gypsum", "cement", "aggregate", "sand")
_ACTIVITY = re.compile(r"\b(?:activity|task)\s+(?:no\.?\s*|id\s*)?:?\s*(?P<id>[A-Z]{0,5}[-.]?\d+(?:[-.][A-Z0-9]+)*[A-Z]?)\b"
                       r"|^[ \t]*(?P<code>(?-i:[A-Z]{1,5})[-.]?\d{2,}(?:[-.][A-Z0-9]+)*)\b", re.IGNORECASE | re.MULTILINE)


HOW_TO_USE = ("Give this list to your language model with the sentences: it says what each one means and quotes the sentence. Without a model a person reads the "
              "list. The block does not say what is asked for, forbidden, a most or a least, or which amount is the contract sum.")
#: Kinds that are no measure of a thing.
_NO_MEASURE = ("money", "figure", "grade", "standard", "date", "time of day", "code", "reference")


def _word(keyword: str, text: str) -> re.Match[str] | None:
    """The keyword as a word of its own: "sand" is not in "thousand", nor "tile" in "textile"."""
    return re.search(rf"\b{keyword}(?:s|es|ed|ing)?\b", text, _FLAGS)


def detect_kind(text: str) -> str:
    """The kind of document the text's own words speak of, from its first 5,000 letters."""
    start = text[:5000]
    for kind, words in _KIND_WORDS:
        if any(re.search(rf"\b{re.escape(word)}s?\b", start, _FLAGS) for word in words):
            return kind
    return "generic"


def materials_named(text: str) -> list[dict[str, Any]]:
    found = [(word, _word(word, text)) for word in _MATERIALS]
    return [{"material": word, "context": text[max(0, m.start() - 50):m.end() + 50]} for word, m in found if m]


def _schedule(pages: list[str], facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Each line that names an activity, with the lengths of time and the dates written in it. Which of them is its duration
    ("starts 3 days after A100 and takes 12 days") is for the reader."""
    times: dict[int, list[dict[str, Any]]] = {}
    for fact in facts:
        if fact["kind"] in ("time", "working time", "calendar period", "date"):
            times.setdefault((fact["page"] or 1) - 1, []).append(fact)
    activities = []
    for page, text in enumerate(pages):
        here = times.get(page, [])
        starts = [t["start"] for t in here]
        found = list(_ACTIVITY.finditer(text))
        for at, m in enumerate(found):
            name, begin = m.group("id") or m.group("code"), m.start("id") if m.group("id") else m.start("code")
            line_end = text.find("\n", m.end())
            end = min(found[at + 1].start() if at + 1 < len(found) else len(text), line_end if line_end >= 0 else len(text))
            said = here[bisect_left(starts, begin):bisect_left(starts, end)]
            if said and said[0]["start"] == begin:
                continue  # "each activity 10 days": the 10 is a length of time and no activity's number
            activities.append({"id": name, "text": re.sub(r"\s+", " ", text[m.start():end]).strip(), "page": page + 1 if len(pages) > 1 else None, "start": m.start(),
                               "times": [{k: t[k] for k in ("kind", "value", "unit", "raw", "together", "may_be", "reason") if t.get(k) is not None} for t in said]})
    return activities


#: The settings of a call, each with its name in ``analyse``.
SETTINGS = {"analysis_type": "kind", "max_measurements": "most", "extract_measurements": "measurements",
            "extract_quantities": "quantities", "extract_materials": "materials", "include_raw": "raw"}
#: Names of one field: a Store that is handed a bare text or an address puts it under ``text``.
TEXTS = ("text", "content", "message", "body", "input", "url")
#: What a record that a pdf or ocr block made holds beside its text. It is taken and not read.
_CARRIED = ("source", "metadata", "pages", "file_path", "filename")
TAKES = (*TEXTS, *SETTINGS, *_CARRIED)


def ask(inside: Any, beside: Any = None, defaults: dict[str, Any] | None = None) -> dict[str, Any]:
    """``analyse`` for a call of two places: ``inside`` is the input, the text or a record with it, and may be what a request
    sent; ``beside`` is what the product says. Where the two differ the call is refused."""
    if inside is not None and not isinstance(inside, dict):
        inside = {"text": inside}
    try:
        given = one_call(inside, beside, TAKES, (TEXTS,))
    except NotOneCall as exc:
        return refused(str(exc))
    text = given.get("text", {k: given[k] for k in _CARRIED if k in given} or None)
    return analyse(text, **{SETTINGS[k]: v for k, v in {**(defaults or {}), **given}.items() if k in SETTINGS})


def analyse(text: Any, kind: str | None = None, most: int = 1000, *, measurements: bool = True, quantities: bool = True,
            materials: bool = True, raw: bool = False) -> dict[str, Any]:
    """Everything the text holds, as one record with ``status``; a refusal says why nothing was read. ``most`` is for
    ``measurements`` and ``quantities``; ``facts`` is always whole."""
    if isinstance(text, dict):
        given = text["text"] if "text" in text else text.get("content")
        if text and given is None:
            return refused("The input holds no text: give {'text': ...}, read from the file with a pdf or ocr block first")
        text = given
    if text is None:
        return refused("No text provided")
    if not isinstance(text, str):
        return refused(f"The text must be text, not {type(text).__name__}")
    if not text.strip():
        return refused("The text is empty")
    if kind is not None and kind not in KINDS:
        return refused(f"analysis_type must be one of: {', '.join(KINDS)}")
    if isinstance(most, bool) or not isinstance(most, int) or most < 1:
        return refused("max_measurements must be a whole number of 1 or more")
    for name, value in (("extract_measurements", measurements), ("extract_quantities", quantities), ("extract_materials", materials)):
        if not isinstance(value, bool):
            return refused(f"{name} must be true or false")
    said, kind = kind is not None, kind or detect_kind(text)
    read = read_facts(text)
    facts, not_read = read["facts"], read["not_read"]
    found = [{"type": f["kind"], **f} for f in facts if f["unit"] and f["kind"] not in _NO_MEASURE]
    by_kind: dict[str, Any] = {}
    for row in found[:most] if quantities else ():
        by_kind.setdefault(row["type"], []).append({k: row[k] for k in ("value", "unit", "per", "raw", "together") if row.get(k) is not None})
    own: dict[str, Any] = {}
    if kind == "schedule":
        own["activities"] = _schedule(text.split("\f"), sorted(facts + not_read, key=lambda r: (r["page"] or 0, r["start"])))
    meta: dict[str, Any] = {
        "analysis_type": kind, "analysis_type_from": "the caller" if said else "the words of the text",
        "measurement_count": len(found), "measurements_left_out": max(0, len(found) - most) if measurements else 0,
    }
    if not found:
        meta["note"] = "The text holds no figure with a unit this block knows; facts lists every other figure."
    count = len(facts) + len(not_read)
    return {"status": "success", **read, **own, "measurements": found[:most] if measurements else [], "quantities": by_kind,
            "materials": materials_named(text) if materials else [], "how_to_use": HOW_TO_USE,
            # The share of the figures and codes that can be read in one way; it says nothing of whether the text is right.
            "confidence": round(len(facts) / count, 2) if count else 0,
            "raw_text": text[:2000] if raw else "", "metadata": meta}


def refused(message: str) -> dict[str, Any]:
    """Nothing was read, and why."""
    return {"status": "error", "error": message, "facts": [], "not_read": [], "measurements": [], "quantities": {}, "materials": [], "confidence": 0, "raw_text": "",
            "metadata": {"error": message}}
