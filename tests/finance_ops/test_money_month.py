"""One month of money through money_records and money_compare: taken in, refused rows put right, held against the budget, differences closed.

The figures are made up; the expected ones were worked out by hand.
"""
from __future__ import annotations

import asyncio

import pytest

from app.blocks import get_block


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


def ask(block, operation, /, **fields):
    told = asyncio.run(get_block(block)().execute({"operation": operation, **fields}, {"tenant_id": "customer-1"}))
    assert told["status"] == "success", told["result"]
    return told["result"]


def test_one_month(folder):
    (folder / "ledger.csv").write_text(
        "Line,Journal,Date,Entity ID,GL Account,Currency,Debit,Credit\n"
        "1,J1,2026-07-04,E1,6100,AED,6000.00,\n"
        "2,J1,2026-07-04,E1,2000,AED,,6000.00\n"
        "3,J2,2026-07-11,E1,6100,AED,3000.00,\n"   # a second line for the same account: both count
        "4,J2,2026-07-11,E1,2000,AED,,3000.00\n"
        "5,J3,2026-07-20,E1,6200,USD,1000.00,\n"
        "6,J3,2026-07-20,E1,2000,USD,,1000.00\n"
        "7,J4,2026-07-28,E1,9999,AED,50.00,\n", encoding="utf-8")
    ledger = {"source": "ERP", "kind": "ledger", "file_path": "ledger.csv", "books_currency": "AED",
              "field_map": {"Line": "record_id", "GL Account": "account_id"}, "value_map": {"account_id": {"6100": "RENT", "6200": "LICENCES", "2000": "PAYABLE"}}}
    took = ask("money_records", "take", **ledger)
    # the dollar rows have no stated rate, and 9999 has no account of ours
    assert (took["taken"], took["refused"]["count"]) == (4, 3)

    rate = {"from": "USD", "to": "AED", "rate": "3.6725", "source": "treasury sheet of July", "period": "2026-07"}
    took = ask("money_records", "rerun", batch_id="batch-1", rates=[rate])
    assert (took["taken"], took["refused"]["count"]) == (6, 1)
    assert took["totals"] == [{"of": "amount", "currency": "AED", "records": 4, "total": "0.00"}, {"of": "amount", "currency": "USD", "records": 2, "total": "0.00"},
                              {"of": "books_amount", "currency": "AED", "records": 6, "total": "0.00"}]
    assert ask("money_records", "check", journals=True)["findings"]["does_not_balance"]["count"] == 0

    ask("money_records", "take", source="plan", kind="budget", fill={"entity_id": "E1", "period": "2026-07", "currency": "AED", "version": "1"},
        rows=[{"account_id": "RENT", "amount": 10000}, {"account_id": "LICENCES", "amount": "3672.50"}, {"account_id": "TRAVEL", "amount": 500}])

    run = ask("money_compare", "open_run", name="July", group_by=["account_id"], left={"kind": "ledger", "where": {"account_id": ["RENT", "LICENCES", "TRAVEL"]}},
              right={"kind": "budget"}, names={"left": {"amount": "books_amount", "currency": "books_currency"}})
    # RENT 6000 + 3000 - 10000 = -1000; LICENCES 1000 x 3.6725 = 3672.50 agrees; TRAVEL was planned and nothing came: -500
    assert run["matched"] == 1 and [(d["what"], d["key"]["account_id"], d["difference"]) for d in run["differences"]["shown"]] == [
        ("different", "RENT", "-1000.00"), ("only_right", "TRAVEL", "-500.00")]
    row = ask("money_records", "trace", ref=run["differences"]["shown"][0]["left_refs"][1])["row"]
    assert (row["row"], row["cells"]["Debit"]) == (4, "3000.00")

    ask("money_compare", "close", run_id="run-1", difference_id="d-1", person="A. Reader", reason="the lease begins on the 4th; the plan has a whole month")
    left = ask("money_compare", "runs")["runs"]["shown"][0]
    assert (left["open"], left["open_by_currency"]) == (1, {"AED": "-500.00"})
