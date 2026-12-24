"""finance_import: files, and one batch taken in once."""

from __future__ import annotations

import asyncio
import csv

import pytest

from app.blocks.finance_import import FinanceImportBlock


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    """What an earlier run took in is not in the way of this one."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def _run(block, **data):
    return asyncio.run(block.process(dict(data), params={}))


GL_ROW = {
    "line_id": "L1",
    "legal_entity": "LE1",
    "gl_account": "4000",
    "net_amount": "10.00",
    "currency_code": "USD",
    "posting_date": "2026-01-15",
}


# -- finance_import file + idempotency -------------------------------------


def test_parse_csv_file_and_normalize(tmp_path):
    block = FinanceImportBlock(config={"files_dir": str(tmp_path)})
    csv_file = tmp_path / "gl.csv"
    with csv_file.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow(["line_id", "legal_entity", "gl_account", "net_amount", "currency_code", "posting_date"])
        writer.writerow(["L1", "LE1", "4000", "123.45", "USD", "2026-01-15"])
    out = _run(block, operation="parse_file", file_path=str(csv_file), source_type="gl")
    assert out["status"] == "success"
    assert out["accepted"][0]["record_id"] == "L1"


def test_parse_file_missing_or_bad_extension(tmp_path):
    block = FinanceImportBlock(config={"files_dir": str(tmp_path)})
    missing = _run(block, operation="parse_file", file_path=str(tmp_path / "nope.csv"), source_type="gl")
    assert missing["status"] == "validation_error"
    assert "file not found" in missing["error"].lower()

    txt = tmp_path / "data.txt"
    txt.write_text("x")
    bad_ext = _run(block, operation="parse_file", file_path=str(txt), source_type="gl")
    assert bad_ext["status"] == "validation_error"
    assert "unsupported file type" in bad_ext["error"]


def test_ingest_is_idempotent_per_batch_and_record():
    block = FinanceImportBlock()
    rows = [GL_ROW, {**GL_ROW, "line_id": "L2", "net_amount": "20.00"}]
    first = _run(block, operation="ingest", rows=rows, source_type="gl")
    assert first["accepted"] == 2
    assert first["duplicates"] == 0
    assert first["already_ingested"] is False

    same_batch = _run(block, operation="ingest", rows=rows, source_type="gl")
    assert same_batch["already_ingested"] is True
    assert same_batch["accepted"] == 0
    assert same_batch["duplicates"] == 2

    overlap = _run(
        block,
        operation="ingest",
        rows=[GL_ROW, {**GL_ROW, "line_id": "L3", "net_amount": "30.00"}],
        source_type="gl",
    )
    assert overlap["accepted"] == 1
    assert overlap["duplicates"] == 1


def test_ingest_reset_clears_the_ledger():
    block = FinanceImportBlock()
    _run(block, operation="ingest", rows=[GL_ROW], source_type="gl")
    _run(block, operation="reset_ingest")
    again = _run(block, operation="ingest", rows=[GL_ROW], source_type="gl")
    assert again["already_ingested"] is False
    assert again["accepted"] == 1
