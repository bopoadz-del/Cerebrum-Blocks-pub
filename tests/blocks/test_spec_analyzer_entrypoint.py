"""spec_analyzer: the ADVERTISED entry point, against a real PDF.

``process()`` is the method the registry advertises and the only one a caller
ever reaches: it opens a file, honours ``max_pages``, resolves what it read
against the grade and standards tables, and refuses a request it cannot serve.

The fixture is a real artifact: a PDF written to disk with PyMuPDF and reopened
from disk by the block's own reader. Assertions are on the grades,
standards and clauses that had to come out of that file's text layer.
"""
from __future__ import annotations

import fitz
import pytest

from app.blocks.spec_analyzer import SpecAnalyzerBlock

SPEC_LINES = [
    "SECTION 03300 - CONCRETE FORMWORK AND ACCESSORIES",
    "",
    "Part 2 - Products",
    "",
    "Concrete shall be Grade C30/37 in accordance with BS EN 1992-1-1.",
    "Reinforcing steel shall be deformed bars to ASTM A615-22.",
    "All structural concrete shall conform to ACI 318.",
    "Test certificate shall be provided for every delivered batch.",
]

PAGE_TWO_LINES = [
    "Structural steel shall comply with ASTM A992 for wide-flange shapes.",
]


def _write_spec_pdf(path, pages):
    doc = fitz.open()
    for lines in pages:
        page = doc.new_page()
        y = 72
        for line in lines:
            if line:
                page.insert_text((72, y), line, fontsize=10)
            y += 16
    doc.save(str(path))
    doc.close()
    return path


def _grades(result):
    return {(g["kind"], g["value"]) for g in result["facts"]}


async def test_process_reads_a_real_spec_pdf_from_disk(tmp_path):
    """One PDF in, the citations that are actually printed on it out."""
    pdf = _write_spec_pdf(tmp_path / "spec.pdf", [SPEC_LINES])

    result = await SpecAnalyzerBlock().process({"file_path": pdf})

    assert result["status"] == "success"
    assert result["page_count"] == 1

    grades = _grades(result)
    assert ("standard", "ASTM A615-22") in grades
    assert ("standard", "ACI 318") in grades
    assert ("standard", "BS EN 1992-1-1") in grades
    assert ("grade", "C30/37") in grades

    # The section heading the file opens with.
    assert result["sections_found"] >= 1
    assert any("CONCRETE FORMWORK AND ACCESSORIES" in s for s in result["sections"])

    # Each code with the sentence it stands in, whole, and the words that bear on its meaning.
    aci = next(g for g in result["facts"] if g["value"] == "ACI 318")
    assert aci["sentence"] == "All structural concrete shall conform to ACI 318." and aci["page"] == 1
    assert aci["words_that_decide"] == ["shall"] and aci["meaning"] == "for the reader of the sentence"
    assert {"concrete", "test certificate"} <= {n["name"] for n in result["named"]}
    # The first version's fields said what is asked for. They say nothing now, and are never an empty list.
    assert result["grade_requirements"] is result["material_specs"] is result["compliance_flags"] is None


async def test_process_resolves_what_it_extracted_against_the_reference_tables(tmp_path):
    """An extracted code is not left as a bare string: C30/37 resolves to its
    characteristic strength, ASTM A615 to what the standard covers."""
    pdf = _write_spec_pdf(tmp_path / "spec.pdf", [SPEC_LINES])

    result = await SpecAnalyzerBlock().process({"file_path": pdf})

    c30 = next(
        g for g in result["facts"]
        if g["kind"] == "grade" and g["value"] == "C30/37"
    )
    assert c30["resolved"]["fck_mpa"] == 30
    assert c30["resolved"]["kind"] == "concrete"
    assert c30["resolved"]["system"] == "EN"

    by_value = {s["reference"]: s for s in result["standards_referenced"]}
    assert by_value["ASTM A615-22"]["resolved"]["reference"] == "ASTM A615"
    assert by_value["ASTM A615-22"]["resolved"]["category"] == "rebar"
    assert (
        by_value["ACI 318"]["resolved"]["covers"]
        == "Building code requirements for structural concrete"
    )
    # Each once, however often it is named.
    keys = [s["reference"] for s in result["standards_referenced"]]
    assert len(keys) == len(set(keys))


async def test_process_honours_max_pages_instead_of_reading_the_whole_file(tmp_path):
    """The cap is real: with max_pages=1 the page-2 standard is absent, and
    without it the same file yields it."""
    pdf = _write_spec_pdf(tmp_path / "two_page.pdf", [SPEC_LINES, PAGE_TWO_LINES])
    block = SpecAnalyzerBlock()

    capped = await block.process({"file_path": pdf}, {"max_pages": 1})
    full = await block.process({"file_path": pdf})

    assert capped["page_count"] == 1
    assert ("standard", "ASTM A992") not in _grades(capped)

    assert full["page_count"] == 2
    assert ("standard", "ASTM A992") in _grades(full)


async def test_process_accepts_raw_spec_text_without_a_file(tmp_path):
    result = await SpecAnalyzerBlock().process(
        {"text": "Reinforcement shall be Grade B500B to BS 4449."}
    )

    assert result["status"] == "success"
    assert result["page_count"] == 0
    b500b = next(
        g for g in result["facts"]
        if g["kind"] == "grade" and g["value"] == "B500B"
    )
    assert b500b["resolved"]["fy_mpa"] == 500
    assert b500b["resolved"]["kind"] == "rebar"


async def test_process_refuses_a_request_with_neither_file_nor_text():
    """No input is an error, not an empty spec analysis. An empty
    list of facts reported as success reads to a caller as 'this
    specification names no grades'."""
    result = await SpecAnalyzerBlock().process({})

    assert result["status"] == "error"
    assert result["error"] == "Provide the text of a specification, or a PDF as file_path from the program"
    assert "facts" not in result


async def test_process_refuses_a_file_path_that_does_not_exist(tmp_path):
    missing = tmp_path / "not_here.pdf"

    result = await SpecAnalyzerBlock().process({"file_path": missing})

    assert result["status"] == "error"
    assert result["error"] == f"File not found: {missing}"


async def test_process_reports_a_pdf_it_cannot_parse_rather_than_an_empty_spec(tmp_path):
    """A file that is not a PDF must surface the extraction failure."""
    fake = tmp_path / "corrupt.pdf"
    fake.write_bytes(b"this is not a PDF at all")

    result = await SpecAnalyzerBlock().process({"file_path": fake})

    assert result["status"] == "error"
    assert result["error"].startswith("PDF extraction failed:")


async def test_execute_carries_the_payload_process_computed(tmp_path):
    pdf = _write_spec_pdf(tmp_path / "spec.pdf", [SPEC_LINES])

    envelope = await SpecAnalyzerBlock().execute({"file_path": pdf})

    assert envelope["block"] == "spec_analyzer"
    assert envelope["status"] == "success"
    payload = envelope["result"]
    assert payload["status"] == "success"
    assert ("standard", "ASTM A615-22") in {
        (g["kind"], g["value"]) for g in payload["facts"]
    }


async def test_execute_reports_error_when_process_refused():
    """The base envelope must not launder a refusal into a success."""
    envelope = await SpecAnalyzerBlock().execute({})

    assert envelope["status"] == "error"
    assert envelope["confidence"] == 0.0
    assert envelope["result"]["error"] == (
        "Provide the text of a specification, or a PDF as file_path from the program"
    )


# ── a request names no file ──────────────────────────────────────────────────


async def test_a_path_in_the_input_is_refused_whether_or_not_the_file_is_there(tmp_path):
    """The input may be what a request sent. Through the API both places are: tests/core/test_places_are_the_programs.py."""
    pdf = _write_spec_pdf(tmp_path / "of_another_customer.pdf", [SPEC_LINES])
    answers = []
    for path in (str(pdf), str(tmp_path / "none.pdf")):
        envelope = await SpecAnalyzerBlock().execute({"file_path": path}, {})
        assert envelope["status"] == "error" and "facts" not in envelope["result"]
        answers.append(envelope["result"]["error"])
    assert answers[0] == answers[1] and "the program's to say" in answers[0]  # nor does the answer tell that a file is there


async def test_a_path_as_the_text_is_read_as_a_text_and_opens_nothing(tmp_path):
    pdf = _write_spec_pdf(tmp_path / "spec.pdf", [SPEC_LINES])
    result = await SpecAnalyzerBlock().process(str(pdf))
    assert result.get("page_count", 0) == 0 and "ACI 318" not in {f["value"] for f in result.get("facts", [])}


async def test_a_sentence_over_a_page_break_keeps_its_not(tmp_path):
    pdf = _write_spec_pdf(tmp_path / "break.pdf", [["Cover shall be 50 mm.", "Reinforcing bars shall not be"], ["Grade 40.", "Concrete strength is not less than"], ["30 MPa."]])
    facts = {f["raw"]: f for f in (await SpecAnalyzerBlock().process({"file_path": pdf}))["facts"]}
    assert facts["Grade 40"]["sentence"] == "Reinforcing bars shall not be Grade 40." and facts["Grade 40"]["page"] == 2
    assert facts["30 MPa"]["sentence"] == "Concrete strength is not less than 30 MPa." and facts["30 MPa"]["words_that_decide"] == ["not less than"]


@pytest.mark.parametrize("block", ["spec_analyzer", "construction_v2"])
@pytest.mark.parametrize("text", ["Advance 5,000 USD /18,750 SAR.", "Advance 5,000 USD / 18,750 SAR.", "Advance 5,000 USD/18,750 SAR.", "Advance USD 5,000 /SAR 18,750."])
def test_a_sum_in_two_currencies_with_a_stroke_keeps_both(block, text):
    import asyncio

    from app.blocks import get_block

    facts = asyncio.run(get_block(block)().process({"text": text}, {}))["facts"]
    assert [(f["value"], f["currency"]) for f in facts] == [(5000, "USD"), (18750, "SAR")]


@pytest.mark.parametrize("block", ["spec_analyzer", "construction_v2"])
@pytest.mark.parametrize(("text", "figures", "codes"), [
    ("The bond is 1.5 million USD net/5.625 million SAR net.", [(1500000, "USD"), (5625000, "SAR")], []),
    ("Fee 5,000 USD (net) /18,750 SAR.", [(5000, "USD"), (18750, "SAR")], []),
    ("Clear cover 50 mm max/25 mm min.", [(50, "mm"), (25, "mm")], []),
    ("Range +50 \u00b0C /-10 \u00b0C.", [(50, "\u00b0C"), (-10, "\u00b0C")], []),
    ("Range 50 \u00b0C max/-10 \u00b0C min.", [(50, "\u00b0C"), (-10, "\u00b0C")], []),
    ("See A/101 and INV/2024 USD 500.", [(500, "USD")], ["A/101", "INV/2024"]),
    ("Drawing A/101 no changes.", [], ["A/101"]),
    ("Supply 400 V 3 ph/50 Hz.", [(400, "V"), (3, None), (50, "Hz")], []),
    ("Width 1800 mm max/2000 mm min.", [(1800, "mm"), (2000, "mm")], []),
])
def test_a_figure_behind_a_stroke_is_read_by_its_own_unit_and_a_code_stays_a_code(block, text, figures, codes):
    import asyncio

    from app.blocks import get_block

    facts = asyncio.run(get_block(block)().process({"text": text}, {}))["facts"]
    assert [(f["value"], f["currency"] or f["unit"]) for f in facts if f["kind"] != "code"] == figures
    assert [f["raw"] for f in facts if f["kind"] == "code"] == codes


@pytest.mark.parametrize("block", ["spec_analyzer", "construction_v2"])
@pytest.mark.parametrize(("text", "sure", "told"), [
    ("Clear cover 50 mm max./25 mm min.", [50], ["25"]),
    ("Supply 400 V, 3 ph/50 Hz.", [400, 3], ["50"]),
    ("Fee 900 USD (excl. VAT)/3375 SAR (excl. VAT).", [900], ["3375"]),
    ("Budget/2024 SAR and Actual/2025 SAR are shown.", [], ["2024", "2025"]),
    ("Work of 40 hours in Mar/2027 days lost.", [40], ["2027"]),
    ("Letter Eng/552 days are counted from receipt.", [], ["552"]),
])
def test_a_measured_figure_behind_a_stroke_that_can_be_a_code_is_told_and_not_given(block, text, sure, told):
    import asyncio

    from app.blocks import get_block

    r = asyncio.run(get_block(block)().process({"text": text}, {}))
    assert [f["value"] for f in r["facts"] if f["kind"] != "code"] == sure
    assert len(r["not_read"]) == len(told)
    assert all(n in row["raw"] for n, row in zip(told, r["not_read"]))


def test_no_number_behind_a_stroke_is_lost_or_made_up():
    import itertools

    from block_registry.spec_analyzer.block import run

    second = [("7", [7]), ("-7", [-7]), ("25-30", [25, 30]), ("10 to 15", [10, 15]), ("-10 to -5", [-10, -5]), ("300x300", [300, 300]), ("3 375", [3375]), ("3,375.50", [3375.5])]
    between = ["", " ", " max", " max.", " (net)", " (excl. VAT)", " net of tax", " to the outer face of the wall"]
    for word, stroke, (written, values), unit in itertools.product(between, ("/", "/ "), second, ("mm", "\u00b0C", "SAR")):
        text = f"Value 50 mm{word}{stroke}{written} {unit} min."
        r = run(input=text)
        sure = [f["value"] for f in r["facts"] if f["kind"] != "code" and f["value"] is not None]
        told = [n for row in r["not_read"] for n in row.get("may_be") or []]
        assert sorted(sure + told) == sorted([50, *values]), text
