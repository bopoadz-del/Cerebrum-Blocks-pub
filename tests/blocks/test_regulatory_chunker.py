"""Regulatory chunker tests — ported behavior from <private-repo>."""
from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("ENV", "test")

from app.blocks.regulatory_chunker import RegulatoryChunkerBlock, chunk_free_text, chunk_regulatory_by_section


def _run(coro):
    return asyncio.run(coro)


def test_sections_never_split_mid_section():
    body1 = "First section body text that is long enough to matter. " * 6
    body2 = "Second section body text about regulatory compliance. " * 6
    body3 = "Appendix body with substance that matters for labels. " * 6
    text = f"Section 1\n{body1}\nSection 2\n{body2}\nAppendix 1\n{body3}"
    chunks = chunk_regulatory_by_section(text, doc="guideline-v2")
    assert len(chunks) == 3
    assert chunks[0].section == "guideline-v2 s.1"
    assert chunks[1].section == "guideline-v2 s.2"
    assert chunks[2].section.startswith("guideline-v2 Appendix 1")


def test_toc_stub_skipped():
    body2 = "Real body text for section two that is long enough to survive the stub filter. " * 4
    text = f"Section 1\nContents list .................. 2\nSection 2\n{body2}"
    chunks = chunk_regulatory_by_section(text, doc="d")
    assert len(chunks) == 1
    assert "Contents list" not in chunks[0].text


def test_free_text_windows_overlap():
    text = " ".join(f"word{i}" for i in range(2500))
    chunks = chunk_free_text(text, tokens=800, overlap_ratio=0.15)
    assert len(chunks) >= 3
    assert all(len(c.split()) <= 800 for c in chunks)


def test_qa_atomic():
    b = RegulatoryChunkerBlock()
    r = _run(b.process({"action": "chunk_qa", "question": "What is s.133?", "answer": "A guideline.", "doc_id": "qa-1"}))
    assert r["status"] == "ok"
    assert "Q: What is s.133?" in r["result"]["chunk"]["text"]
    assert "A: A guideline." in r["result"]["chunk"]["text"]


def test_unknown_action_refused():
    b = RegulatoryChunkerBlock()
    r = _run(b.process({"action": "nope"}))
    assert r["status"] == "error"


# ---------------------------------------------------------------------------
# Bad-input guards: empty/blank text (or non-dict input) previously returned
# status ok with chunks: [] — success on nothing. It must be refused.
# ---------------------------------------------------------------------------

def test_refuses_blank_regulatory_text():
    blk = RegulatoryChunkerBlock()
    out = _run(blk.process({"action": "chunk_regulatory", "text": "   "}))
    assert out["status"] == "error"


def test_refuses_empty_free_text():
    blk = RegulatoryChunkerBlock()
    out = _run(blk.process({"action": "chunk_free_text", "text": ""}))
    assert out["status"] == "error"


def test_refuses_empty_payload():
    blk = RegulatoryChunkerBlock()
    out = _run(blk.process({}))
    assert out["status"] == "error"


def test_refuses_non_dict_input():
    blk = RegulatoryChunkerBlock()
    assert _run(blk.process(12345))["status"] == "error"
    assert _run(blk.process(None))["status"] == "error"


def test_refuses_blank_qa():
    blk = RegulatoryChunkerBlock()
    out = _run(blk.process({"action": "chunk_qa", "question": "  ", "answer": "  "}))
    assert out["status"] == "error"


def test_still_chunks_real_regulatory_text():
    """does-its-job: a real multi-section document still chunks."""
    blk = RegulatoryChunkerBlock()
    body = "Regulatory compliance body text that is long enough to matter. " * 6
    text = f"Section 1\n{body}\nSection 2\n{body}"
    out = _run(blk.process({"action": "chunk_regulatory", "text": text, "doc": "g1"}))
    assert out["status"] == "ok"
    assert out["result"]["count"] >= 1


@pytest.mark.parametrize("line,label", [
    *((f"Section {number} Heading", f"s.{number}") for number in (
        "80", "80-IA", "80-IAB", "80-IAC", "80-IBA", "10(23FBA)", "10(23FCA)(ii)", "80CCD(1B)", "115BAB-1A", "92CA(3A)", "2000e-5(f)(1)",
        "5.2A", "64ZZH", "3(1)(a)", "5bis", "5-bis", "2-201", "2:201", "5/6", "5,6", "7Xyz", "IV", "A", "A1", "I-A")),
    *((f"Section 5{title}", "s.5") for title in (": Duties", ". Duties", "-Duties", "—Duties", ":Duties", ".Duties", ", duties", " (repealed)", "(Repealed)", "")),
    ("SECTION 80-IAB ZONES", "s.80-IAB"), ("Section 80-IAB.", "s.80-IAB"),
    ("Appendix 12B.3 Forms", "Appendix 12B.3"), ("Appendix A Forms", "Appendix A"), ("APPENDIX IV FORMS", "APPENDIX IV"),
    ("Annex 1B Forms", "Annex 1B"), ("Annex I-A Forms", "Annex I-A"), ("Annex-1b Forms", "Annex-1b"), ("Annex 80-IAB: Forms", "Annex 80-IAB"),
])
def test_a_label_is_the_whole_number_that_is_written(line, label):
    text = f"Section 7 Start\nZero.\n{line}\nBody of it.\nSection 900 Last\nEnd."
    assert [c.section for c in chunk_regulatory_by_section(text, doc="act")][1] == f"act {label}"


def test_a_bare_number_is_whole_too_and_a_section_spoken_of_is_no_heading():
    text = "80. Losses\nOne.\n80-IAB. Zones\nTwo.\n10(23FBA). Funds\nThree."
    assert [c.section for c in chunk_regulatory_by_section(text, doc="act")] == ["act s.80", "act s.80-IAB", "act s.10(23FBA)"]
    for spoken in ("Section 133 of the Ordinance applies to him.", "Section 4 above holds.", "Appendix A shall be filed.", "Section A new rule"):
        text = f"Section 9 Duties\nA broker keeps files.\n{spoken}\nSection 10 Fees\nNone."
        found = chunk_regulatory_by_section(text, doc="act")
        assert [c.section for c in found] == ["act s.9", "act s.10"] and spoken in found[0].text
