"""Regulatory Chunker — dual-RAG chunking rules, ported from <private-repo>
``backend/app/<private-repo>/rag/chunking.py`` (L1/L2 + section-aware).

Ported: free-text windows (800 words, 15% overlap), regulatory section
splitting that never cuts mid-section, appendix/annex label tracking, and
atomic QA pairs (Q never split from A).

Nothing of a law is left out without a word: the text before the first
section is a chunk, a section is kept however short it is, and the only lines
set aside are those of a table of contents (each ends in dots and a page
number), which the answer lists under ``skipped``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, List, Optional

from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "regulatory_chunker", "status": status, "result": result, "error": error, "detail": detail}


CHUNK_TOKENS = 800
CHUNK_OVERLAP_RATIO = 0.15

#: The number of a section, whole, for a citation names it: all that is written up to the next space, whatever its shape
#: (5.2A, 80CCD, 80-IAB, 10(23FBA), 2-201, 3(1)(a), 7Xyz). Only a title written against it ("5-Duties", "5:Fees") and
#: the dots that lead to a page number are not part of it; the full stop, comma or colon at its end is taken off after.
_REST = r"(?:(?![-(.–—:][A-Z][a-z]{2}|[–—:][a-z]|\.{2}|…)\S)*"
_NUMBER = rf"\d{_REST}"
#: A number that is a letter or a Roman one: A, IV, A1, I-A, A(2). A longer word is a word.
_LETTERS = r"(?:[-.]?\d(?:(?!\.{2}|…)\S)*|-[A-Z]{1,3}(?!\w)|\([0-9A-Za-z]{1,6}\))*(?![^\W_])(?=[.:,;–—-]*(?:$|[ \t]+(?![a-z])))"
_SECTION_RE = re.compile(
    r"(?m)^(?:"
    rf"(?:Section|SECTION)(?:\s+({_NUMBER}|(?<=[ \t])(?:[IVXL]{{1,7}}|[A-Z]){_LETTERS}))"
    rf"|((?:Appendix|APPENDIX)(?:\s+{_NUMBER}|[ \t]+(?:[IVXL]{{1,7}}|[A-Z]{{1,2}}){_LETTERS}))"
    rf"|((?:Annex|ANNEX)(?:-[a-z0-9]{_REST}|(?:-|[ \t]+)(?:{_NUMBER}|(?:[IVXL]{{1,7}}|[A-Z]{{1,2}}){_LETTERS}))?(?!\w))"
    r"|(\d+[A-Z]*(?:-[A-Z]+\d*)*(?:\([0-9A-Za-z]{1,6}\))*)\.\s+[A-Z]"
    r")"
)
#: "Section 133 of the Ordinance", "Section 4 above" at a line's start speak of a section; none begins there.
_SPOKEN_OF_RE = re.compile(r"[ \t]+(?:of|above|below|hereof|thereof|applies|apply)\b")
#: After "Section 5": the line ends or a title begins. "Section 133 of the Ordinance" at a line's start is a sentence.
_TITLE_RE = re.compile(r"[ \t.:\u2013\u2014-]*(?:[^\sa-z]|$)", re.MULTILINE)
#: A line of a table of contents: dots that lead to a page number.
_TOC_LINE_RE = re.compile(r"(?:(?:\.\s?){3,}|…)[\s.…]*(?:\d{1,4}|[ivxlc]{1,7})\s*$", re.IGNORECASE)


@dataclass
class TextChunk:
    text: str
    section: Optional[str] = None
    meta: Optional[dict] = None


def _tokenize(text: str) -> List[str]:
    return text.split()


def _detokenize(tokens: List[str]) -> str:
    return " ".join(tokens)


def chunk_free_text(text: str, *, tokens: int = CHUNK_TOKENS, overlap_ratio: float = CHUNK_OVERLAP_RATIO) -> List[str]:
    words = _tokenize(text.strip())
    if not words:
        return []
    if len(words) <= tokens:
        return [_detokenize(words)]
    overlap = max(1, int(tokens * overlap_ratio))
    stride = max(1, tokens - overlap)
    chunks: List[str] = []
    start = 0
    while start < len(words):
        end = min(start + tokens, len(words))
        piece = _detokenize(words[start:end]).strip()
        if piece:
            chunks.append(piece)
        if end >= len(words):
            break
        start += stride
    return chunks


def _is_toc_stub(body: str) -> bool:
    """Only lines of contents, under a heading or without one: at least one line leads to a page, and no other says anything."""
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    led = [bool(_TOC_LINE_RE.search(line)) for line in lines]
    return any(led) and all(led[1:] if len(led) > 1 else led)


def _looks_like_main_guideline_intro(body: str) -> bool:
    head = body.lower()[:500]
    return "section 133" in head or "insurance ordinance" in head


def _headings(text: str) -> List[re.Match]:
    """Where sections begin. A part (the main text, each appendix or annex) that writes its headings as "Section 5"
    numbers its lists as "1.", "2.": there such a line belongs to the section it stands in."""
    parts: List[List[re.Match]] = [[]]
    for match in _SECTION_RE.finditer(text):
        if not match.group(4) and _SPOKEN_OF_RE.match(text, match.end()):
            continue
        if match.group(2) or match.group(3):
            parts.append([])
        parts[-1].append(match)
    out: List[re.Match] = []
    for part in parts:
        written_out = any(m.group(1) and _TITLE_RE.match(text, m.end()) for m in part)
        out += [m for m in part if not (written_out and m.group(4))]
    return out


def _whole(label: str) -> str:
    """The label without the punctuation that ends it, and without a bracket that was opened before it."""
    label = label.strip()
    while label and (label[-1] in ".,;:–—-([*" or (label[-1] == ")" and label.count(")") > label.count("("))):
        label = label[:-1]
    return label


def _label_for_match(doc: str, match: re.Match, *, appendix_prefix: Optional[str]):
    if match.group(2):
        prefix = f"{doc} {_whole(match.group(2))}"
        return prefix, prefix
    if match.group(3):
        prefix = f"{doc} {_whole(match.group(3))}"
        return prefix, prefix
    num = _whole(match.group(1) or match.group(4))
    if appendix_prefix:
        return f"{appendix_prefix} s.{num}", appendix_prefix
    return f"{doc} s.{num}", appendix_prefix


def chunk_regulatory_by_section(text: str, *, doc: str, skipped: Optional[List[dict]] = None) -> List[TextChunk]:
    """One chunk for each section. Lines of contents that were set aside are put into ``skipped``."""
    text = text.strip()
    if not text:
        return []

    def chunk(body: str, label: str) -> TextChunk:
        return TextChunk(text=body, section=label, meta={"doc": doc, "section": label})

    matches = _headings(text)
    if not matches:
        return [chunk(text, f"{doc} s.1")]
    chunks: List[TextChunk] = []
    before = text[:matches[0].start()].strip()
    if before:
        chunks.append(chunk(before, f"{doc} before the first section"))
    appendix_prefix: Optional[str] = None
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        body = text[match.start():end].strip()
        if _is_toc_stub(body):
            if skipped is not None:
                skipped.append({"text": body, "why": "a line of the table of contents"})
            continue
        num = _whole(match.group(1) or match.group(4) or "")
        if num == "1" and _looks_like_main_guideline_intro(body):
            appendix_prefix = None
        section_label, appendix_prefix = _label_for_match(doc, match, appendix_prefix=appendix_prefix)
        chunks.append(chunk(body, section_label))
    return chunks or [chunk(text, f"{doc} s.1")]


def chunk_qa_atomic(question: str, answer: str, *, doc_id: str) -> TextChunk:
    q = question.strip()
    a = answer.strip()
    return TextChunk(text=f"Q: {q}\nA: {a}", section=doc_id, meta={"unit_type": "qa_pair", "question": q})


class RegulatoryChunkerBlock(UniversalBlock):
    """Dual-RAG chunking ported from <private-repo>: section-aware regulatory
    splitting + free-text windows + atomic QA pairs."""

    name = "regulatory_chunker"
    version = "1.0.0"
    description = (
        "Dual-RAG chunking ported from <private-repo> rag/chunking.py: regulatory "
        "sections never split mid-section and none left out (lines of contents are "
        "listed as skipped), free-text windows of 800 words with 15% overlap, atomic QA pairs."
    )
    one_call = True
    layer = 3
    tags = ["rag", "chunking", "insurance", "regulatory", "<private-repo>"]
    requires = []

    default_config = {"tokens": CHUNK_TOKENS, "overlap_ratio": CHUNK_OVERLAP_RATIO}

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "chunk_regulatory", "doc": "guideline-v2", "text": "Section 1 ...\\nSection 2 ..."}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "chunks", "type": "json", "label": "Chunks"}]},
    }

    @only_what_is_said(beside=True)
    async def process(self, input_data, params=None):
        payload = {**(params or {}), **input_data}
        for name in ("text", "doc", "question", "answer", "doc_id"):
            if name in payload and not isinstance(payload[name], str):
                return _envelope("error", error=f"{name} must be a text (got {type(payload[name]).__name__})")
        action = str(payload.get("action", "chunk_regulatory")).lower()
        try:
            if action in ("chunk_regulatory", "regulatory", "by_section"):
                text = str(payload.get("text", ""))
                if not text.strip():
                    return _envelope("error", error="text must be a non-empty string")
                skipped: List[dict] = []
                chunks = chunk_regulatory_by_section(text, doc=str(payload.get("doc", "doc")), skipped=skipped)
                labels = [c.section for c in chunks]
                twice = sorted({label for label in labels if labels.count(label) > 1})
                return _envelope("ok", {"chunks": [{"text": c.text, "section": c.section, "meta": c.meta} for c in chunks], "count": len(chunks), "skipped": skipped,
                                        # a text numbered with bare numbers alone: a list inside a section looks like the next section
                                        **({"labels_used_more_than_once": twice} if twice else {})})
            if action in ("chunk_free_text", "free_text"):
                text = str(payload.get("text", ""))
                if not text.strip():
                    return _envelope("error", error="text must be a non-empty string")
                tokens = int(payload.get("tokens", self.default_config["tokens"]))
                overlap = float(payload.get("overlap_ratio", self.default_config["overlap_ratio"]))
                if tokens < 1 or not 0 <= overlap < 1:
                    return _envelope("error", error="tokens (the words of a window) must be at least 1, and overlap_ratio from 0 to below 1")
                chunks = chunk_free_text(text, tokens=tokens, overlap_ratio=overlap)
                return _envelope("ok", {"chunks": chunks, "count": len(chunks)})
            if action in ("chunk_qa", "qa_atomic"):
                question = str(payload.get("question", ""))
                answer = str(payload.get("answer", ""))
                if not question.strip() and not answer.strip():
                    return _envelope("error", error="chunk_qa requires a non-empty question or answer")
                c = chunk_qa_atomic(question, answer, doc_id=str(payload.get("doc_id", "qa")))
                return _envelope("ok", {"chunk": {"text": c.text, "section": c.section, "meta": c.meta}})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["chunk_regulatory", "chunk_free_text", "chunk_qa"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        told = (await super().execute(input_data, params))["result"]
        return told if "block_id" in told else _envelope("error", error=told.get("error"))
