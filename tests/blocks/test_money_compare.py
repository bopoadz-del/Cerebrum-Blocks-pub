"""money_compare through its adapter's run(). Every expected figure was worked out by hand; the comments show how."""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    return tmp_path / "data"


def adapter(name="money_compare"):
    spec = importlib.util.spec_from_file_location(f"adapter_{name}", ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(operation, /, tenant="t1", **fields):
    return adapter().run(input={"operation": operation, **fields}, tenant_id=tenant)


def refused(operation, /, tenant="t1", **fields):
    with pytest.raises(RuntimeError) as why:
        run(operation, tenant=tenant, **fields)
    return str(why.value)


def rec(account, amount, entity="E1", period="2026-07", currency="AED", **more):
    return {"account_id": account, "entity_id": entity, "period": period, "currency": currency, "amount": amount, **more}


ACTUAL = [rec("4000", "600.00"), rec("4000", "400.00"), rec("4100", "500.00"), rec("4200", "80.00"), rec("4000", "70.00", currency="USD")]
BUDGET = [rec("4000", "1000.00"), rec("4100", "550.00"), rec("4300", "20.00"), rec("4000", "70.00", currency="USD")]


def test_actual_against_budget_by_account():
    out = run("compare", left=ACTUAL, right=BUDGET, group_by=["account_id"])
    assert out["agrees"] is False and out["group_by"] == ["account_id", "period", "entity_id", "currency"]
    assert out["matched"]["count"] == 2  # 4000 in dirhams (600 + 400) and in dollars
    assert [(d["key"]["account_id"], d["left"], d["right"], d["difference"]) for d in out["different"]["shown"]] == [("4100", "500.00", "550.00", "-50.00")]
    assert out["only_left"]["shown"][0]["difference"] == "80.00" and out["only_right"]["shown"][0]["difference"] == "-20.00"
    # AED: 1580 - 1570 = 10 = -50 + 80 - 20; USD: nothing
    assert out["totals"] == [{"currency": "AED", "left": "1580.00", "right": "1570.00", "difference": "10.00", "in_differences": "10.00"},
                             {"currency": "USD", "left": "70.00", "right": "70.00", "difference": "0.00", "in_differences": "0.00"}]
    # two records on the left against one on the right: their sums agree, which does not say that each line does
    assert out["matched_with_other_counts"]["shown"] == [{"key": {"account_id": "4000", "period": "2026-07", "entity_id": "E1", "currency": "AED"},
                                                          "left_refs": ["left[0]", "left[1]"], "right_refs": ["right[0]"]}]


def test_companies_periods_and_currencies_are_never_netted():
    left = [rec("4000", 150, "A"), rec("4000", 50, "B"), rec("4000", 10, "A", "2026-06"), rec("4000", 5, currency="USD")]
    right = [rec("4000", 100, "A"), rec("4000", 100, "B"), rec("4000", 10, "A", "2026-05"), rec("4000", 5, currency="EUR")]
    out = run("compare", left=left, right=right, group_by=[])
    assert [d["difference"] for d in out["different"]["shown"]] == ["50.00", "-50.00"]
    assert (out["only_left"]["count"], out["only_right"]["count"], out["matched"]["count"]) == (2, 2, 0)


@pytest.mark.parametrize(("said", "agrees", "shown"), [
    ({}, False, "0"), ({"tolerance": "0.50"}, True, "0.50"), ({"tolerance": "0.49"}, False, "0.49"), ({"tolerance": {"AED": 1}}, True, {"AED": 1}),
    ({"tolerance": {"USD": 1}}, False, {"USD": 1}), ({"tolerance_percent": 1}, True, None), ({"tolerance_percent": "0.4"}, False, None),
    ({"tolerance": "10", "tolerance_percent": "0.4"}, False, "10"),
])
def test_the_tolerance_is_what_was_said_or_nothing(said, agrees, shown):
    # 100.50 against 100.00: half a dirham; 0.4 percent of 100.00 is 0.40; where both are said both must hold
    out = run("compare", left=[rec("1", "100.50")], right=[rec("1", "100.00")], group_by=["account_id"], **said)
    assert (out["agrees"], out["read_as"]["tolerance"]) == (agrees, shown)
    assert out["matched_within_tolerance"]["count"] == int(agrees)


def test_bank_against_ledger_and_company_against_company_are_the_same_compare():
    # the bank writes money that comes in as a credit, so its sign is turned; its lines do not say whose account it is
    book = [{"reference": "R1", "date": "2026-07-03", "entity_id": "E1", "currency": "AED", "amount": 100},
            {"reference": "R2", "date": "2026-07-04", "entity_id": "E1", "currency": "AED", "amount": -40}]
    bank = [{"ref_no": "R1", "date": "2026-07-04", "currency": "AED", "amount": -100}, {"ref_no": "R2", "date": "2026-07-04", "currency": "AED", "amount": 40},
            {"date": "2026-07-31", "currency": "AED", "amount": 15}]
    out = run("compare", left=book, right=bank, group_by=["reference"], names={"right": {"reference": "ref_no"}}, fill={"right": {"entity_id": "E1"}}, turn_sign="right")
    assert out["matched"]["count"] == 2
    fee = out["no_group"]["shown"][0]
    assert (fee["lacks"], fee["right"], fee["difference"], fee["right_refs"]) == (["reference"], "-15.00", "15.00", ["right[2]"])
    # A says B owes it 500; B says it owes A 480
    ours = [{"entity_id": "A", "counterparty_id": "B", "period": "2026-07", "currency": "AED", "amount": 500}]
    theirs = [{"entity_id": "B", "counterparty_id": "A", "period": "2026-07", "currency": "AED", "amount": -480}]
    out = run("compare", left=ours, right=theirs, group_by=["counterparty_id"], names={"right": {"entity_id": "counterparty_id", "counterparty_id": "entity_id"}}, turn_sign="right")
    assert [d["difference"] for d in out["different"]["shown"]] == ["20.00"]


def test_lines_without_a_reference_are_compared_by_day_and_amount():
    book = [{"date": "2026-07-03", "entity_id": "E1", "currency": "AED", "amount": 100}, {"date": "2026-07-03", "entity_id": "E1", "currency": "AED", "amount": 40}]
    bank = [{"date": "2026-07-03", "entity_id": "E1", "currency": "AED", "amount": "-100.00"}, {"date": "2026-07-03", "entity_id": "E1", "currency": "AED", "amount": "-40.50"}]
    out = run("compare", left=book, right=bank, group_by=["date", "amount"], turn_sign="right")
    assert (out["matched"]["count"], out["only_left"]["shown"][0]["left"], out["only_right"]["shown"][0]["right"]) == (1, "40.00", "40.50")


def test_what_cannot_be_compared_is_refused_and_nothing_is_counted_as_zero():
    one = [rec("1", 1)]
    assert "nothing was compared" in refused("compare", left=[], right=[], group_by=["account_id"])
    assert "left[0]: no amount" in refused("compare", left=[{**one[0], "amount": None}], right=one, group_by=["account_id"])
    assert "no currency" in refused("compare", left=[{**one[0], "currency": ""}], right=one, group_by=["account_id"])
    assert "group_by" in refused("compare", left=one, right=one)
    assert "entity_id" in refused("compare", left=[{"currency": "AED", "amount": 1, "period": "2026-07"}], right=[{"currency": "AED", "amount": 1, "period": "2026-07"}], group_by=[])
    assert "holds version 1, 2" in refused("compare", left=one, right=[rec("1", 1, version=1), rec("1", 1, version=2)], group_by=["account_id"])
    for wrong in (-1, "abc", {"AED": 1, "USD": -1}, {"XYZ": 1}):
        assert "tolerance" in refused("compare", left=one, right=one, group_by=[], tolerance=wrong)
    assert "no field 'tolerence'" in refused("compare", left=one, right=one, group_by=[], tolerence=5)
    out = run("compare", left=one, right=[], group_by=["account_id"])
    assert out["agrees"] is False and out["only_left"]["count"] == 1


def test_a_run_keeps_its_differences_open_until_a_named_person_closes_each():
    call = {"left": ACTUAL, "right": BUDGET, "group_by": ["account_id"], "name": "July"}
    opened = run("open_run", **call)
    assert (opened["run_id"], opened["open"], opened["closed"], opened["open_by_currency"]) == ("run-1", 3, 0, {"AED": "10.00"})
    assert run("open_run", **call)["opened_already"] is True and run("runs")["runs"]["count"] == 1
    assert "person, reason is required" in refused("close", run_id="run-1", difference_id="d-1")
    assert "reason is required" in refused("close", run_id="run-1", difference_id="d-1", person="A. Reader", reason="   ")
    first = run("differences", run_id="run-1", state="open")["differences"][0]
    assert (first["difference_id"], first["what"], first["left_refs"]) == ("d-1", "different", ["left[2]"])
    done = adapter().run(input={"operation": "close", "run_id": "run-1", "difference_id": "d-1", "reason": "invoice of August, booked in July"}, tenant_id="t1", person="A. Reader")
    assert done["difference"]["closed"]["person"] == "A. Reader" and done["difference"]["closed"]["named_by"] == "the program"
    assert (done["open"], done["open_by_currency"]) == (2, {"AED": "60.00"})  # 80 - 20
    assert "was closed by A. Reader" in refused("close", run_id="run-1", difference_id="d-1", person="B. Other", reason="again")
    assert [d["state"] for d in run("differences", run_id="run-1")["differences"]] == ["closed", "open", "open"]
    assert run("close", run_id="run-1", difference_id="d-2", person="B. Other", reason="new account")["difference"]["closed"]["named_by"] == "the request"
    assert "there is no run" in refused("differences", tenant="t2", run_id="run-1")
    assert run("runs", tenant="t2")["runs"]["count"] == 0


def test_two_saved_sets_of_one_customer(folder):
    def take(kind, rows, tenant="t1"):
        adapter("money_records").run(input={"operation": "take", "source": "ERP", "kind": kind, "rows": rows}, tenant_id=tenant)
    take("ledger", ACTUAL)
    take("budget", [{**r, "version": "1"} for r in BUDGET])
    take("budget", [{**r, "version": "2", "amount": "1.00"} for r in BUDGET])
    take("ledger", [rec("4000", "9999.00")], tenant="t2")
    sets = {"left": {"kind": "ledger"}, "right": {"kind": "budget", "where": {"version": "1"}}, "group_by": ["account_id"]}
    out = run("compare", **sets)
    assert out["totals"][0]["difference"] == "10.00" and out["different"]["shown"][0]["left_refs"] == ["batch-1:row:3"]
    assert "holds version 1, 2" in refused("compare", **{**sets, "right": {"kind": "budget"}})
    assert "right: none of the" in refused("compare", **{**sets, "right": {"kind": "budgte"}})
    assert "left: no records are kept" in refused("compare", tenant="t3", **sets)
    assert "an object of source, kind, batch_id, where" in refused("compare", **{**sets, "left": {"kind": "ledger", "tenant_id": "t2"}})


def test_the_products_tolerance_and_fields_hold():
    sides = {"left": [rec("1", 100)], "right": [rec("1", 90)], "group_by": ["account_id"]}
    with pytest.raises(RuntimeError, match="tolerance is said beside the input"):
        adapter().run(input={"operation": "compare", **sides, "tolerance": 1000}, tolerance=0)
    from app.blocks.money_compare import MoneyCompareBlock
    import asyncio
    block = MoneyCompareBlock(config={"tolerance": "1"})
    assert asyncio.run(block.execute({"operation": "compare", **sides}))["result"]["agrees"] is False
    assert "set by the product" in asyncio.run(block.execute({"operation": "compare", **sides, "tolerance": 50}))["result"]["error"]


@pytest.mark.parametrize("given", [None, {}, "  ", 5, {"operation": "compare"}, {"operation": "compare", "left": 5, "right": [], "group_by": []}, {"operation": "close"},
                                   {"operation": "compare", "left": [5], "right": [], "group_by": []}, {"operation": "compare", "left": [{}], "right": [{}], "group_by": []},
                                   {"operation": "compare", "left": [rec("1", float("nan"))], "right": [], "group_by": []}, {"operation": "nonsense"},
                                   {"operation": "compare", "left": [rec("1", 1)], "right": [], "group_by": [], "names": {"middle": {}}}])
def test_nothing_or_nonsense_is_an_error(given):
    with pytest.raises(RuntimeError):
        adapter().run(input=given, tenant_id="t1")


def test_after_a_restart_and_for_several_callers_at_once():
    many = [rec(str(n), n) for n in range(1, 9)]
    run("open_run", left=many, right=[], group_by=["account_id"])
    with ThreadPoolExecutor(8) as callers:
        list(callers.map(lambda n: run("close", run_id="run-1", difference_id=f"d-{n}", person=f"P{n}", reason="seen"), range(1, 8)))
    code = ("import json, asyncio; from app.blocks import get_block\nprint('ANSWER' + json.dumps(asyncio.run(get_block('money_compare')()"
            ".execute({'operation': 'differences', 'run_id': 'run-1'}, {'tenant_id': 't1'}))['result']))")
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(ROOT)})
    answer = json.loads(next(line for line in done.stdout.splitlines() if line.startswith("ANSWER"))[6:])
    assert (answer["open"], answer["closed"], answer["open_by_currency"]) == (1, 7, {"AED": "8.00"})
