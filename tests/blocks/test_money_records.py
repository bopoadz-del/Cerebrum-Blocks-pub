"""money_records through its adapter's run(). Every expected figure was worked out by hand; the comments show how."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delenv("LOCAL_DRIVE_ROOT", raising=False)
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    (tmp_path / "data").mkdir()
    return tmp_path / "data"


def adapter():
    spec = importlib.util.spec_from_file_location("adapter_money_records", ROOT / "block_registry" / "money_records" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(operation, /, tenant="t1", **fields):
    return adapter().run(input={"operation": operation, **fields}, **({"tenant_id": tenant} if tenant else {}))


def refused(operation, /, tenant="t1", **fields):
    with pytest.raises(RuntimeError) as why:
        run(operation, tenant=tenant, **fields)
    return str(why.value)


LEDGER = """Line,Voucher,Posting Date,Company,Account,Curr,Debit,Credit,Text
L1,V1,2026-07-03,E1,4000,AED,"1,250.50",,Steel
L2,V1,2026-07-03,E1,2000,AED,,"1,250.50",Payable
L3,V2,2026-07-09,E1,4100,AED,300,,Fuel
L4,V2,2026-07-09,E1,2000,AED,,290,Payable
L5,V3,31/07/2026,E1,4100,AED,75,,Bad date
,,,,,,,,
"L6",V3,2026-07-31,E1,4200,AED,,,"two
lines, no figure"
L7,V4,2026-08-01,E2,4000,KWD,10.125,,Dinars
"""
MAP = {"Line": "record_id", "Voucher": "journal", "Posting Date": "date", "Company": "entity_id", "Account": "account_id", "Curr": "currency", "Text": "description"}


def ledger(folder, text=LEDGER, name="ledger.csv"):
    (folder / name).write_text(text, encoding="utf-8")
    return {"source": "ERP", "kind": "ledger", "file_path": name, "field_map": MAP}


def test_a_ledger_with_empty_debit_and_credit_cells(folder):
    took = run("take", **ledger(folder))
    assert (took["rows"], took["taken"], took["complete"]) == (7, 5, False)
    # AED: 1250.50 - 1250.50 + 300 - 290 = 10.00; KWD has three decimals
    assert took["totals"] == [{"of": "amount", "currency": "AED", "records": 4, "total": "10.00"},
                              {"of": "amount", "currency": "KWD", "records": 1, "total": "10.125"}]
    bad_date, no_figure = took["refused"]["shown"]
    assert bad_date["row"] == 6 and "date_order" in bad_date["reasons"][0] and bad_date["cells"]["Posting Date"] == "31/07/2026"
    assert no_figure["row"] == 8 and no_figure["reasons"] == ["no amount, debit or credit is said"]  # line 7 of the file is blank
    traced = run("trace", ref="batch-1:row:2")
    assert traced["row"]["cells"]["Debit"] == "1,250.50" and traced["record"]["amount"] == "1250.50" and traced["record"]["period"] == "2026-07"
    assert traced["batch"]["file"] == "ledger.csv"
    # the KWD row stands after a cell of two lines: line 10 of the file
    assert run("records", where={"currency": "kwd"})["records"][0]["ref"] == "batch-1:row:10"


def test_the_columns_are_the_callers_and_a_name_of_the_block_is_only_a_hint(folder):
    seen = run("columns", tenant=None, file_path=ledger(folder)["file_path"])
    of = {c["column"]: c for c in seen["columns"]}
    assert of["Voucher"]["might_be"] == "journal" and "field" not in of["Voucher"]
    assert of["Debit"]["field"] == "debit" and (of["Debit"]["filled"], of["Debit"]["empty"]) == (4, 3)
    rows = [{"Net": "5.00", "Value": "9.00", "currency": "AED"}]
    assert "no amount, debit or credit" in refused("take", source="s", kind="k", rows=rows)  # neither is taken by its name
    assert "two columns are said to be amount: Net and Value" in refused("take", source="s", kind="k", rows=rows, field_map={"Net": "amount", "Value": "amount"})
    took = run("take", source="s", kind="k", rows=rows, field_map={"Net": "amount"})
    assert took["totals"][0]["total"] == "5.00" and took["columns_not_used"] == [{"column": "Value", "might_be": "amount"}]
    assert "there is none" in refused("take", source="s", kind="k2", rows=rows, field_map={"Gross": "amount"})


def test_one_heading_over_two_columns(folder):
    (folder / "two.csv").write_text("Amount,Currency,Amount\n5,AED,7\n", encoding="utf-8")
    assert "no amount" in refused("take", source="s", kind="k", file_path="two.csv")
    took = run("take", source="s", kind="k", file_path="two.csv", field_map={"Amount [column 3]": "amount"})
    assert took["totals"][0]["total"] == "7.00" and "more than one column" in took["notes"][0]
    assert "both called amount" in refused("take", source="s", kind="k", rows=[{"Amount": 1, "amount": 2, "currency": "AED"}])


@pytest.mark.parametrize(("cell", "more", "amount"), [
    ("1,234.50", {}, "1234.50"), ("(1,234.50)", {}, "-1234.50"), ("1234.5-", {}, "-1234.50"), ("AED 12", {}, "12.00"), ("-0.00", {}, "0.00"),
    ("1.234,50", {"decimal_sign": ","}, "1234.50"), ("1 234,50", {"decimal_sign": ","}, "1234.50"), (0.1 + 0.2, {}, "0.30"),
    ("12,34,567.00", {}, "1234567.00"), ("3.5", {"scale": 1000}, "3500.00"),
])
def test_how_ledgers_write_an_amount(cell, more, amount):
    assert run("read", tenant=None, rows=[{"amount": cell, "currency": "AED"}], **more)["records"]["shown"][0]["amount"] == amount


@pytest.mark.parametrize("cell", ["1,5", "1.234,50", "USD 5", "5k", "5%", "10.005", "n/a", "#REF!", "1e5", True, float("nan"), "9" * 19, ["5"], "((5))", "-5-"])
def test_an_amount_that_is_not_certain_is_refused_by_its_row(cell):
    read = run("read", tenant=None, rows=[{"amount": 1, "currency": "AED"}, {"amount": cell, "currency": "AED"}])
    assert (read["taken"], read["refused"]["shown"][0]["row"]) == (1, 2)


def test_a_date_in_figures_is_read_only_in_the_order_that_is_said():
    row = [{"amount": 1, "currency": "JPY", "date": "03/04/2026"}]
    assert "date_order" in refused("read", rows=row)
    assert run("read", rows=row, date_order="DMY")["records"]["shown"][0]["date"] == "2026-04-03"
    assert run("read", rows=row, date_order="MDY")["records"]["shown"][0]["period"] == "2026-03"
    assert "no month" in refused("read", rows=[{"amount": 1, "currency": "JPY", "period": "2026-13"}])
    assert "ISO 4217" in refused("read", rows=[{"amount": 1, "currency": "ABC"}])


def test_another_currency_only_with_its_rate_its_source_and_its_date():
    rows = [{"record_id": "a", "date": "2026-07-02", "entity_id": "E1", "amount": "100.00", "currency": "USD"},
            {"record_id": "b", "date": "2026-07-02", "entity_id": "E1", "amount": "10.00", "currency": "AED"},
            {"record_id": "c", "date": "2026-07-05", "entity_id": "E1", "amount": "33.33", "currency": "USD"}]
    call = {"source": "s", "kind": "cost", "rows": rows, "books_currency": "AED"}
    rate = {"from": "USD", "to": "AED", "rate": "3.6725", "source": "central bank, made up", "date": "2026-07-02"}
    took = run("take", **call, rates=[rate])
    assert took["taken"] == 2 and "no rate is stated for 2026-07-05" in took["refused"]["shown"][0]["reasons"][0]
    a = run("trace", ref="batch-1:row:1")["record"]
    # 100 x 3.6725 = 367.25; both amounts, the rate, its source and its day
    assert (a["amount"], a["currency"], a["books_amount"], a["books_currency"], a["rate"], a["rate_source"], a["rate_date"]) == (
        "100.00", "USD", "367.25", "AED", "3.6725", "central bank, made up", "2026-07-02")
    # the missing rate comes later: the batch is run again and nothing counts twice. 33.33 x 3.67 = 122.3211, half up 122.32
    again = run("rerun", batch_id="batch-1", rates=[rate, {**rate, "rate": 3.67, "date": "2026-07-05"}])
    assert again["complete"] and again["times"] == 2
    assert again["totals"][-1] == {"of": "books_amount", "currency": "AED", "records": 3, "total": "499.57"}  # 367.25 + 10.00 + 122.32
    for wrong in ("0", "-1", "nan"):
        assert "rate" in refused("take", **call, rates=[{**rate, "rate": wrong}])
    assert "source" in refused("take", **call, rates=[{k: v for k, v in rate.items() if k != "source"}])


def test_a_rate_in_the_row_needs_its_source_and_the_company_its_currency():
    row = {"entity_id": "E2", "amount": 100, "currency": "USD", "rate": "0.92"}
    call = {"entity_currencies": {"E2": "EUR"}}
    assert "without its rate_source and rate_date" in refused("read", rows=[row], **call)
    read = run("read", rows=[row], fill={"rate_source": "invoice 7", "rate_date": "2026-07-01"}, **call)
    assert read["records"]["shown"][0]["books_amount"] == "92.00"
    assert "E9" in refused("read", rows=[{**row, "entity_id": "E9"}], **call)
    assert "nothing was converted" in run("read", rows=[row])["notes"][0]


def test_the_same_record_counts_once(folder):
    call = ledger(folder)
    assert run("take", **call)["taken"] == 5
    twice = run("take", **call)
    assert twice["taken_already"] is True and twice["batch_id"] == "batch-1"
    more = run("take", **ledger(folder, LEDGER + "L8,V5,2026-08-02,E1,4000,AED,1,,New\n", "longer.csv"))
    assert (more["taken"], more["known_already"]["count"]) == (1, 5) and more["known_already"]["shown"][0] == {"row": 2, "of": "batch-1:row:2"}
    other = run("take", **ledger(folder, LEDGER.replace("300", "999").replace("Fuel", "Fuel corrected") + "L9,V6,2026-08-02,E1,4000,AED,2,,New\n", "changed.csv"))
    assert any("L3 is known as batch-1:row:4 and says something else there" in r["reasons"][0] for r in other["refused"]["shown"])
    assert run("records", where={"record_id": "L3"})["records"][0]["amount"] == "300.00"
    assert run("records")["count"] == 7


def test_rows_without_an_id_two_alike_in_one_batch_are_two_and_come_once(folder):
    fee = {"date": "2026-07-31", "amount": "15.00", "currency": "AED"}
    assert run("take", source="bank", kind="bank", rows=[fee, fee])["totals"][0]["total"] == "30.00"
    (folder / "bank.csv").write_text("date,amount,currency\n2026-07-31,15,AED\n2026-07-31,15.0,AED\n2026-07-31,15.00,AED\n", encoding="utf-8")
    took = run("take", source="Bank", kind="bank", file_path="bank.csv")  # the same two and one more, as a file
    assert (took["taken"], took["known_already"]["count"]) == (1, 2)
    assert "rerun batch-1" in refused("take", source="bank", kind="bank", rows=[fee, fee], fill={"entity_id": "E1"})


def test_a_corrected_file_takes_the_place_of_the_first_and_a_batch_is_withdrawn_by_a_person(folder):
    run("take", **ledger(folder))
    run("take", **ledger(folder, LEDGER + "L8,V5,2026-08-02,E1,4000,AED,1,,New\n", "longer.csv"))
    new = run("take", **ledger(folder, LEDGER.replace("290", "300"), "right.csv"), replaces="batch-1")
    assert new["totals"][0]["total"] == "0.00" and new["replaces"] == "batch-1"
    states = {b["batch_id"]: (b["state"], b["records"]) for b in run("batches")["batches"]["shown"]}
    assert states == {"batch-1": ("replaced", 0), "batch-2": ("taken", 1), "batch-3": ("taken", 5)}
    assert new["rerun_these"] == ["batch-2"]  # its rows were passed over for records of batch-1
    assert "person" in refused("withdraw", batch_id="batch-3", reason="wrong company")
    gone = run("withdraw", batch_id="batch-3", person="A. Reader", reason="wrong company")
    assert (gone["records_taken_out"], gone["rows_kept"]) == (5, 7)
    assert run("rerun", batch_id="batch-2")["taken"] == 6
    assert run("trace", ref="batch-3:row:2")["record"] is None


def test_a_total_line_is_left_out_as_said_and_a_code_without_an_entry_is_refused():
    rows = [{"account_id": 4000, "amount": 10, "currency": "AED"}, {"account_id": "77", "amount": 5, "currency": "AED"}, {"account_id": "Total", "amount": 15, "currency": "AED"}]
    took = run("take", source="s", kind="k", rows=rows, leave_out={"3": "the total of the rows above"}, value_map={"account_id": {"4000": "A100"}})
    assert took["totals"][0]["total"] == "10.00" and took["left_out"]["shown"] == [{"row": 3, "reasons": ["the total of the rows above"]}]
    assert "'77' has no entry in value_map" in took["refused"]["shown"][0]["reasons"][0]
    assert run("records")["records"][0]["account_id"] == "A100"
    assert [r["state"] for r in run("rows_left_out", batch_id="batch-1")["rows"]] == ["refused", "left_out"]


def test_the_checks_name_the_rows_and_give_no_score(folder):
    run("take", **ledger(folder))
    found = run("check", required=["project_id"], unique=["entity_id", "account_id", "period", "currency"], lists={"account_id": ["4000", "2000"]}, journals=True)
    assert found["findings"]["missing"]["count"] == 5
    assert found["findings"]["repeated"]["shown"] == [{"entity_id": "E1", "account_id": "2000", "period": "2026-07", "currency": "AED", "refs": ["batch-1:row:3", "batch-1:row:5"]}]
    assert found["findings"]["not_in_the_list"]["shown"] == [{"ref": "batch-1:row:4", "field": "account_id", "value": "4100"}]
    # V1: 1250.50 - 1250.50 = 0; V2: 300 - 290 = 10; V4 stands alone with 10.125 dinars
    assert [(j["journal"], j["currency"], j["adds_to"]) for j in found["findings"]["does_not_balance"]["shown"]] == [("V2", "AED", "10.00"), ("V4", "KWD", "10.125")]
    assert not {"score", "severity", "gate", "quality_score"} & set(json.dumps(found).replace('"', " ").split())
    assert run("check", journals=True, tolerance="10")["findings"]["does_not_balance"]["shown"][0]["journal"] == "V4"
    assert run("check", unique=["account_id"])["not_checked"] == ["required", "lists", "journals"]
    assert "say what is to be checked" in refused("check")
    of_rows = run("check", tenant=None, rows=[{"journal": "J", "debit": 5, "currency": "AED"}, {"journal": "J"}], journals=True)
    assert of_rows["findings"]["does_not_balance"]["shown"][0]["adds_to"] == "5.00" and of_rows["rows_not_checked"]["count"] == 1


def test_a_workbook_with_a_formula_that_was_not_saved_and_a_second_sheet(folder):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.title = "Cover"
    book.active["A1"] = "July"
    sheet = book.create_sheet("Lines")
    for row in (["Date", "Amount", "Currency"], [datetime(2026, 7, 1), 12.5, "AED"], [], [datetime(2026, 7, 2), "=B2*2", "AED"], [datetime(2026, 7, 3), 1, "AED", "stray"]):
        sheet.append(row)
    book.save(folder / "book.xlsx")
    call = {"source": "s", "kind": "k", "file_path": "book.xlsx"}
    assert "Cover, Lines. Say sheet" in refused("take", **call)
    took = run("take", **call, sheet="Lines")
    assert took["totals"][0]["total"] == "12.50" and "not read: Cover" in took["notes"][0]
    assert [(r["row"], r["cells"]["Amount"]) for r in took["refused"]["shown"]] == [(4, "=B2*2"), (5, 1)]
    (folder / "broken.xlsx").write_bytes(b"PK\x03\x04 no workbook")
    assert "cannot be read as a workbook" in refused("take", **{**call, "file_path": "broken.xlsx"})


def test_a_file_is_opened_only_in_the_programs_folder_and_a_cut_line_is_named(folder, tmp_path):
    (tmp_path / "secret.csv").write_text("amount,currency\n1,AED\n", encoding="utf-8")
    for path in (str(tmp_path / "secret.csv"), "../secret.csv"):
        assert "outside the folder" in refused("columns", file_path=path)
    assert "files_dir" in refused("columns", file_path="secret.csv", files_dir=str(tmp_path))
    assert adapter().run(operation="columns", file_path=str(tmp_path / "secret.csv"))["rows"] == 1  # the program's own word
    (folder / "cut.csv").write_text("amount,currency,note\n1,AED,x\n2,AE", encoding="utf-8")
    assert run("take", source="s", kind="k", file_path="cut.csv")["refused"]["shown"][0]["reasons"][0] == "has 2 cells under 3 headings"
    (folder / "semi.csv").write_text("amount;currency\n1;AED\n", encoding="utf-8")
    assert "delimiter" in refused("take", source="s", kind="k", file_path="semi.csv")
    (folder / "old.csv").write_bytes("amount,currency,note\n1,AED,caf\u00e9\n".encode("latin-1"))
    assert "encoding" in refused("take", source="s", kind="k", file_path="old.csv")


def test_one_customer_never_sees_another_and_the_products_word_stands(folder):
    row = [{"amount": 1, "currency": "AED"}]
    run("take", source="s", kind="k", rows=row)
    assert "no records are kept" in refused("records", tenant="t2")
    assert "there is no batch" in refused("trace", tenant="t2", ref="batch-1:row:1")
    with pytest.raises(RuntimeError, match="tenant_id is said beside the input"):
        adapter().run(input={"operation": "records", "tenant_id": "t1"}, tenant_id="t2")
    with pytest.raises(RuntimeError, match="books_currency"):
        adapter().run(input={"operation": "take", "source": "s", "kind": "k", "rows": row, "books_currency": "USD"}, tenant_id="t1", books_currency="AED")
    assert "tenant_id is required" in refused("records", tenant=None)


@pytest.mark.parametrize("given", [None, {}, "", "   ", 5, [], {"operation": "take"}, {"operation": "nonsense"}, {"operation": "take", "source": "s", "kind": "k", "rows": []},
                                   {"operation": "take", "source": "s", "kind": "k", "rows": "x"}, {"operation": "take", "source": "s", "kind": "k", "rows": [5]},
                                   {"operation": "take", "source": "s", "kind": "k", "rows": [{}]}, {"operation": "records", "limit": "all"}, {"operation": "check", "required": 5},
                                   {"operation": "take", "source": "s", "kind": "k", "rows": [{"amount": 1, "currency": "AED"}], "tolerence": 1}])
def test_nothing_or_nonsense_is_an_error(given):
    with pytest.raises(RuntimeError):
        adapter().run(input=given, tenant_id="t1")


def test_it_is_there_after_a_restart_and_for_several_callers_at_once():
    def take(n):
        return run("take", source="s", kind="k", rows=[{"record_id": f"r{n % 4}", "amount": 1 + n % 4, "currency": "AED"}, {"record_id": f"own{n}", "amount": 1, "currency": "AED"}])
    with ThreadPoolExecutor(8) as callers:
        took = list(callers.map(take, range(8)))
    assert sum(t["taken"] for t in took) == 12  # r0 to r3 once each, and eight of their own
    code = "import sys, json; from app.blocks import get_block; import asyncio\nprint('ANSWER' + json.dumps(asyncio.run(get_block('money_records')().execute({'operation': 'records'}, {'tenant_id': 't1'}))['result']))"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    answer = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("ANSWER"))[6:])
    assert answer["count"] == 12 and answer["totals_of_all"][0]["total"] == "18.00"  # 1 + 2 + 3 + 4 + 8


def test_without_a_place_it_says_so(monkeypatch):
    monkeypatch.delenv("DATA_DIR")
    assert "in memory only" in run("take", source="s", kind="k", rows=[{"amount": 1, "currency": "AED"}])["kept"]


def test_a_comma_is_never_taken_for_thousands_where_it_may_be_decimals(folder):
    assert "is no number" in refused("read", rows=[{"amount": "0,500", "currency": "KWD"}])
    rate = {"from": "USD", "to": "AED", "rate": "3,672", "source": "bank", "period": "2026-03"}
    assert "write it with a point" in refused("read", rows=[{"amount": "1.000,00", "currency": "USD", "period": "2026-03"}], decimal_sign=",",
                                             books_currency="AED", rates=[rate])


def test_a_journal_number_used_again_next_month_is_another_journal(folder):
    rows = [{"journal": "J1", "period": "2026-06", "currency": "USD", "amount": 10}, {"journal": "J1", "period": "2026-07", "currency": "USD", "amount": -10}]
    found = run("check", rows=rows, journals=True)["findings"]["does_not_balance"]["shown"]
    assert [(j["period"], j["adds_to"]) for j in found] == [("2026-06", "10.00"), ("2026-07", "-10.00")]
