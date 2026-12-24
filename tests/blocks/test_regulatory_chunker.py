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


# A page breaks its lines where they are full. In each text below a line begins with a section a sentence only speaks of:
# the law has the sections 9 and 10, and s.9 is whole.
@pytest.mark.parametrize("above,line", [
    ("an event as defined in", "Section 3, and notification to the Commissioner."), ("treat such event as it would under", "Section 6A unless the provider gives the notice"),
    ("The levy under", "Section 44 shall be paid by the broker."), ("The levy under", "Section 44 and the rules made by him."),
    ("The levy under", "Section 44, the broker pays."), ("The levy under", "Section 44. He pays it."), ("The levy under", "Section 44(2) or 45 he pays."),
    ("The levy due under the", "Section 44 Levy Order"), ("as told in Section 3,", "Section 4 and Section 5."), ("sections 3 to 7 (see", "Section 44) and the rules."),
    ("the levy, and", "Section 80-IAB Zones, are left out."), ("set out in the", "Annex to this Act."), ("the form in", "Appendix B. He signs it."), ("AS DEFINED IN", "SECTION 3 OF THE ACT."),
    ("The levy is paid.", "Section 44 shall be read with section 45."), ("The levy is paid.", "Section 44 requires a broker to keep files."),
    ("The levy is paid.", "Section 44 requires a broker\nto keep files."), ("The levy under\n7\n", "Section 44. He pays it."),
])
def test_a_section_a_sentence_speaks_of_begins_no_section(above, line):
    text = f"Section 9 Duties\nA broker keeps files.\n{above}\n{line}\nAnd so on.\nSection 10 Fees\nNone."
    skipped, in_doubt = [], []
    found = chunk_regulatory_by_section(text, doc="act", skipped=skipped, in_doubt=in_doubt)
    assert [c.section for c in found] == ["act s.9", "act s.10"] and not skipped and not in_doubt
    assert found[0].text == text[:text.index("Section 10")].strip()


def test_the_same_in_a_text_with_bare_numbers():
    for above in ("a broker pays as told in section", "a broker keeps to sections 4 and", "a broker pays a levy of"):
        text = f"1. Duties\nIn his work {above}\n5. The broker signs.\n2. Fees\nNone."
        assert [c.section for c in chunk_regulatory_by_section(text, doc="act")] == ["act s.1", "act s.2"], above
    # a list, and titles that end in the same words, stay what they are
    text = "1. Files under section 4, and\n2. Minutes,\n3. Power to make rules\n4. Scope of this section\n5. Fees"
    assert [c.section for c in chunk_regulatory_by_section(text, doc="act")] == [f"act s.{n}" for n in range(1, 6)]


@pytest.mark.parametrize("line,label", [("Section 5 duties of brokers", "s.5"), ("Section 5 bis Duties", "s.5"), ("Section 5 to 7 Repealed", "s.5"),
                                        ("Section 5 and 6 Repealed", "s.5"), ("Appendix 2 to Part 5", "Appendix 2"), ("Section 5\nMay a broker act?", "s.5")])
def test_a_title_in_small_letters_is_a_title(line, label):
    for above in ("None.", "None.\n", "of the Act.\n12\n"):
        text = f"Section 4 Files\n{above}\n{line}\nBrokers pay.\nSection 900 Last\nEnd."
        assert [c.section for c in chunk_regulatory_by_section(text, doc="act")][1] == f"act {label}"
    text = "Section 1 scope\nSection 2 duties\nSection 3 fees"
    in_doubt = []
    assert len(chunk_regulatory_by_section(text, doc="act", in_doubt=in_doubt)) == 3 and not in_doubt


def test_a_section_under_a_line_that_stops_without_an_end_is_named():
    block = RegulatoryChunkerBlock()
    law = "Section 9 Duties\nA broker who violates\nSection 44. Brokers\nare warned.\nSection 10 Fees\nNone."
    told = _run(block.process({"text": law, "doc": "act"}))["result"]
    assert told["begun_under_an_unfinished_line"] == ["act s.44"]
    told = _run(block.process({"text": law.replace("violates\n", "violates.\n"), "doc": "act"}))["result"]
    assert "begun_under_an_unfinished_line" not in told
    # a page number under a long gap is no line of prose
    assert _run(block.process({"text": "Title" + "\n" * 1200 + "7\nSection 1 Scope\nAll.", "doc": "act"}))["result"]["count"] == 2
