"""Faults of 24 December, shown by running these blocks through their adapter, and an unlike case of each."""
from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    return tmp_path / "data"


def run(block, **words):
    """The adapter, loaded anew: each call has a new instance."""
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    return adapter.run(**words)


def refused(block, says="", **words):
    with pytest.raises(RuntimeError, match=says):
        run(block, **words)


# -- storage ------------------------------------------------------------------

def test_storage_two_customers_with_one_text_have_two_files():
    one = run("storage", input={"action": "store", "content": "the same", "filename": "a.txt", "metadata": {"owner": "a"}})
    two = run("storage", input={"action": "store", "content": "the same", "filename": "b.txt", "metadata": {"owner": "b"}})
    assert one["file_id"] != two["file_id"]
    assert run("storage", input={"action": "delete", "file_id": two["file_id"]})["deleted"]
    left = run("storage", input={"action": "retrieve", "file_id": one["file_id"]})
    assert (left["content"], left["filename"], left["metadata"]) == ("the same", "a.txt", {"owner": "a"})


def test_storage_the_program_names_the_folder_and_a_request_does_not(data_dir, tmp_path):
    mine = run("storage", data_dir="cust_a", input={"action": "store", "content": "x"})
    assert (data_dir / "storage" / "cust_a" / mine["file_id"]).is_file()
    assert run("storage", data_dir="cust_b", input={"action": "list"})["count"] == 0
    refused("storage", "data_dir", input={"action": "list", "data_dir": "cust_a"})
    refused("storage", "data_dir", data_dir="cust_b", input={"action": "list", "data_dir": "cust_a"})
    refused("storage", "below the block's own", data_dir=str(tmp_path / "else"), input={"action": "store", "content": "x"})


# -- estate_registry ----------------------------------------------------------

def test_estate_registry_four_writers_lose_nothing(data_dir):
    code = ("import sys; sys.path.insert(0, sys.argv[1]); from tests.older.test_share_2 import run\n"
            "for i in range(25): run('estate_registry', store_dir=sys.argv[3], input={'action': 'create', 'id': f'{sys.argv[2]}-{i}'})")
    folder = data_dir / "estate"
    writers = [subprocess.Popen([sys.executable, "-c", code, str(ROOT), str(n), str(folder)], cwd=ROOT, stderr=subprocess.PIPE, text=True) for n in range(4)]
    failed = [w.communicate()[1] for w in writers]
    assert [w.returncode for w in writers] == [0, 0, 0, 0], failed
    assert len(run("estate_registry", store_dir=str(folder), input={"action": "list"})["records"]) == 100


def test_estate_registry_a_request_names_no_folder(tmp_path):
    refused("estate_registry", "store_dir", input={"action": "create", "id": "x", "store_dir": str(tmp_path / "theirs")})
    refused("estate_registry", "action", action="list", input={"action": "create", "id": "x"})
    assert run("estate_registry", action="list", input={"id": "x"})["records"] == []


# -- mep_review_ledger --------------------------------------------------------

def test_mep_review_ledger_approves_what_was_loaded_and_only_that():
    assert run("mep_review_ledger", input={"action": "load_clashes", "ledger": "tower/L1", "clashes": [{"id": "c1", "state": "verified"}]})["loaded"] == 1
    run("mep_review_ledger", input={"action": "load_clashes", "ledger": "clinic/L2", "clashes": [{"id": "c1", "state": "verified"}, {"id": "c2", "state": "verified"}]})
    assert run("mep_review_ledger", input={"action": "approve", "ledger": "tower/L1"})["review"]["clashes_merged"] == 1
    refused("mep_review_ledger", "nothing to approve", input={"action": "approve", "ledger": "tower/L1"})
    assert run("mep_review_ledger", input={"action": "reject", "ledger": "clinic/L2"})["review"]["clashes_reopened"] == 2


def test_mep_review_ledger_writes_only_in_the_programs_folder(data_dir, tmp_path):
    def package(path):
        path.parent.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("t/markup.bcf", "<Markup><Topic><Title>g1 vs g2</Title></Topic></Markup>")
        return path.read_bytes()
    outside, before = tmp_path / "out.bcfzip", package(tmp_path / "out.bcfzip")
    pairs = [{"gids": ["g1", "g2"], "verification": "conditional"}]
    refused("mep_review_ledger", "folder the program named", input={"action": "annotate_bcf", "path": str(outside), "by_pair": pairs})
    assert outside.read_bytes() == before
    package(data_dir / "in.bcfzip")
    assert run("mep_review_ledger", input={"action": "annotate_bcf", "path": "in.bcfzip", "by_pair": pairs})["annotated"] == 1
    assert run("mep_review_ledger", input={"action": "annotate_bcf", "path": "in.bcfzip", "by_pair": []})["without_a_match"] == 1


def test_mep_review_ledger_calls_nothing_verified_that_nobody_verified():
    refused("mep_review_ledger", "no verification", input={"action": "verification_of", "verdict": "rejected"})
    done = run("mep_review_ledger", input={"action": "enrich_change_set", "change_set": {"entries": [{"clash_id": "c9"}]}, "by_clash": {}})
    assert done["change_set"]["verification_summary"]["fully_verified"] == 0


# -- mep_zoning ---------------------------------------------------------------

def elements(count, step):
    return [{"global_id": f"e{i}", "level": "L1", "system": "duct", "bbox": [i * step, 0, 0, i * step + 0.1, 0.1, 0.1]} for i in range(count)]


def test_mep_zoning_the_limit_beside_the_input_holds():
    zones = run("mep_zoning", max_elements=10, input={"action": "plan_zones", "elements": elements(40, 1.0)})
    assert zones["count"] >= 4 and all(z["element_count"] <= 10 for z in zones["zones"]) and zones["over_limit"] == []
    refused("mep_zoning", "max_elements", max_elements=10, input={"elements": elements(40, 1.0), "max_elements": 400})


def test_mep_zoning_names_a_cell_above_the_limit():
    zones = run("mep_zoning", max_elements=10, input={"elements": elements(40, 0.01)})
    assert zones["over_limit"] == [zones["zones"][0]["zone_key"]] and "note" in zones


# -- zone_resolver ------------------------------------------------------------

GOOD = {"passed": True}
CLASH = {"id": "c1", "clash_key": "K1", "kind": "clearance", "rule_id": "r1", "required_gap_mm": 100, "a_gid": "g1", "b_gid": "g2", "zone_gids": ["g1"]}
ELEMENTS = {"g1": {"discipline": "mechanical", "bbox": [0, 0, 0, 1, 1, 1]}, "g2": {"discipline": "mechanical", "bbox": [0, 0, 2, 1, 1, 3]}}


def move(*passed):
    return [{"vector_mm": [0, 0, -500], "monitors": {name: GOOD for name in passed}}]


def test_zone_resolver_the_programs_monitors_hold():
    three = ["geometry", "boundary", "integrity"]
    call = {"action": "resolve", "zone_key": "z1", "clash": CLASH, "elements": ELEMENTS}
    refused("zone_resolver", "monitors", monitors=three, input={**call, "candidates": move("own"), "monitors": ["own"]})
    refused("zone_resolver", "cannot leave out", input={**call, "candidates": move("geometry"), "monitors": ["geometry"]})
    refused("zone_resolver", "fire", monitors=[*three, "fire"], input={**call, "candidates": move(*three)})
    assert run("zone_resolver", action="committed", input={})["result"]["count"] == 0


def test_zone_resolver_what_was_committed_is_known_and_a_refused_run_leaves_nothing():
    call = {"zone_key": "z1", "elements": ELEMENTS, "candidates": move("geometry", "boundary", "integrity")}
    assert run("zone_resolver", input={**call, "action": "resolve", "clash": CLASH})["result"]["verdict"] == "verified"
    assert run("zone_resolver", input={"action": "committed", "zone_key": "z1"})["result"]["count"] == 1
    refused("zone_resolver", "unknown clash owner", input={**call, "action": "run", "clashes": [{**CLASH, "severity_mm": 9}, {**CLASH, "id": "c2", "owner": "x"}]})
    assert run("zone_resolver", input={"action": "committed"})["result"]["count"] == 1


# -- scim_provisioning --------------------------------------------------------

def test_scim_provisioning_knows_its_providers_each_customers_apart():
    provider = {"name": "azure", "auth_type": "bearer_token", "bearer_token": "not-a-real-one", "scim_base_url": "https://a.example"}
    run("scim_provisioning", tenant_id="a", input={"action": "register", "provider": provider})
    run("scim_provisioning", tenant_id="b", input={"action": "register", "provider": {**provider, "scim_base_url": "https://b.example"}})
    listed = run("scim_provisioning", tenant_id="a", input={"action": "list"})
    assert [p["scim_base_url"] for p in listed["providers"]] == ["https://a.example"] and "not-a-real-one" not in json.dumps(listed)
    assert run("scim_provisioning", tenant_id="a", input={"action": "record_sync", "name": "azure", "status": "failed"})["provider"]["last_sync_status"] == "failed"
    refused("scim_provisioning", "tenant_id", tenant_id="a", input={"action": "list", "tenant_id": "b"})


# -- finance_planning ---------------------------------------------------------

def test_finance_planning_a_budget_can_be_locked_later():
    made = run("finance_planning", tenant_id="t1", input={"action": "create_budget", "amount": "1000.00", "currency_code": "AED"})["budget"]
    assert run("finance_planning", tenant_id="t1", approved=True, input={"action": "lock_budget", "budget_id": made["id"]})["budget"]["status"] == "locked"
    new = run("finance_planning", tenant_id="t1", input={"action": "update_budget", "budget_id": made["id"], "amount": "1200"})["budget"]
    assert (new["version"], new["currency_code"], new["id"] != made["id"]) == (2, "AED", True)


def test_finance_planning_no_request_approves_itself_or_sees_anothers():
    made = run("finance_planning", tenant_id="t1", input={"action": "create_budget", "amount": "5", "currency_code": "USD"})["budget"]
    refused("finance_planning", "a request cannot", tenant_id="t1", input={"action": "lock_budget", "budget_id": made["id"], "approved": True})
    refused("finance_planning", "not found", tenant_id="t2", approved=True, input={"action": "lock_budget", "budget_id": made["id"]})
    refused("finance_planning", "currency_code", tenant_id="t1", input={"action": "create_budget", "amount": "5"})
    refused("finance_planning", "decimal", tenant_id="t1", input={"action": "update_budget", "budget_id": made["id"], "amount": "much"})
    assert run("finance_planning", tenant_id="t2", input={"action": "list_budgets"})["count"] == 0


# -- governance_gate ----------------------------------------------------------

def test_governance_gate_a_request_can_be_approved_later():
    what = {"tenant_id": "t1", "action_type": "budget_lock", "target_id": "b1"}
    run("governance_gate", **what, input={"action": "create_request", "requester_id": "u1"})
    refused("governance_gate", "pending", **what, input={"action": "require_approved"})
    refused("governance_gate", "self-approval", **what, input={"action": "approve", "approver_id": "u1"})
    run("governance_gate", **what, input={"action": "approve", "approver_id": "u2"})
    assert run("governance_gate", **what, input={"action": "require_approved"})["approved"] is True


def test_governance_gate_tenants_are_apart():
    run("governance_gate", input={"action": "create_request", "tenant_id": "a|b", "action_type": "c", "target_id": "d", "requester_id": "u"})
    refused("governance_gate", "no_request", input={"action": "require_approved", "tenant_id": "a", "action_type": "b|c", "target_id": "d"})
    refused("governance_gate", "tenant_id", input={"action": "list_requests"})
    assert run("governance_gate", input={"action": "list_requests", "tenant_id": "a"})["requests"] == []


# -- sub_agent_runtime --------------------------------------------------------

def test_sub_agent_runtime_the_cap_fills_and_is_the_programs():
    task = {"action": "spawn", "payload": {"task": "t"}}
    first = run("sub_agent_runtime", max_processes=2, input=task)
    assert first["process_started"] is False  # it admits; it starts nothing
    second = run("sub_agent_runtime", max_processes=2, input=task)
    refused("sub_agent_runtime", "cap reached.*2", max_processes=2, input=task)
    run("sub_agent_runtime", input={"action": "reap", "agent_id": first["agent_id"]})
    third = run("sub_agent_runtime", max_processes=2, input=task)
    assert len({first["agent_id"], second["agent_id"], third["agent_id"]}) == 3
    assert run("sub_agent_runtime", input={"action": "running"})["count"] == 2


def test_sub_agent_runtime_a_cap_of_none_and_a_request_that_raises_it():
    task = {"action": "spawn", "payload": {"task": "t"}}
    refused("sub_agent_runtime", "cap reached", max_processes=0, input=task)
    for _ in range(8):
        run("sub_agent_runtime", input={**task, "max_processes": 1000})
    refused("sub_agent_runtime", "cap reached.*8", input={**task, "max_processes": 1000})


# -- verified_outcome_learning ------------------------------------------------

def test_verified_outcome_learning_the_profile_is_there_later_and_counts_once():
    event = {"action": "record", "project_id": "p", "module": "demand_reorder", "payload": {"sku": "s", "lead_time_days": 3}, "verified_by": "u"}
    assert run("verified_outcome_learning", tenant_id="t", input={**event, "verification_status": "verified"})["applied"]
    assert not run("verified_outcome_learning", tenant_id="t", input={**event, "verification_status": "verified"})["applied"]
    other = {**event, "payload": {"sku": "s2", "lead_time_days": 4}, "verification_status": "verified"}
    assert run("verified_outcome_learning", tenant_id="t", input=other)["applied"]
    assert len(run("verified_outcome_learning", tenant_id="t", input={"action": "profile"})["profile"]["module_events"]["demand_reorder"]) == 2
    assert run("verified_outcome_learning", tenant_id="u", input={"action": "profile"})["profile"] == {}


def test_verified_outcome_learning_what_nobody_verified_is_not_learned():
    event = {"action": "record", "tenant_id": "t", "project_id": "p", "module": "demand_reorder", "payload": {"sku": "s", "lead_time_days": 3}}
    assert run("verified_outcome_learning", input=event)["applied"] is False
    refused("verified_outcome_learning", "verified_by", input={**event, "verification_status": "verified"})


# -- rule_intent_router -------------------------------------------------------

def test_rule_intent_router_a_logged_message_can_be_corrected():
    logged = run("rule_intent_router", input={"action": "log", "chat_id": 7, "raw_message": "hm", "is_fallback": True})["log_id"]
    refused("rule_intent_router", "unknown_log_id", chat_id=8, input={"action": "correct", "log_id": logged, "corrected_intent": "news"})
    run("rule_intent_router", chat_id=7, input={"action": "correct", "log_id": logged, "corrected_intent": "news"})
    assert run("rule_intent_router", input={"action": "missed"})["rows"][0]["user_corrected_intent"] == "news"


def test_rule_intent_router_a_message_it_did_not_catch_and_one_it_only_matched():
    refused("rule_intent_router", "log_id", input={"action": "route", "text": "what is the meaning of all this, please, today?"})
    assert run("rule_intent_router", input={"action": "missed"})["total"] == 1
    matched = run("rule_intent_router", input={"text": "do NOT tell me when AAPL is above 200"})
    assert "not the meaning" in matched["basis"] and matched["text"].startswith("do NOT")


# -- prediction_accuracy_tracker ----------------------------------------------

SERIES = [{"ticker": "AA", "score": 80, "price": 1}, {"ticker": "BB", "score": 80, "price": 9}, {"ticker": "AA", "score": 90, "price": 2}, {"ticker": "BB", "score": 10, "price": 3}]


def test_prediction_accuracy_tracker_does_the_action_beside_the_input():
    found = run("prediction_accuracy_tracker", action="ticker", ticker="AA", input={"series": SERIES})
    assert (found["samples"], found["accuracy"]) == (2, {"evaluated": 1, "hits": 1, "hitRate": 1.0})  # AA's rows, not BB's
    refused("prediction_accuracy_tracker", "action", action="market", input={"action": "ticker", "ticker": "AA", "series": SERIES})
    refused("prediction_accuracy_tracker", "at least one", action="market", input={"series": []})
