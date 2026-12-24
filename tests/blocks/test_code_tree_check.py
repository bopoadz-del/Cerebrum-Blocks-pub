"""code_tree_check through its adapter: each call has a new instance, so what it knows it has kept. Every day is counted by hand."""
from __future__ import annotations

import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))


def run(input=None, **beside):
    return import_module("block_registry.code_tree_check.block").run(**({} if input is None else {"input": input}), **beside)


def refused(input=None, **beside) -> str:
    with pytest.raises(RuntimeError) as why:
        run(input, **beside)
    return str(why.value)


def tree(*codes):
    """``"1100<1000"``: 1100 under 1000."""
    return [{"code": code.split("<")[0], **({"parent": code.split("<")[1]} if "<" in code else {})} for code in codes]


GOOD = tree("1000", "1100<1000", "1110<1100", "1200<1000")


def named(answer, name):
    return [{k: v for k, v in fact.items() if k != "fact"} for fact in answer["facts"] if fact["fact"] == name]


# -- the tree -----------------------------------------------------------------------------------------------------------------

def test_a_good_tree_has_no_facts_against_it():
    seen = run({"action": "check", "codes": GOOD})
    assert (seen["is_tree"], seen["facts"], seen["code_count"]) == (True, [], 4)
    assert len(seen["not_checked"]) == 2


def test_missing_parent_loop_and_a_code_twice_are_facts_without_a_grade():
    rows = [*tree("1000", "1100<9999", "A<B", "B<C", "C<A", "D<A", "S<S", "1000"), {"code": "2000", "active": False}, {"code": "2100", "parent": "2000"}]
    seen = run({"action": "check", "codes": rows})
    assert seen["is_tree"] is False
    assert named(seen, "duplicate_code") == [{"code": "1000", "rows": [1, 8]}]
    assert named(seen, "parent_missing") == [{"code": "1100", "parent": "9999"}]
    assert named(seen, "loop") == [{"codes": ["A", "B", "C", "A"]}, {"codes": ["S", "S"]}]
    assert named(seen, "parent_inactive") == [{"code": "2100", "parent": "2000"}]
    assert not any("severity" in fact for fact in seen["facts"])


def test_a_very_deep_tree_is_walked():
    deep = [{"code": "0"}, *({"code": str(n), "parent": str(n - 1)} for n in range(1, 5000))]
    assert run({"action": "check", "codes": deep})["facts"] == []


# -- the mapping --------------------------------------------------------------------------------------------------------------

def mapped(*mappings, **more):
    return run({"action": "check", "codes": GOOD, "before": tree("W1", "W2", "1200"), "mappings": list(mappings), **more})


def test_days_that_overlap_and_days_that_nothing_covers():
    seen = mapped({"from": "W1", "to": "1100", "valid_from": "2026-01-01", "valid_to": "2026-03-31"},
                  {"from": "W1", "to": "1200", "valid_from": "2026-05-01", "valid_to": "2026-12-31"},
                  {"from": "W2", "to": "1100", "valid_to": "2026-06-30"}, {"from": "W2", "to": "1110", "valid_from": "2026-06-15"})
    assert named(seen, "mapping_gap") == [{"from": "W1", "source_system": None, "first_day": "2026-04-01", "last_day": "2026-04-30", "days": 30}]
    assert named(seen, "mapping_overlap") == [{"from": "W2", "source_system": None, "mappings": [3, 4], "first_day": "2026-06-15", "last_day": "2026-06-30"}]
    assert named(seen, "old_code_unmapped") == [{"code": "1200", "still_in_new_tree": True}]
    # the days needed run over both ends of what is mapped: 31 days of December before, 31 of January after
    seen = mapped({"from": "W1", "to": "1100", "valid_from": "2026-01-01", "valid_to": "2026-12-31"}, needed_from="2025-12-01", needed_to="2027-01-31")
    assert [(gap["first_day"], gap["last_day"], gap["days"]) for gap in named(seen, "mapping_gap")] == [("2025-12-01", "2025-12-31", 31), ("2027-01-01", "2027-01-31", 31)]


def test_days_that_meet_are_neither_and_a_rejected_mapping_counts_for_nothing():
    seen = mapped({"from": "W1", "to": "1100", "valid_to": "2026-06-30"}, {"from": "W1", "to": "1200", "valid_from": "2026-07-01"},
                  {"from": "W1", "to": "1110", "status": "rejected"}, {"from": "W2", "to": "1110", "status": "rejected"})
    assert {fact["fact"] for fact in seen["facts"]} == {"old_code_unmapped"}
    assert [fact["code"] for fact in named(seen, "old_code_unmapped")] == ["W2", "1200"]


def test_two_source_systems_may_use_one_code():
    assert not named(mapped({"from": "W1", "to": "1100", "source_system": "ledger"}, {"from": "W1", "to": "1200", "source_system": "payroll"}), "mapping_overlap")


def test_the_other_mapping_facts():
    seen = mapped({"from": "W9", "to": "7777"}, {"from": "W1", "to": "1100", "status": "approved"}, {"from": "W2", "to": "1100", "valid_from": "2026-02-01", "valid_to": "2026-01-01"},
                  {"from": "1200", "to": "1200", "status": "approved", "proposed_by": "Ana", "approved_by": "ANA"})
    assert {fact["fact"]: fact["mapping"] for fact in seen["facts"]} == {"mapping_from_unknown": 1, "mapping_to_unknown": 1, "mapping_approved_by_nobody": 2,
                                                                        "mapping_ends_before_it_begins": 3, "mapping_approved_by_its_proposer": 4}


def test_one_approved_mapping_on_a_day_or_none():
    mappings = [{"from": "W1", "to": "1100", "status": "approved", "approved_by": "Omar", "valid_to": "2026-06-30"},
                {"from": "W1", "to": "1200", "status": "approved", "approved_by": "Omar", "valid_from": "2026-07-01"}, {"from": "W2", "to": "1100"}]
    ask = {"action": "resolve", "mappings": mappings}
    assert [run({**ask, "code": "W1", "on": on})["to"] for on in ("2026-06-30", "2026-07-01")] == ["1100", "1200"]
    assert "0 approved" in refused({**ask, "code": "W2", "on": "2026-07-01"})
    assert "2 approved" in refused({**ask, "mappings": [mappings[0], {**mappings[1], "valid_from": "2026-06-01"}], "code": "W1", "on": "2026-06-15"})
    assert "on (the day)" in refused({**ask, "code": "W1"})
    assert "YYYY-MM-DD" in refused({**ask, "code": "W1", "on": "30/06/2026"})


# -- reports ------------------------------------------------------------------------------------------------------------------

def test_reports_that_use_a_changed_code_themselves_or_through_one_above_it():
    reports = [{"report": "monthly", "codes": ["1110"]}, {"report": "board", "codes": ["1000"]}, {"report": "tax", "codes": ["1200"]}]
    seen = run({"action": "where_used", "changed": ["1110"], "reports": reports, "codes": GOOD})
    assert [(row["report"], row["uses"], row["through_a_code_above"]) for row in seen["reports"]] == [
        ("monthly", ["1110"], []), ("board", [], [{"changed": "1110", "listed": "1000"}])]
    assert seen["reports_not_touched"] == ["tax"]
    # nobody says what changed: it is read off the two trees
    seen = run({"action": "where_used", "before": GOOD, "codes": tree("1000", "1100<1000", "1110<1000"), "reports": reports})
    assert (seen["changed"], [row["report"] for row in seen["reports"]]) == (["1200", "1110"], ["monthly", "board", "tax"])
    assert "changed" in refused({"action": "where_used", "reports": reports})
    assert "row 1" in refused({"action": "where_used", "changed": ["1"], "reports": [{"report": "x"}]})


# -- versions -----------------------------------------------------------------------------------------------------------------

def propose(codes=GOOD, by="Ana", **more):
    return run({"action": "propose", "tree_id": "costs", "codes": codes, "proposed_by": by, **more}, tenant_id="t1")


def test_a_version_is_approved_by_another_and_the_one_before_stays():
    assert (propose()["version"], propose(tree("1000"))["version"]) == (1, 2)
    say = {"action": "approve", "tree_id": "costs", "version": 1}
    assert "cannot approve" in refused({**say, "approved_by": "ana"}, tenant_id="t1")
    assert run({**say, "approved_by": "Omar"}, tenant_id="t1")["state"] == "active"
    assert "is active" in refused({**say, "approved_by": "Omar"}, tenant_id="t1")
    # the second was proposed when there was none before it
    assert "propose it anew" in refused({**say, "version": 2, "approved_by": "Omar"}, tenant_id="t1")
    third = propose([*GOOD, {"code": "1300", "parent": "1000"}], mappings=[{"from": "1200", "to": "1300"}])
    assert (third["version"], third["replaces"], third["differences"]["added"]) == (3, 1, ["1300"])
    assert "old_code_unmapped" in {fact["fact"] for fact in third["facts"]}
    run({**say, "version": 3, "approved_by": "Omar"}, tenant_id="t1")
    now = run({"action": "get", "tree_id": "costs"}, tenant_id="t1")
    assert (now["version"], len(now["codes"]), [v["state"] for v in now["versions"]]) == (3, 5, ["replaced", "proposed", "active"])
    assert len(run({"action": "get", "tree_id": "costs", "version": 1}, tenant_id="t1")["codes"]) == 4
    assert "reason" in refused({"action": "reject", "tree_id": "costs", "version": 2, "rejected_by": "Omar"}, tenant_id="t1")
    assert run({"action": "reject", "tree_id": "costs", "version": 2, "rejected_by": "Omar", "reason": "too short"}, tenant_id="t1")["state"] == "rejected"


def test_what_is_no_tree_is_not_saved_and_another_customer_finds_nothing():
    assert "no tree" in refused({"action": "propose", "tree_id": "costs", "codes": tree("1<2"), "proposed_by": "Ana"}, tenant_id="t1")
    assert run({"action": "list"}, tenant_id="t1")["count"] == 0
    propose()
    assert run({"action": "list"}, tenant_id="t2")["count"] == 0
    assert "no tree" in refused({"action": "get", "tree_id": "costs"}, tenant_id="t2")
    assert "no active version" in refused({"action": "get", "tree_id": "costs"}, tenant_id="t1")


def test_proposals_at_once_have_numbers_of_their_own():
    code = ("import sys; from block_registry.code_tree_check.block import run\n"
            "for i in range(8): run(tenant_id='t1', input={'action': 'propose', 'tree_id': 'costs', 'proposed_by': sys.argv[1], 'codes': [{'code': '1'}]})")
    several = [subprocess.Popen([sys.executable, "-c", code, name], cwd=ROOT) for name in ("a", "b")]
    assert [one.wait(120) for one in several] == [0, 0]
    assert [v["version"] for v in run({"action": "list"}, tenant_id="t1")["trees"][0]["versions"]] == list(range(1, 17))


@pytest.mark.parametrize("input", [None, {}, "  ", 7, {"action": "check"}, {"action": "check", "codes": []}, {"action": "check", "codes": "1000"}, {"action": "check", "codes": [5]},
                                   {"action": "check", "codes": [{"code": "1", "parent_id": "2"}]}, {"action": "check", "codes": [{"code": "1", "active": "no"}]},
                                   {"action": "check", "codes": [{"code": "1"}], "mappings": [{"from": "1", "to": "1", "status": "maybe"}]}, {"action": "grade"}])
def test_nothing_or_nonsense_is_an_error(input):
    assert refused(input, tenant_id="t1")


def test_a_gap_counts_only_the_days_that_are_needed():
    def gaps(first_ends):
        answer = run(input={"action": "check", "codes": [{"code": "N"}], "needed_from": "2027-01-01", "needed_to": "2027-12-31", "mappings": [
            {"from": "A", "to": "N", "valid_from": "2027-01-01", "valid_to": first_ends}, {"from": "A", "to": "N", "valid_from": "2029-01-01"}]})
        return [(fact["first_day"], fact["last_day"], fact["days"]) for fact in answer["facts"] if fact["fact"] == "mapping_gap"]
    assert gaps("2027-12-31") == []
    assert gaps("2027-11-30") == [("2027-12-01", "2027-12-31", 31)]
