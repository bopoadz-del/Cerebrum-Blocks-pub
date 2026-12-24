"""The upload route that reads documents, without the block ``document_engine``.

CI names this file by its path, so it keeps the name of the block that was taken out. ``/ingest`` and ``/ingest-via-block`` read
a PDF, a Word and an Excel file by the ``pdf`` block and judge nothing in them.
"""

import io
import secrets
import sys
from pathlib import Path

import pytest
import yaml
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.routers.upload as upload
from app.blocks import get_block

ROOT = Path(__file__).resolve().parents[2]
PATHS = ("/ingest", "/ingest-via-block")
JUDGED = {"requirements", "constraints", "risks", "schedule_targets", "equipment_specs", "glossary", "downstream", "wbs_mapping"}


def _pdf(*pages):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for words in pages:
        page = doc.new_page()
        for at, line in enumerate(words):
            page.insert_text((60, 60 + 14 * at), line)
    return doc.tobytes()


def _docx():
    docx = pytest.importorskip("docx")
    paper, out = docx.Document(), io.BytesIO()
    paper.add_paragraph("before the table")
    table = paper.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Pump", "AED 900"
    paper.add_paragraph("after the table")
    paper.save(out)
    return out.getvalue()


def _xlsx(formula=False):
    openpyxl = pytest.importorskip("openpyxl")
    book, out = openpyxl.Workbook(), io.BytesIO()
    book.active.title = "Bill"
    book.active.append(["Item", "Qty", "Amount"])
    book.active.append(["Raft", 12, 125000])
    book.active["C2"].number_format = '"SAR" #,##0'
    if formula:
        book.active["C3"] = "=C2*2"
    book.save(out)
    return out.getvalue()


@pytest.fixture
def ask(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload, "DATA_DIR", str(tmp_path))
    app = FastAPI()
    app.include_router(upload.router)
    client = TestClient(app, headers={"Authorization": "Bearer cb_dev_key"})

    def post(path, query="", **files):
        answer = client.post(path + query, files={kind: (name, content) for kind, (name, content) in files.items()})
        assert list(tmp_path.glob("*_*.*")) == [], "the uploaded copy stayed"
        return answer

    return post


PAGE = [f"Line {n}: the raft is poured in one go and cured for seven days." for n in range(1, 8)]


@pytest.mark.parametrize("path", PATHS)
def test_a_pdf_a_word_and_an_excel_file_are_read_whole_and_nothing_is_judged(ask, path):
    answer = ask(path, pdf=("notes.pdf", _pdf(PAGE)), docx=("letter.docx", _docx()), xlsx=("bill.xlsx", _xlsx()))
    assert answer.status_code == 200, answer.text
    said = answer.json()
    assert (said["status"], said["documents_parsed"], said["platform_blocks_used"]) == ("success", 3, ["pdf"])
    out = said["output"]
    notes, letter, bill = out["documents"]
    assert [d["filename"] for d in out["documents"]] == ["notes.pdf", "letter.docx", "bill.xlsx"]
    assert all(line in notes["text"] for line in PAGE) and notes["pages"] == 1
    assert "before the table\nPump\tAED 900\nafter the table" in letter["text"]
    assert "Item\tQty\tAmount\nRaft\t12\tSAR 125000" in bill["text"]
    assert out["complete"] is True and out["parse_warnings"] == []
    assert all(d["text"] in out["raw_text"] for d in out["documents"]) and out["raw_text_total_chars"] == len(out["raw_text"])
    assert not JUDGED & (set(said) | set(out)) and not [key for key in said if key.endswith("_count")]


def test_what_a_file_leaves_out_is_said(ask):
    out = ask("/ingest", xlsx=("bill.xlsx", _xlsx(formula=True))).json()["output"]
    assert out["complete"] is False and "bill.xlsx" in out["parse_warnings"][0] and "C3" in out["parse_warnings"][0]


def test_yaml_holds_the_same(ask):
    files = {"xlsx": ("bill.xlsx", _xlsx())}
    answer = ask("/ingest", "?output_format=yaml", **files)
    assert answer.headers["X-Documents-Parsed"] == "1"
    assert yaml.safe_load(answer.text) == ask("/ingest", **files).json()["output"]


@pytest.mark.parametrize("path", PATHS)
def test_what_is_no_document_is_refused_by_its_name(ask, path):
    assert ask(path).status_code == 400
    assert ask(path, pdf=("a.exe", b"MZ")).status_code == 400
    for name, content in (("plan.pdf", b"password: not a pdf"), ("old.xls", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"0" * 64), ("cut.xlsx", _xlsx()[:900])):
        answer = ask(path, pdf=(name, content))
        assert answer.status_code == 422 and name in answer.json()["detail"], answer.text


def test_the_old_block_is_gone_and_the_shadow_it_cast_too():
    """Its package once put ``app/blocks`` on ``sys.path``, where ``secrets.py`` hid the module of that name."""
    assert get_block("document_engine") is None and not (ROOT / "block_registry" / "document_engine").exists()
    folder = (ROOT / "app" / "blocks").resolve()
    assert not [p for p in sys.path if p and Path(p).resolve() == folder]
    assert hasattr(secrets, "token_hex") and Path(secrets.__file__).resolve() != folder / "secrets.py"
