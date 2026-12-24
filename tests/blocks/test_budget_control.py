"""budget_control through its adapter: each call has a new instance, so what it knows it has kept. Every figure is worked by hand."""
from __future__ import annotations

import json
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def run(block="budget_control", input=None, **beside):
    return import_module(f"block_registry.{block}.block").run(**({} if input is None else {"input": input}), **beside)


def refused(input=None, **beside) -> str:
    with pytest.raises(RuntimeError) as why:
        run(input=input, **beside)
    return str(why.value)


LINES = [{"code": "C-100", "unit": "north", "project": "P1", "period": "2027-01", "currency": "eur", "amount": "1000.00"},
         {"code": "C-200", "unit": "north", "project": "P1", "period": "2027-01", "currency": "EUR", "amount": 500.5}]


def drafted(tenant="t1", **more):
    return run(input={"action": "create", "by": "Ana", "lines": LINES, **more}, tenant_id=tenant)["budget"]


def approval(budget, by="Omar", **more):
    return {"approved_by": by, "approved_at": "2026-01-31", "target_id": budget["approval_target"], **more}


def locked(tenant="t1", **more):
    made = drafted(tenant, **more)
    return run(input={"action": "lock", "budget_id": made["budget_id"]}, tenant_id=tenant, approval=approval(made))["budget"]


# -- repaired by the checker ----------------------------------------------------------------------------------------------------

def test_a_split_without_places_goes_as_fine_as_the_currency_does():
    def parts(total, currency):
        return [part["amount"] for part in run(input={"action": "split", "total": total, "currency": currency, "equal": ["a", "b", "c"]})["parts"]]
    assert parts("100000", "JPY") == ["33334", "33333", "33333"]
    assert parts("10", "KWD") == ["3.334", "3.333", "3.333"]
    assert parts("10", "EUR") == ["3.34", "3.33", "3.33"]


def test_a_revision_read_from_the_locked_version_does_not_pass_for_the_next_draft():
    read = locked()
    change = {"action": "change", "budget_id": read["budget_id"], "revision": read["revision"]}
    first = run(input={**change, "by": "Bo", "set_lines": [{**LINES[0], "amount": "2000"}]}, tenant_id="t1")["budget"]
    assert "since you read it" in refused({**change, "by": "Cy", "lines": [{**LINES[0], "amount": "3000"}]}, tenant_id="t1")
    assert run(input={**change, "revision": first["revision"], "by": "Cy", "name": "Again"}, tenant_id="t1")["budget"]["version"] == 2
    run(input={"action": "discard", "budget_id": read["budget_id"], "by": "Bo"}, tenant_id="t1")
    third = run(input={**change, "by": "Bo", "name": "Third"}, tenant_id="t1")["budget"]
    assert third["version"] == 3 and third["revision"] > first["revision"] + 1


# -- approval -----------------------------------------------------------------------------------------------------------------

def test_a_draft_is_locked_by_the_gates_recorded_approval():
    made = drafted()
    assert (made["state"], made["version"], made["totals"]) == ("draft", 1, {"EUR": "1500.50"})
    lock = {"action": "lock", "budget_id": made["budget_id"]}
    assert "no recorded approval" in refused(lock, tenant_id="t1")
    asked = {"tenant_id": "t1", "action_type": "budget_lock", "target_id": made["approval_target"]}
    run("governance_gate", {"action": "create_request", **asked, "requester_id": "Ana"})
    assert "no recorded approval" in refused(lock, tenant_id="t1")  # asked for is not given
    run("governance_gate", {"action": "approve", **asked, "approver_id": "Omar"})
    done = run(input=lock, tenant_id="t1")["budget"]
    assert (done["state"], done["current"], done["approval"]["approved_by"], done["approval"]["from"]) == ("locked", True, "Omar", "governance_gate")
    assert done["approval"]["approved_at"].startswith("20")


def test_a_bare_approved_is_no_approval_wherever_it_stands():
    lock = {"action": "lock", "budget_id": drafted()["budget_id"]}
    for call in ({"input": lock, "approved": True}, {"input": {**lock, "approved": True}}, {**lock, "approved": True}):
        assert "neither who, when nor of what" in refused(**{**call, "tenant_id": "t1"})


def test_an_approval_has_who_when_and_of_what_and_is_the_programs_to_say():
    made = drafted()
    lock = {"action": "lock", "budget_id": made["budget_id"]}
    good = approval(made)
    assert "beside the input" in refused({**lock, "approval": good}, tenant_id="t1")
    for part in ("approved_by", "approved_at", "target_id"):
        assert part in refused(lock, tenant_id="t1", approval={k: v for k, v in good.items() if k != part})
    assert "still to come" in refused(lock, tenant_id="t1", approval={**good, "approved_at": "2999-01-01"})
    assert "cannot approve" in refused(lock, tenant_id="t1", approval={**good, "approved_by": " ana "})
    assert "record" in refused(lock, tenant_id="t1", approval=True)
    assert run(input=lock, tenant_id="t1", approval=good)["budget"]["approval"]["from"] == "the program"


def test_what_was_approved_is_what_is_locked():
    made = drafted()
    run(input={"action": "change", "budget_id": made["budget_id"], "by": "Ana", "set_lines": [{**LINES[0], "amount": "1000.01"}]}, tenant_id="t1")
    assert "not what would be locked" in refused({"action": "lock", "budget_id": made["budget_id"]}, tenant_id="t1", approval=approval(made))


# -- versions -----------------------------------------------------------------------------------------------------------------

def test_a_change_to_a_locked_budget_is_the_next_version_and_one_is_current():
    first = locked()
    changed = run(input={"action": "change", "budget_id": first["budget_id"], "by": "Ben", "set_lines": [{**LINES[0], "amount": "1200"}],
                         "remove_lines": [{k: v for k, v in LINES[1].items() if k != "amount"}]}, tenant_id="t1")
    assert (changed["budget"]["version"], changed["budget"]["state"], changed["budget"]["replaces"]) == (2, "draft", 1)
    assert [(row["from"], row["to"], row["difference"]) for row in changed["changes"]["changed"]] == [("1000.00", "1200", "200.00")]
    assert [row["code"] for row in changed["changes"]["removed"]] == ["C-200"]
    # a second change goes into the one draft; the current version stands as it was
    again = run(input={"action": "change", "budget_id": first["budget_id"], "by": "Ben", "name": "after the meeting"}, tenant_id="t1")["budget"]
    assert (again["version"], again["revision"]) == (2, 3)
    now = run(input={"action": "get", "budget_id": first["budget_id"]}, tenant_id="t1")
    assert (now["budget"]["version"], now["budget"]["lines"]) == (1, first["lines"])
    run(input={"action": "lock", "budget_id": first["budget_id"]}, tenant_id="t1", approval=approval(again))
    now = run(input={"action": "get", "budget_id": first["budget_id"]}, tenant_id="t1")
    assert [(v["version"], v["state"], v["replaces"], v["replaced_by"]) for v in now["versions"]] == [(1, "replaced", None, 2), (2, "locked", 1, None)]
    assert now["budget"]["totals"] == {"EUR": "1200"}


def test_a_change_made_on_an_old_reading_is_refused_and_a_draft_can_be_dropped():
    made = drafted()
    change = {"action": "change", "budget_id": made["budget_id"], "by": "Ben", "revision": 1}
    run(input={**change, "name": "one"}, tenant_id="t1")
    assert "changed since you read it" in refused({**change, "name": "two"}, tenant_id="t1")
    assert "nothing would change" in refused({"action": "change", "budget_id": made["budget_id"], "by": "Ben", "lines": LINES}, tenant_id="t1")
    assert run(input={"action": "discard", "budget_id": made["budget_id"], "by": "Ana"}, tenant_id="t1")["budget"]["state"] == "discarded"
    assert "no draft" in refused({"action": "lock", "budget_id": made["budget_id"]}, tenant_id="t1", approval=approval(made))
    assert run(input={**change, "revision": None, "name": "three"}, tenant_id="t1")["budget"]["version"] == 2


def test_a_forecast_is_kept_beside_a_budget_and_a_customer_sees_its_own():
    drafted()
    drafted(kind="forecast")
    assert [b["budget_id"] for b in run(input={"action": "list"}, tenant_id="t1")["budgets"]] == ["budget-1", "forecast-1"]
    assert run(input={"action": "list", "kind": "forecast"}, tenant_id="t1")["count"] == 1
    assert run(input={"action": "list"}, tenant_id="t2")["count"] == 0
    assert "no budget" in refused({"action": "get", "budget_id": "budget-1"}, tenant_id="t2")
    assert "tenant_id" in refused({"action": "get", "budget_id": "budget-1", "tenant_id": "t1"}, tenant_id="t2")


# -- lines --------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("line, says", [
    ({**LINES[0], "currency": None}, "currency"), ({**LINES[0], "amount": None}, "amount"), ({**LINES[0], "amount": "1,000"}, "number"),
    ({**LINES[0], "amount": float("nan")}, "number"), ({**LINES[0], "amount": True}, "number"), ({**LINES[0], "amount": "1e999999"}, "18 digits"),
    ({**LINES[0], "code": "  "}, "code"), ({**LINES[0], "acount": "x"}, "acount"), (5, "object"), (LINES[1], "both for"),
])
def test_a_line_that_cannot_be_read_is_refused_by_name(line, says):
    assert says in refused({"action": "create", "by": "Ana", "lines": [LINES[1], line]}, tenant_id="t1")


@pytest.mark.parametrize("input", [None, {}, "  ", 7, [], {"action": "create"}, {"action": "sell"}, {"action": "list", "colour": "red"}, {"action": "list", "total": 5}])
def test_nothing_or_nonsense_is_an_error(input):
    assert refused(input, tenant_id="t1")


def test_two_currencies_are_two_totals():
    made = drafted(lines=[*LINES, {**LINES[0], "currency": "USD", "amount": "0.10"}, {**LINES[1], "currency": "USD", "amount": "0.20"}])
    assert made["totals"] == {"EUR": "1500.50", "USD": "0.30"}


# -- position -----------------------------------------------------------------------------------------------------------------

def test_what_is_left_line_by_line():
    budget_id = locked()["budget_id"]
    at = {k: v for k, v in LINES[0].items() if k != "amount"}
    seen = run(input={"action": "position", "budget_id": budget_id, "commitments": [{**at, "amount": "250"}, {**at, "amount": "100.25"}],
                      "actuals": [{**at, "amount": "700"}, {**at, "code": "C-300", "amount": "40"}]}, tenant_id="t1")
    # 1000.00 - (250 + 100.25) - 700 = -50.25, and nothing was spent on the second line
    assert [(row["code"], row["budget"], row["commitments"], row["actuals"], row["left"]) for row in seen["lines"]] == [
        ("C-100", "1000.00", "350.25", "700", "-50.25"), ("C-200", "500.5", "0", "0", "500.5")]
    assert [(row["code"], row["actuals"]) for row in seen["not_in_budget"]] == [("C-300", "40")]
    # 1500.50 - 350.25 - 740 = 410.25
    assert seen["totals"]["EUR"] == {"budget": "1500.50", "commitments": "350.25", "commitments_not_in_budget": "0", "actuals": "740", "actuals_not_in_budget": "40", "left": "410.25"}


def test_a_figure_that_was_not_given_is_not_zero_and_a_coarser_match_is_asked_for():
    budget_id = locked()["budget_id"]
    call = {"action": "position", "budget_id": budget_id, "actuals": [{"code": "C-100", "currency": "EUR", "amount": "10"}]}
    seen = run(input=call, tenant_id="t1")
    assert seen["not_given"] == ["commitments"] and seen["lines"][0]["commitments"] is None
    assert len(seen["not_in_budget"]) == 1  # the row says no unit, project or period
    seen = run(input={**call, "match_on": ["code"]}, tenant_id="t1")
    assert (seen["matched_on"], seen["lines"][0]["left"], seen["not_in_budget"]) == (["code", "currency"], "990.00", [])
    assert "commitments, actuals" in refused({"action": "position", "budget_id": budget_id}, tenant_id="t1")


def test_a_draft_is_compared_only_when_it_is_named():
    call = {"action": "position", "budget_id": drafted()["budget_id"], "actuals": []}
    assert "no locked version" in refused(call, tenant_id="t1")
    assert run(input={**call, "version": 1}, tenant_id="t1")["state"] == "draft"


# -- split --------------------------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("call, parts", [
    ({"total": "100", "equal": ["a", "b", "c"]}, ["33.34", "33.33", "33.33"]),
    ({"total": "-10", "equal": ["a", "b", "c"]}, ["-3.34", "-3.33", "-3.33"]),
    # 16.6683, 33.3367, 50.005: the two cents left over go to .83 and .67
    ({"total": "100.01", "shares": [{"name": "a", "share": 1}, {"name": "b", "share": 2}, {"name": "c", "share": 3}]}, ["16.67", "33.34", "50.00"]),
    ({"total": "100", "places": 0, "shares": [{"name": "a", "share": "0.5"}, {"name": "b", "share": 0}, {"name": "c", "share": "1"}]}, ["33", "0", "67"]),
    ({"total": "0.001", "equal": ["a", "b"]}, ["0.001", "0.000"]),
])
def test_the_parts_add_up_to_the_total(call, parts):
    done = run(input={"action": "split", "currency": "EUR", **call})
    assert [part["amount"] for part in done["parts"]] == parts
    assert float(done["sum_of_parts"]) == float(call["total"])


@pytest.mark.parametrize("call, says", [
    ({"equal": []}, "list of names"), ({}, "one of the two"), ({"equal": ["a", "a"]}, "more than once"), ({"equal": ["a"], "places": 9}, "0 to 8"),
    ({"shares": [{"name": "a", "share": 0}]}, "zero"), ({"shares": [{"name": "a", "share": -1}]}, "below zero"), ({"total": "1.005", "equal": ["a"], "places": 2}, "cannot add up"),
    ({"equal": ["a"], "currency": None}, "currency"),
])
def test_a_split_that_cannot_be_made_is_refused(call, says):
    assert says in refused({"action": "split", "total": "5", "currency": "EUR", **call})


# -- keeping ------------------------------------------------------------------------------------------------------------------

def test_writers_at_once_lose_nothing(tmp_path):
    code = ("import sys; from block_registry.budget_control.block import run\n"
            "for i in range(8): run(tenant_id='t1', input={'action': 'create', 'by': sys.argv[1], 'lines': [{'code': str(i), 'currency': 'EUR', 'amount': i}]})")
    several = [subprocess.Popen([sys.executable, "-c", code, name], cwd=ROOT) for name in ("a", "b")]
    assert [one.wait(120) for one in several] == [0, 0]
    listed = run(input={"action": "list"}, tenant_id="t1")
    assert listed["count"] == 16 and len({b["budget_id"] for b in listed["budgets"]}) == 16


def test_without_a_folder_it_says_that_nothing_is_kept(monkeypatch):
    monkeypatch.delenv("DATA_DIR")
    made = run(input={"action": "create", "by": "Ana", "lines": LINES}, tenant_id="t1")
    assert made["kept"].startswith("in memory only") and json.dumps(made)
