"""document_writer: one form, three files. Each file is opened again and read, and compared with what was put in."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import math
from pathlib import Path

import openpyxl
import pytest

from app.core.document_files import _pieces, column_widths, is_rtl, read, shown

ROOT = Path(__file__).resolve().parents[2]
LONG = "Late by two hours because the road to the site was closed, and the driver took the long way round. "
CONTENT = [
    {"type": "heading", "text": "Deliveries", "level": 2},
    {"type": "paragraph", "text": "All of March."},
    {"type": "bullets", "items": ["Rebar B500", "Ready mix"]},
    {"type": "figures", "items": [{"name": "Concrete", "value": 128.5, "unit": "m3", "source": "delivery notes 14-31"}]},
    {"type": "table", "title": "Loads", "headers": ["No", "Item", "Quantity"], "rows": [[1, "=1+1", 12.5], [2, "Ready mix", None]], "source": "note 7"},
]
ARABIC = [
    {"type": "paragraph", "text": "تم صب بلاطة الدور 2 بكمية 128.5 وفق البند A-12"},
    {"type": "table", "headers": ["رقم", "البند", "الكمية"], "rows": [[1, "خرسانة جاهزة", 12.5]]},
]


def run(**fields):
    spec = importlib.util.spec_from_file_location("adapter_document_writer", ROOT / "block_registry" / "document_writer" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run(**fields)


def file_of(form, content=CONTENT, title="Site report", **more):
    answer = run(input={"title": title, "content": content, "format": form, **more})
    [file] = answer["files"]
    raw = base64.b64decode(file["content_base64"])
    assert file["size"] == len(raw) and file["sha256"] == hashlib.sha256(raw).hexdigest() and file["file_name"].endswith(f".{form}")
    return raw, answer


# -- Excel ------------------------------------------------------------------------------------------------------------------------

def test_excel_keeps_numbers_numbers_and_text_text():
    raw, _ = file_of("xlsx")
    book = openpyxl.load_workbook(io.BytesIO(raw))
    assert book.sheetnames == ["Site report", "Loads"]
    assert [[c.value for c in row] for row in book["Loads"].iter_rows()] == [["No", "Item", "Quantity"], [1, "=1+1", 12.5], [2, "Ready mix", None]]
    assert book["Loads"]["B2"].data_type == "s"  # the text "=1+1", not 2
    assert book["Loads"].freeze_panes == "A2" and book["Loads"]["B3"].alignment.wrap_text
    first = [[c.value for c in row] for row in book["Site report"].iter_rows()]
    assert ["Concrete", 128.5, "m3", "delivery notes 14-31"] in first and ["Loads \u2192 Loads", None, None, "note 7"] in first


def test_excel_loses_no_digit_and_refuses_a_text_too_long_for_a_cell():
    raw, _ = file_of("xlsx", [{"type": "table", "rows": [[1234567890123456789, 123456789012345]]}])
    assert [c.value for c in openpyxl.load_workbook(io.BytesIO(raw))["Table 1"][1]] == ["1234567890123456789", 123456789012345]
    with pytest.raises(RuntimeError, match="40000 characters does not fit in a cell"):
        file_of("xlsx", [{"type": "paragraph", "text": "x" * 40000}])


def test_excel_sheets_have_names_of_their_own():
    table = {"type": "table", "title": "Loads: a very long title that no sheet can hold [2026]", "rows": [[1]]}
    raw, _ = file_of("xlsx", [table, table])
    names = openpyxl.load_workbook(io.BytesIO(raw)).sheetnames[1:]
    assert len(set(names)) == 2 and all(len(name) <= 31 for name in names)


# -- Word -------------------------------------------------------------------------------------------------------------------------

def test_word_holds_every_part_in_order():
    docx = pytest.importorskip("docx")
    raw, _ = file_of("docx")
    doc = docx.Document(io.BytesIO(raw))
    assert [(p.style.name, p.text) for p in doc.paragraphs if p.text] == [
        ("Title", "Site report"), ("Heading 2", "Deliveries"), ("Normal", "All of March."), ("List Bullet", "Rebar B500"), ("List Bullet", "Ready mix"),
        ("List Bullet", "Concrete: 128.5 m3 [delivery notes 14-31]"), ("Normal", "Loads"), ("Normal", "[note 7]")]
    assert [[c.text for c in row.cells] for row in doc.tables[0].rows] == [["No", "Item", "Quantity"], ["1", "=1+1", "12.5"], ["2", "Ready mix", ""]]
    assert "w:tblHeader" in doc.tables[0].rows[0]._tr.xml and doc.core_properties.author == ""


def test_word_runs_from_the_right_where_the_text_does():
    docx = pytest.importorskip("docx")
    raw, answer = file_of("docx", ARABIC, title="تقرير الموقع")
    doc = docx.Document(io.BytesIO(raw))
    line = doc.paragraphs[1]
    assert answer["direction"] == "rtl" and "<w:bidi/>" in line._p.xml and "w:bidiVisual" in doc.tables[0]._tbl.xml
    assert line.text == ARABIC[0]["text"] and [r.text for r in line.runs if not r.font.rtl] == ["2", "128.5", "A-12"]


# -- PDF --------------------------------------------------------------------------------------------------------------------------

@pytest.fixture
def fitz():
    return pytest.importorskip("fitz")


def _letters(text):
    """Without the shapes joined letters have in a font."""
    import unicodedata
    return unicodedata.normalize("NFKC", text)


def test_pdf_wraps_what_is_long_and_goes_on_over_the_page_with_its_headers(fitz):
    rows = [[n, f"load {n}", LONG if n % 5 == 0 else None, n / 2] for n in range(1, 81)]
    raw, _ = file_of("pdf", [{"type": "table", "headers": ["No", "Item", "Remark", "Quantity"], "rows": rows}, {"type": "paragraph", "text": "The end."}])
    pdf = fitz.open("pdf", raw)
    pages = [page.get_text() for page in pdf]
    assert pdf.page_count > 1 and all("Remark" in page for page in pages[:-1]) and f"1 / {pdf.page_count}" in pages[0]
    words = " ".join(" ".join(pages).split())
    assert all(f"load {n} " in words for n in range(1, 81)) and words.count("Late by two hours") == 16 and "The end." in words
    for page in pdf:
        assert all(50 <= x0 and x1 <= page.rect.width - 49 for x0, _, x1, *_ in page.get_text("words") if x1 - x0 > 0)


def test_pdf_goes_across_for_many_columns_and_refuses_too_many(fitz):
    raw, _ = file_of("pdf", [{"type": "table", "headers": [f"Column{n}" for n in range(12)], "rows": [list(range(12))]}])
    page = fitz.open("pdf", raw)[0]
    assert page.rect.width > page.rect.height and "Column11" in page.get_text()
    with pytest.raises(RuntimeError, match="30 columns does not fit a page, which holds 24: ask for xlsx"):
        file_of("pdf", [{"type": "table", "rows": [list(range(30))]}])


def test_pdf_breaks_a_word_that_is_wider_than_the_page_and_a_row_taller_than_it(fitz):
    raw, _ = file_of("pdf", [{"type": "paragraph", "text": "x" * 400 + "END"}, {"type": "table", "rows": [["a", LONG * 80 + "LAST"]]}])
    pdf = fitz.open("pdf", raw)
    text = "".join(page.get_text() for page in pdf)
    assert text.count("x") == 400 and "END" in text and "LAST" in text and pdf.page_count > 1
    assert " ".join("".join(page.get_text() for page in pdf).split()).count("Late by two") == 80


def test_pdf_shows_arabic_joined_and_from_the_right(fitz):
    raw, _ = file_of("pdf", ARABIC, title="تقرير الموقع")
    pdf = fitz.open("pdf", raw)
    page = pdf[0]
    assert any("Arabic" in font[3] for font in pdf.get_page_fonts(0))  # the font is in the file
    shapes = page.get_text()
    assert any("\ufe70" <= c <= "\ufeff" for c in shapes)  # letters in their joined shapes, not one by one
    assert "تقرير" in _letters(shapes)
    # the title begins at the right margin; the first column stands right of the last one
    spans = {span["text"].strip(): span["bbox"] for block in page.get_text("dict")["blocks"] for line in block["lines"] for span in line["spans"]}
    assert max(box[2] for box in spans.values()) > page.rect.width - 60
    assert spans["12.5"][0] < spans["1"][0]


# -- the form ---------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("fields, why", [
    ({}, "format must be one of"),
    ({"format": "odt", "title": "t", "content": CONTENT}, "format must be one of docx, xlsx, pdf"),
    ({"format": "pdf", "content": CONTENT}, "title must be text"),
    ({"format": "pdf", "title": "t", "content": []}, "not empty"),
    ({"format": "pdf", "title": "t", "content": [{"type": "paragraph", "text": "  "}]}, r"content\[0\].text must be text that is not empty"),
    ({"format": "pdf", "title": "t", "content": [{"type": "chart"}]}, "one of heading, paragraph, bullets, table, figures"),
    ({"format": "pdf", "title": "t", "content": [{"type": "table", "rows": [[1, 2]], "colour": "red"}]}, "a table has no field 'colour'"),
    ({"format": "pdf", "title": "t", "content": [{"type": "table", "headers": ["a"], "rows": [[1, 2]]}]}, r"rows\[0\] has 2 cells and the table 1 columns"),
    ({"format": "pdf", "title": "t", "content": [{"type": "table", "rows": [[math.nan]]}]}, r"rows\[0\]\[0\] is not a number"),
    ({"format": "pdf", "title": "t", "content": [{"type": "figures", "items": [{"name": "Cost", "value": 5}]}]}, "'Cost' has no source"),
    ({"format": "pdf", "title": "t", "content": CONTENT, "footer": "x"}, "no field 'footer'"),
    ({"format": {"a": 1}, "title": "t", "content": CONTENT}, "format must be one of"),
    ({"format": "pdf", "title": "t", "content": [{"type": ["table"]}]}, r"content\[0\] must be an object whose type"),
])
def test_what_is_not_a_document_is_refused_by_name(fields, why):
    with pytest.raises(RuntimeError, match=why):
        run(input=fields)


def test_several_files_at_once_and_what_was_left_empty_is_said():
    answer = run(input={"title": "A/B: تقرير", "format": ["xlsx", "pdf"], "content": [{"type": "table", "headers": ["a", "b"], "rows": [[1], [1, 2]]},
                                                                                       {"type": "paragraph", "text": "bell\x07"}]})
    assert [f["file_name"] for f in answer["files"]] == ["A-B-تقرير.xlsx", "A-B-تقرير.pdf"]
    assert "1 rows have fewer cells" in answer["notes"][0] and "(rows 0)" in answer["notes"][0] and "1 control characters" in answer["notes"][1]


def test_what_the_program_says_is_not_the_requests_to_change():
    with pytest.raises(RuntimeError, match="format is said beside the input"):
        run(format="pdf", input={"title": "t", "content": CONTENT, "format": "xlsx"})
    assert run(format="xlsx", input={"title": "t", "content": CONTENT})["files"][0]["format"] == "xlsx"


def test_widths_by_hand():
    # letters 0.56 each, 10 percent spare and 1 for the edges: "aaaa" needs 4 * 0.56 * 1.1 + 1 = 3.464, "a" the least, 3
    table = read("t", [{"type": "table", "rows": [["aaaa", "a"]]}])["parts"][0]
    assert column_widths(table, 50) == pytest.approx([3.464, 3.0])
    # a long text beside short ones takes what they leave: 50 - 3.464
    table = read("t", [{"type": "table", "rows": [["aaaa", "a " * 200]]}])["parts"][0]
    assert column_widths(table, 50) == pytest.approx([3.464, 46.536])
    assert sum(column_widths(read("t", [{"type": "table", "rows": [["a" * 90, "b" * 45]]}])["parts"][0], 50)) == pytest.approx(50)


def test_figures_and_directions_as_text():
    assert [shown(v) for v in (1e-7, 1234567.25, 10**20, True, None)] == ["0.0000001", "1234567.25", "1" + "0" * 20, "True", ""]
    assert is_rtl("12 تقرير A") and not is_rtl("A تقرير") and is_rtl("12", True)
    assert _pieces("بند A-12 جديد", True) == [("بند ", True), ("A-12", False), (" جديد", True)]
