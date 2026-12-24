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


# -- billing ------------------------------------------------------------------

RATES = {"chat": {"price": "0.002", "currency": "USD", "per_tokens": 1000}}


def test_billing_what_was_bought_and_used_is_known_later():
    run("billing", input={"action": "record_purchase", "api_key": "key-of-a", "block_id": "pdf"})
    assert run("billing", input={"action": "check_purchase", "api_key": "key-of-a", "block_id": "pdf"})["purchased"] is True
    assert run("billing", input={"action": "check_purchase", "api_key": "key-of-b", "block_id": "pdf"})["purchased"] is False
    used = run("billing", rates=RATES, input={"action": "record_usage", "api_key": "key-of-a", "block": "chat", "tokens": 5000})
    assert used["cost"]["amount"] == "0.010" and used["cost"]["currency"] == "USD"  # one cent, as the rate says
    assert run("billing", rates=RATES, input={"action": "record_usage", "api_key": "key-of-a", "block": "chat", "tokens": 5000})["today"]["cost"] == {"USD": "0.020"}
    quota = run("billing", free_tier_requests=2, input={"action": "check_quota", "api_key": "key-of-a"})
    assert (quota["used"], quota["limit"], quota["exceeded"]) == (2, 2, True)


def test_billing_makes_up_no_price_and_writes_down_no_key(data_dir):
    used = run("billing", input={"action": "record_usage", "api_key": "key-of-a", "block": "ocr", "tokens": 10})
    assert used["cost"] is None and "no rate" in used["note"]
    assert b"key-of-a" not in (data_dir / "kept" / "billing.db").read_bytes()
    refused("billing", "rates", input={"action": "record_usage", "api_key": "a", "block": "chat", "tokens": 1, "rates": RATES})
    refused("billing", "plan", input={"action": "check_quota", "api_key": "a", "plan": "enterprise"})
    refused("billing", "not configured", input={"action": "get_invoice", "customer_id": "c"})
    refused("billing", "tokens", input={"action": "record_usage", "api_key": "a", "tokens": -5})


# -- distribution_analytics ---------------------------------------------------

def row(premium, **more):
    return {"policy_no": f"P{premium}", "producer_code": "B1", "channel": "broker", "period": "2026-01", "premium": premium, **more}


@pytest.mark.parametrize("rows", [
    [row(1000, currency="AED"), row(1000, currency="USD")], [row("AED 1,000"), row("$1,000")], [row("1,000 AED"), row(1000, currency_code="USD")],
])
def test_distribution_analytics_adds_no_two_currencies(rows):
    found = run("distribution_analytics", action="summary", input={"rows": rows})
    assert {c: v["metrics"]["total_gwp"] for c, v in found["by_currency"].items()} == {"AED": 1000.0, "USD": 1000.0}
    assert "metrics" not in found and found["record_count"] == 2


def test_distribution_analytics_asks_for_its_targets_and_reads_no_multiplier_as_a_figure():
    rows = [row(1000, currency="AED", commission=100), row(3000, currency="AED")]
    refused("distribution_analytics", "targets", action="benchmark", input={"rows": rows})
    found = run("distribution_analytics", action="benchmark", input={"rows": rows}, benchmarks={"commission_ratio": 0.12})
    assert found["comparisons"]["commission_ratio"]["actual"] == 0.1  # over the row that states one
    assert found["comparisons"]["retention_proxy"]["benchmark"] is None and found["metrics"]["currency"] == "AED"
    bad = run("distribution_analytics", input={"rows": [row(1000), row("1.2m"), row("AED 5", currency="USD")]})
    assert (bad["record_count"], bad["skipped_count"], bad["metrics"]["currency"]) == (1, 2, "not stated")


# -- finance_saas_metrics, finance_canonical_model ----------------------------

def contract(number, currency, **more):
    return {"contract_id": f"C{number}", "customer_id": "A", "start_date": "2026-01-01", "term_months": 12, "mrr": "100", "currency": currency, **more}


def test_finance_saas_metrics_does_what_the_program_said():
    refused("finance_saas_metrics", "operation", operation="calculate", input={"operation": "bridge", "opening_arr": 5})
    refused("finance_saas_metrics", "one field by two names", action="calculate", input={"operation": "bridge", "opening_arr": 5})
    assert run("finance_saas_metrics", action="bridge", input={"opening_arr": 5, "currency": "aed"})["currency"] == "AED"
    refused("finance_saas_metrics", "Unknown operation", operation="other", input={})


def test_finance_saas_metrics_adds_no_two_currencies_and_assumes_no_term():
    two = [contract(1, "USD"), contract(2, "AED")]
    refused("finance_saas_metrics", "Multiple currencies", input={"contracts": two, "as_of": "2026-07-01"})
    found = run("finance_saas_metrics", allow_multi_currency_native=True, input={"contracts": two, "as_of": "2026-07-01"})
    assert found["totals"] is None and found["totals_by_currency"]["AED"]["mrr"] == "100.0000"
    unsaid = run("finance_saas_metrics", input={"contracts": [contract(1, "USD", term_months=None), contract(2, "USD", mrr=None, amount=50)], "as_of": "2026-07-01"})
    assert [e["message"] for e in unsaid["errors"]] == ["end_date or term_months is required", "billing_frequency is required with a recurring_amount"]


def test_finance_canonical_model_does_what_the_program_said():
    record = {"record_type": "gl_entry", "record_id": "1"}
    refused("finance_canonical_model", "operation", operation="validate_record", input={"operation": "schema", "record": record})
    refused("finance_canonical_model", "two names", action="validate_record", input={"operation": "schema", "record": record})
    assert run("finance_canonical_model", action="validate_record", input={"record": record})["valid"] is False
    refused("finance_canonical_model", "nothing was validated", operation="validate_dataset", input={"records": []})


# -- cache_manager ------------------------------------------------------------

def scope(tenant):
    return {"tenant_id": tenant, "project_id": "p", "source_class": "s"}


def test_cache_manager_gives_back_what_was_set_until_its_time_is_over(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    run("cache_manager", **scope("a"), action="set", input={"key": "k", "value": 0, "ttl": 50})
    assert run("cache_manager", **scope("a"), action="get", input={"key": "k"})["value"] == 0
    assert "DATA_DIR" in run("cache_manager", action="stats", input={})["note"]
    import time as clock
    later = clock.time() + 60
    monkeypatch.setattr("app.blocks.cache_manager.time.time", lambda: later)
    assert run("cache_manager", **scope("a"), action="get", input={"key": "k"})["found"] is False


def test_cache_manager_one_tenant_clears_only_her_own(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    for tenant in ("a", "b"):
        run("cache_manager", **scope(tenant), action="set", input={"key": "k", "value": tenant})
    refused("cache_manager", "tenant_id", action="flush", input={})
    assert run("cache_manager", tenant_id="a", action="flush", input={})["entries_cleared"] == 1
    assert run("cache_manager", **scope("b"), action="get", input={"key": "k"})["value"] == "b"


# -- dispute_resolution -------------------------------------------------------

DISPUTE = {"dispute_id": "d1", "task_id": "t1", "claimant": "a", "claim_type": "quality", "parties": ["a", "b"]}


def test_dispute_resolution_an_opened_dispute_is_there_later():
    run("dispute_resolution", input={"operation": "open", **DISPUTE})
    assert run("dispute_resolution", input={"operation": "add_evidence", "dispute_id": "d1", "party": "b", "digest": "x"})["evidence_count"] == 1
    refused("dispute_resolution", "escalate_too_early", escalate_after_steps=10, input={"operation": "escalate", "dispute_id": "d1", "step": 5})
    run("dispute_resolution", input={"operation": "resolve", "dispute_id": "d1", "resolution": "released", "reason": "r"}, platform="platform")
    assert run("dispute_resolution", input={"operation": "open", **DISPUTE})["state"] == "resolved"
    refused("dispute_resolution", "dispute_id_in_use", input={"operation": "open", **DISPUTE, "task_id": "t2"})
    refused("dispute_resolution", "two names", operation="status", input={"action": "resolve", "dispute_id": "d1"})


# -- review_reputation --------------------------------------------------------

def test_review_reputation_knows_its_reviews_and_lets_them_age(monkeypatch):
    assert run("review_reputation", operation="score", input={"reviewee": "p"})["score"] is None
    run("review_reputation", input={"operation": "submit", "reviewer": "c", "reviewee": "p", "task_id": "t", "rating": 5})
    fresh = run("review_reputation", operation="score", input={"reviewee": "p"})
    assert fresh["review_count"] == 1 and fresh["score"] > 3.5
    refused("review_reputation", "operation", operation="score", input={"operation": "submit", "reviewer": "d", "reviewee": "p", "task_id": "t", "rating": 1})
    import time as clock
    later = clock.time() + 3650 * 86400
    monkeypatch.setattr("app.blocks.review_reputation.time.time", lambda: later)
    assert run("review_reputation", operation="score", input={"reviewee": "p"})["score"] == pytest.approx(3.0, abs=0.01)


# -- error_tracking -----------------------------------------------------------

def test_error_tracking_an_issue_can_be_looked_up_later():
    first = run("error_tracking", input={"action": "capture_exception", "exception": "disk 7 is full", "exc_type": "OSError"})
    again = run("error_tracking", input={"action": "capture_exception", "exception": "disk 8 is full", "exc_type": "OSError"})
    assert again["issue_id"] == first["issue_id"] and again["new_issue"] is False
    assert run("error_tracking", action="get_issue", input={"issue_id": first["issue_id"]})["issue"]["event_count"] == 2
    assert run("error_tracking", action="get_stats", input={"period": "1h"})["total_events"] == 2
    run("error_tracking", action="resolve_issue", input={"issue_id": first["issue_id"]})
    assert run("error_tracking", action="get_issues", input={"status": "open"})["matching"] == 0


def test_error_tracking_says_no_alert_that_was_not_sent_and_no_crumb_that_was_not_kept():
    for _ in range(10):
        last = run("error_tracking", input={"action": "capture_exception", "exception": "x"})
    assert (last["alert_due"], last["alert_sent"]) == (True, False)
    refused("error_tracking", "nothing was added", input={"action": "add_breadcrumb", "message": "m"})
    refused("error_tracking", "exception required", input={"action": "capture_exception"})


# -- hr_v2, oil_gas_v2, hotel_v2 ----------------------------------------------

def test_hr_v2_an_amount_keeps_its_currency_and_what_it_is_per():
    text = "Salary $25,000 per month. Salary $25,000 per year. Bonus AED 1.2 million annually. Housing 40,000 SAR."
    found = run("hr_v2", input=text)["entities"]["salary_figures"]
    assert [(f["amount"], f["currency"], f.get("per")) for f in found] == [
        (25000.0, "USD", "month"), (25000.0, "USD", "year"), (1200000.0, "AED", "year"), (40000.0, "SAR", None)]


def test_oil_gas_v2_a_figure_is_whole_and_keeps_its_unit():
    text = "Depth 10,000 ft and depth 10,000 m, 3,250.5 m TVD. Pressure 5000 psi and 5000 bar. Heat 90 °C, 90 °F. A 9 mm bit."
    found = run("oil_gas_v2", input=text)["entities"]
    assert [(f["amount"], f["unit"], f.get("along")) for f in found["depths"]] == [(10000.0, "ft", None), (10000.0, "m", None), (3250.5, "m", "TVD")]
    assert [(f["amount"], f["unit"]) for f in found["pressures"]] == [(5000.0, "psi"), (5000.0, "bar")]
    assert [f["value"] for f in found["temperatures"]] == ["90 °C", "90 °F"]


def test_hotel_v2_names_the_currency_and_assumes_none():
    text = "Revenue report June 2026\nTotal revenue: AED 2,000,000\nRoom revenue: AED 1,500,000\nRooms sold: 3,000\nAvailable room nights: 5,000\n"
    found = run("hotel_v2", input=text)
    assert found["financials"]["total_revenue"] == 2000000.0 and found["financials"]["currency"] == "AED"
    assert (found["metrics"]["revpar"]["value"], found["metrics"]["revpar"]["unit"]) == (300.0, "AED")
    bare = run("hotel_v2", input=text.replace("AED ", ""))
    assert bare["metrics"]["revpar"]["unit"] == "not stated" and bare["financials"]["currency"] == "not stated"
    assert run("hotel_v2", input=text.replace("AED ", ""), currency="OMR")["metrics"]["adr"]["unit"] == "OMR"


def test_hotel_v2_works_out_no_margin_from_two_currencies():
    text = "Revenue report\nTotal revenue: AED 2,000,000\nGross operating profit: USD 500,000\n"
    found = run("hotel_v2", input=text)
    assert found["metrics"]["gop_margin"]["value"] is None


@pytest.mark.parametrize("block,line,kind", [
    ("hr_v2", "Salary ${n},000 per month.\n", "salary_figures"), ("oil_gas_v2", "Depth {n} m.\n", "depths"), ("hotel_v2", "Room {n} clean.\n", "room_numbers")])
def test_the_v2_readers_leave_none_out_and_keep_no_rules_of_another(block, line, kind):
    text = "".join(line.replace("{n}", str(n)) for n in range(100, 180))
    first = run(block, input=text, custom_rules=[{"id": "mine", "type": "keyword", "keywords": ["100"], "pattern": "100"}])
    assert len(first["entities"][kind]) == 80 and first["custom_rule_hits"]
    assert run(block, input=text)["custom_rule_hits"] == []


# -- document_engine ----------------------------------------------------------

@pytest.fixture
def pdf(tmp_path):
    fitz = pytest.importorskip("fitz")
    def make(pages):
        doc = fitz.open()
        for words in pages:
            page = doc.new_page()
            if words:
                page.insert_text((72, 72), words)
        doc.save(tmp_path / "doc.pdf")
        return tmp_path / "doc.pdf"
    return make


def test_document_engine_says_what_a_damaged_file_lacks(pdf, tmp_path):
    whole = pdf([f"The contractor shall finish part {n}." for n in range(1, 9)])
    assert run("document_engine", input={}, pdf_path=str(whole))["complete"] is True
    half = tmp_path / "half.pdf"
    half.write_bytes(whole.read_bytes()[: whole.stat().st_size * 2 // 3])
    try:
        found = run("document_engine", input={}, pdf_path=str(half))
    except RuntimeError as said:
        assert "readable" in str(said)
    else:
        assert found["complete"] is False and "damaged" in found["parse_warnings"][0]
    junk = tmp_path / "junk.pdf"
    junk.write_text("password: not a pdf at all")
    refused("document_engine", "not a readable PDF", input={}, pdf_path=str(junk))
    seen = run("document_engine", input={}, pdf_path=str(pdf(["one", "", "three"])))
    assert seen["complete"] is False and "page(s) 2 of 3" in seen["parse_warnings"][0]


def test_document_engine_a_cell_keeps_its_currency_and_a_formula_without_a_result_is_named(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    for place, value, form in (("A1", 100, '"AED" #,##0'), ("A2", 100, "[$€-407] #,##0.00"), ("A3", 12, '0 "m3"'), ("A4", 0.125, "0.0%"), ("A5", 7, "General"), ("A6", 5, "#,##0_);(#,##0)")):
        book.active[place] = value
        book.active[place].number_format = form
    book.active["A7"] = "=A1*2"
    book.save(tmp_path / "b.xlsx")
    found = run("document_engine", input={}, xlsx_path=str(tmp_path / "b.xlsx"))
    assert found["raw_text"].split("---\n")[1].split("\n")[:6] == ["AED 100", "€ 100", "12 m3", "12.5%", "7", "5"]
    assert "A7" in found["parse_warnings"][0]
    whole = (tmp_path / "b.xlsx").read_bytes()
    (tmp_path / "half.xlsx").write_bytes(whole[: len(whole) // 2])
    refused("document_engine", "XLSX", input={}, xlsx_path=str(tmp_path / "half.xlsx"))
    assert run("document_engine", input={"bytes": whole})["documents_parsed"] == 1


def test_document_engine_reads_a_table_in_a_word_file_where_it_stands(tmp_path):
    docx = pytest.importorskip("docx")
    doc = docx.Document()
    doc.add_paragraph("before")
    table = doc.add_table(rows=1, cols=2)
    table.cell(0, 0).text, table.cell(0, 1).text = "Pump", "AED 900"
    doc.add_paragraph("after")
    doc.save(tmp_path / "w.docx")
    assert "before\nPump\tAED 900\nafter" in run("document_engine", input={}, docx_path=str(tmp_path / "w.docx"))["raw_text"]


def test_document_engine_opens_only_what_is_in_the_programs_folder(pdf, tmp_path, monkeypatch):
    path = pdf(["text of another"])
    monkeypatch.setenv("DOCUMENTS_DIR", str(tmp_path / "mine"))
    refused("document_engine", "not in the folder", input={"pdf_path": str(path)})
    monkeypatch.delenv("DOCUMENTS_DIR")  # DATA_DIR is the folder then
    refused("document_engine", "outside the folder", input={"pdf_path": str(path)})
    assert "text of another" in run("document_engine", input={"pdf": path.read_bytes()})["raw_text"]


def test_document_engine_weeks_are_weeks_and_nothing_is_bought_that_the_document_does_not_name():
    found = run("document_engine", input={"text": "The generator has a lead time of 20 weeks; the chiller has a lead time of 95 days, the UPS arrives in 9 weeks."})
    bought = {a["activity_name"]: a["duration"] for a in found["downstream"]["schedule_engine"]["procurement_activities"]}
    assert bought == {"Procure Generator": 140, "Procure Chiller": 95}


def test_document_engine_a_footer_of_a_word_file_is_in_the_text(tmp_path):
    docx = pytest.importorskip("docx")
    paper = docx.Document()
    paper.sections[0].footer.paragraphs[0].text = "All prices are in SAR."
    paper.add_paragraph("Raft 125000")
    paper.save(tmp_path / "f.docx")
    assert "[footer] All prices are in SAR." in run("document_engine", input={}, docx_path=str(tmp_path / "f.docx"))["raw_text"]


# -- settings -----------------------------------------------------------------

def test_a_setting_beside_the_input_holds_and_a_request_cannot_change_it(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    first, second = (run("error_tracking", alert_threshold=2, input={"action": "capture_exception", "exception": "x"}) for _ in range(2))
    assert (first["alert_due"], second["alert_due"]) == (False, True)
    refused("error_tracking", "alert_threshold", alert_threshold=2, input={"action": "capture_exception", "exception": "x", "alert_threshold": 99})
    assert run("cache_manager", **scope("a"), default_ttl=7, input={"action": "set", "key": "k", "value": 1})["ttl"] == 7
    run("review_reputation", input={"reviewer": "c", "reviewee": "p", "task_id": "t", "rating": 5, "age_days": 10})
    short, long = (run("review_reputation", half_life_days=days, input={"operation": "score", "reviewee": "p"})["score"] for days in (1, 1000))
    assert short < 3.1 < long
