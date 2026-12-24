"""spec_analyzer: a text of spaces and a PDF without text are refused, never answered as a spec that asks for nothing."""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

import fitz
import pytest

from app.blocks.spec_analyzer import SpecAnalyzerBlock

ROOT = Path(__file__).resolve().parents[2]


class _Ocr:
    """Stands in for the OCR block, which needs the Tesseract program."""

    def __init__(self, answer):
        self.answer = answer

    async def process(self, _given, _params=None):
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


def _scan(path, pages):
    """A PDF whose pages hold a drawn box and no text, as a scan does."""
    doc = fitz.open()
    for _ in range(pages):
        doc.new_page().draw_rect(fitz.Rect(50, 50, 200, 200), fill=(0.5, 0.5, 0.5))
    doc.save(str(path))
    doc.close()
    return path


def _ask(given, params=None, ocr=None):
    block = SpecAnalyzerBlock()
    if ocr is not None:
        block.wire("ocr", _Ocr(ocr))
    return asyncio.run(block.process(given, params or {}))


@pytest.mark.parametrize("given", ["   ", "\n\t ", {"text": "   "}, {"input": " \n"}, {}, None, 5, {"text": 5}, {"text": ["C30"]},
                                   {"file_path": "  "}, {"file_path": 7}])
def test_no_text_is_refused_with_a_reason(given):
    out = _ask(given)
    assert out["status"] == "error" and out["error"].strip()
    assert "facts" not in out


@pytest.mark.parametrize("pages", [1, 3])
def test_a_pdf_without_text_says_so_when_no_ocr_is_connected(tmp_path, pages):
    out = _ask({"file_path": _scan(tmp_path / "scan.pdf", pages)})
    assert out["status"] == "error" and out["page_count"] == pages
    assert "gives no text" in out["error"] and f"{pages} page(s)" in out["error"] and "no OCR block is connected" in out["error"]


@pytest.mark.parametrize("answer,said", [
    ({"text": "  "}, "OCR read nothing either"), ({"status": "error", "error": "engine missing"}, "OCR failed: engine missing"),
    (RuntimeError("out of memory"), "OCR failed: out of memory"),
])
def test_a_pdf_that_ocr_cannot_read_either_says_why(tmp_path, answer, said):
    out = _ask({"file_path": _scan(tmp_path / "scan.pdf", 1)}, ocr=answer)
    assert out["status"] == "error" and said in out["error"]


@pytest.mark.parametrize("text,grade,mpa", [("Slabs shall be Grade C40 concrete.", "C40", 40), ("Blinding of class C20 only.", "C20", 20)])
def test_a_scan_that_ocr_reads_is_analysed(tmp_path, text, grade, mpa):
    out = _ask({"file_path": _scan(tmp_path / "scan.pdf", 1)}, ocr={"text": text, "pages": 1})
    assert out["status"] == "success"
    (found,) = [g for g in out["facts"] if g["kind"] == "grade"]
    assert (found["value"], found["resolved"]["fck_mpa"]) == (grade, mpa)


@pytest.mark.parametrize("most", [0, -1, "many", True])
def test_a_wrong_page_limit_is_refused_and_not_taken_for_an_empty_file(tmp_path, most):
    out = _ask({"file_path": _scan(tmp_path / "scan.pdf", 1)}, {"max_pages": most})
    assert out["status"] == "error" and "max_pages" in out["error"]


@pytest.mark.parametrize("text,standards", [("Paint applied as 2 coats, mixed as 3 parts.", []), ("Design to AS 3600 and AS 1170.4.", ["AS 3600", "AS 1170.4"])])
def test_the_word_as_is_no_australian_standard(text, standards):
    assert [s["reference"] for s in _ask({"text": text})["standards_referenced"]] == standards


@pytest.mark.parametrize("name", ["app/blocks/spec_analyzer.py"] + ["block_registry/spec_analyzer/kspecread/" + part for part in (
    "__init__.py", "codes.py", "deciding.py", "facts.py", "figures.py", "grades.py", "numbers.py", "onecall.py", "sentences.py", "spec.py", "units.py")])
def test_the_construction_kit_carries_the_same_code(name):
    assert (ROOT / "block_store/kits/construction/bundle" / name).read_bytes() == (ROOT / name).read_bytes()


def _long(path, pages):
    doc = fitz.open()
    for n in range(1, pages + 1):
        said = "Rebar to ASTM A615 Grade 60." if n == pages else "Concrete to ASTM C150 for all works of this section."
        doc.new_page().insert_text((50, 60), f"{said} Page {n} of the specification, with words enough for a text layer.")
    doc.save(path)
    doc.close()
    return path


def test_pages_that_were_not_read_are_told(tmp_path):
    """A specification of 120 pages was read to page 100 and answered as one of 100 pages."""
    path = _long(tmp_path / "long.pdf", 120)
    part, whole = _ask({"file_path": path}), _ask({"file_path": path}, {"max_pages": 120})
    assert (part["page_count"], part["pages_in_file"]) == (100, 120) and "first 100 of 120" in part["note"]
    assert "ASTM A615" not in {s["reference"] for s in part["standards_referenced"]}
    assert whole["page_count"] == 120 and "note" not in whole and "ASTM A615" in {s["reference"] for s in whole["standards_referenced"]}


@pytest.mark.parametrize("part", [0.3, 0.6, 0.9])
def test_a_pdf_cut_short_is_refused(tmp_path, part):
    path = _long(tmp_path / "cut.pdf", 40)
    data = path.read_bytes()
    path.write_bytes(data[: int(len(data) * part)])
    out = _ask({"file_path": path})
    assert out["status"] == "error" and ("cut short" in out["error"] or "Failed to open" in out["error"])


def test_what_ocr_reads_of_several_pages_has_no_page_that_nobody_knows(tmp_path):
    (fact,) = _ask({"file_path": _scan(tmp_path / "scan.pdf", 2)}, ocr={"text": "Slabs shall be 200 mm."})["facts"]
    assert fact["page"] is None
    (fact,) = _ask({"file_path": _scan(tmp_path / "scan.pdf", 2)}, ocr={"text": "Slabs.\fSlabs shall be 200 mm."})["facts"]
    assert fact["page"] == 2


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    shutil.copytree(ROOT / "block_registry/spec_analyzer", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "Slabs shall be of concrete C40/50.")
    doc.save(tmp_path / "a.pdf")
    code = ("import sys; sys.path.insert(0, 'part'); from pathlib import Path; from block import run\n"
            "for given in ({'input': 'No B500B bars'}, {'file_path': Path('a.pdf')}):\n    print(run(**given)['facts'][0]['value'])\n"
            "print(run(input=' ')['status'], run(file_path=Path('none.pdf'))['status'], run(file_path='a.pdf')['status'], run(input={'file_path': 'a.pdf'})['status'])")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["B500B", "C40/50", "error", "error", "success", "error"]
