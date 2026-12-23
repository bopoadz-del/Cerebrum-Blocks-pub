"""What a construction text states: its quantities, the materials it names, and what its kind of document adds.

It reads; it does not estimate. No quantity is worked out from another one, no figure is booked to a trade, and what is
not read is named with the reason. Standard library only.
"""

from __future__ import annotations

import re
from typing import Any

from .money import contract_sums
from .onecall import NotOneCall, one_call
from .quantities import read_quantities, sentences
from .wording import stated

#: The kinds of document a caller may name. Only the first four add something of their own.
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
_METHODS = ("pour", "cast", "place", "install", "erect", "frame")
_CLAUSES = {
    "payment_terms": r"\b(?:payment|pay|invoice)s?\b[\s\w]{0,50}?\b(?:term|schedule|milestone)s?\b",
    # "LD" in capitals: "ld" stands in "building" and "held"
    "liquidated_damages": r"\bliquidated(?:\s+and\s+ascertained)?\s+damages\b|\bdelay\s+damages\b|(?-i:\bL(?:A)?Ds?\b)",
    "retention": r"\b(?:retention|retainage)\b(?!\s+(?:tank|pond|basin|wall|time|system)s?\b)",
    "termination": r"\b(?:terminat\w+|cancel\w*|end(?:s|ed|ing)?)\b[\s\w]{0,100}?\b(?:notice|for\s+cause)\b",
}
_ACTORS = (("contractor", r"\b(?:contractor|builder)\b"), ("employer", r"\b(?:employer|owner|client)\b"))
_MILESTONES = ("milestone", "substantial completion", "practical completion", "handover")
_ACTIVITY = re.compile(r"\b(?:activity|task)\s+(?:no\.?\s*|id\s*)?:?\s*(?P<id>[A-Z]{0,5}[-.]?\d+(?:[-.][A-Z0-9]+)*[A-Z]?)\b"
                       r"|^[ \t]*(?P<code>(?-i:[A-Z]{1,5})[-.]?\d{2,}(?:[-.][A-Z0-9]+)*)\b", re.IGNORECASE | re.MULTILINE)


def _word(keyword: str, text: str) -> re.Match[str] | None:
    """The keyword as a word of its own: "sand" is not in "thousand", nor "tile" in "textile"."""
    return re.search(rf"\b{keyword}(?:s|es|ed|ing)?\b", text, _FLAGS)


def _line(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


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


def _specification(text: str) -> dict[str, Any]:
    checks = []
    for _start, sentence in sentences(text):
        m = re.search(r"\b(?:inspect\w*|witness\w*|hold\s+points?)\b", sentence, _FLAGS)
        if m:
            said = stated(sentence[:m.start()], sentence[m.end():])
            checks.append({"type": "qa_qc", "value": _line(sentence)[:400],
                           "asked_for": {"named": True, "excluded": False}.get(said)})
    return {"methods": [{"type": "method", "value": word} for word in _METHODS if _word(word, text)],
            "qa_qc": [c for c in checks if c["asked_for"]],
            "qa_qc_not_asked_for": [c for c in checks if not c["asked_for"]]}


def _contract(text: str, percents: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any], list[dict[str, Any]]]:
    """(the clauses and duties, the money terms, the figures of them that were not read)."""
    clauses, duties = [], []
    parts = sentences(text)
    for name, pattern in _CLAUSES.items():
        said = [(stated(line[:m.start()], line[m.end():]), line, m.group(0))
                for _start, line in parts for m in re.finditer(pattern, line, _FLAGS)]
        if said:
            kept = [row for row in said if row[0] != "excluded"]
            clauses.append({"type": name, "found": bool(kept), "count": len(kept), "example": _line((kept or said)[0][2])[:200],
                            "sentence": _line((kept or said)[0][1])[:400], "said_not_to_apply": len(said) - len(kept)})
    for _start, line in parts:
        for actor, pattern in _ACTORS:
            m = re.search(pattern + r"(?P<gap>[^.;]{0,160}?)\b(?:shall|must|will)\b(?P<no>\s+(?:not|never)\b)?", line, _FLAGS)
            if m:
                barred = m.group("no") or re.search(r"\b(?:no|neither)\s+(?:the\s+)?$", line[:m.start()], _FLAGS)
                duties.append({"type": f"{actor}_{'prohibition' if barred else 'obligation'}", "text": _line(line)[:600]})
    sums, unread = contract_sums(text)
    terms: dict[str, Any] = {}
    if sums:
        alike = {(s["amount"], s["currency"], s.get("bound")) for s in sums}
        one = sums[0] if len(alike) == 1 else {}
        terms = {"contract_value": one.get("written"), "contract_value_amount": one.get("amount"), "contract_value_currency": one.get("currency")}
        if one.get("bound"):
            terms["contract_value_bound"] = one["bound"]
        if not one:
            terms["contract_values"] = sums  # the text states more than one: which of them holds is for the reader
    kept = [p for p in percents if p["value"] is not None and not p.get("negated")
            and any(re.search(r"\b(?:retention|retainage)\b", str(p.get(side) or ""), _FLAGS) for side in ("item", "before", "after"))]
    held = {(p["value"], p.get("bound")) for p in kept}
    if len(held) == 1:
        terms["retention"] = f"{kept[0]['value']}%"
        for field in ("bound", "bound_unsure", "bound_words"):
            if field in kept[0]:
                terms[f"retention_{field}"] = kept[0][field]
    elif kept:
        terms["retentions"] = [{"value": f"{p['value']}%", "bound": p.get("bound"), "context": p["context"]} for p in kept]
    return {"clauses": clauses, "obligations": duties}, terms, unread


def _schedule(text: str, times: list[dict[str, Any]]) -> dict[str, Any]:
    """Each activity with the first length of time written behind it; one without is named, not left out."""
    found = list(_ACTIVITY.finditer(text))
    activities, unread = [], []
    for at, m in enumerate(found):
        name = m.group("id") or m.group("code")
        line_end = text.find("\n", m.end())
        end = min(found[at + 1].start() if at + 1 < len(found) else len(text), line_end if line_end >= 0 else len(text))
        if any(t["start"] == m.start(m.lastgroup) for t in times):
            continue  # "each activity 10 days": the 10 is a duration and no activity's number
        span = next((t for t in times if m.end() <= t["start"] < end), None)
        if span is None or span["value"] is None:
            if m.group("id") or re.search(r"[A-Za-z]{3}", text[m.end():end]):
                unread.append({"id": name, "text": _line(text[m.start():end])[:200], "reason": "no duration was read behind it"})
            continue
        row = {"id": name, "name": _line(text[m.end():span["start"]]).strip(" :,;-–|("), "duration": str(span["value"]),
               "duration_unit": span["unit"], "type": "activity"}
        activities.append({**row, **{k: span[k] for k in ("bound", "bound_unsure", "bound_words", "negated") if k in span}})
    lower = text.lower()
    return {"activities": activities, "activities_not_read": unread,
            "milestones": [{"type": "milestone", "name": word} for word in _MILESTONES if word in lower]}


_KEPT = ("item", "value", "low", "high", "unit", "per", "bound", "bound_unsure", "bound_words", "negated", "negated_unsure", "measure", "sides")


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
    """Everything the text states, as one record with ``status``; a refusal says why nothing was read."""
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
    read = read_quantities(text)
    found = [{"type": q["kind"], **{k: v for k, v in q.items() if k != "kind"}} for q in read["quantities"]]
    by_kind: dict[str, Any] = {}
    for row in found[:most] if quantities else ():
        by_kind.setdefault(row["type"], []).append({k: row[k] for k in _KEPT if k in row})
    not_read = list(read["not_read"])
    own: dict[str, Any] = {}
    if kind == "specification":
        own = _specification(text)
    elif kind == "contract":
        own, terms, unread = _contract(text, [q for q in found if q["type"] == "percent"])
        by_kind.update(terms)
        # A contract sum that was read is no longer unread, though a reader of quantities could not tell it.
        whole = [s["written"].replace(" ", "") for s in terms.get("contract_values", ())] or [str(terms.get("contract_value") or "").replace(" ", "")]
        not_read = [n for n in not_read if not any(w and n["raw"].replace(" ", "") in w for w in whole)]
        have = {n["raw"].replace(" ", "") for n in not_read}
        not_read += [u for u in unread if not any(h in u["raw"].replace(" ", "") for h in have)]
    elif kind == "schedule":
        own = _schedule(text, [q for q in found if q["type"] in ("time", "working time", "calendar period")])
        by_kind.update(activities=len(own["activities"]), milestones=len(own["milestones"]))
    named = materials_named(text) if materials else []
    bare = read["figures_without_unit"]
    meta: dict[str, Any] = {
        "analysis_type": kind, "analysis_type_from": "the caller" if said else "the words of the text",
        "measurement_count": len(found), "measurements_left_out": max(0, len(found) - most) if measurements else 0,
        "figures_without_unit_left_out": max(0, len(bare) - most),
    }
    if not found:
        meta["note"] = "The text holds no figure with a unit this block knows."
    figures = len(found) + len(not_read) + len(bare)
    return {"status": "success", **own, "measurements": found[:most] if measurements else [], "quantities": by_kind, "materials": named,
            "not_read": not_read, "figures_without_unit": bare[:most],
            # The share of the text's figures that were read with a unit; it says nothing of whether the text is right.
            "confidence": round(len(found) / figures, 2) if figures else 0,
            "raw_text": text[:2000] if raw else "", "metadata": meta}


def refused(message: str) -> dict[str, Any]:
    """Nothing was read, and why."""
    return {"status": "error", "error": message, "measurements": [], "quantities": {}, "materials": [], "confidence": 0, "raw_text": "",
            "metadata": {"error": message}}
