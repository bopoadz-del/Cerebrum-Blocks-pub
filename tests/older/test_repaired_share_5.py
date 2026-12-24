"""What an independent certifier found wrong in these blocks stays repaired. Each call goes through the block's own adapter."""

from __future__ import annotations

import importlib.util
import math
import threading
import time
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    (tmp_path / "data").mkdir()
    monkeypatch.delenv("LOCAL_DRIVE_ROOT", raising=False)
    return tmp_path / "data"


def run(block, *given, **said):
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    if given:
        said["input"] = given[0]
    return module.run(**said)


def refused(block, *given, **said):
    with pytest.raises(RuntimeError) as why:
        run(block, *given, **said)
    return str(why.value)


def test_a_file_only_the_input_names_is_opened_only_in_the_product_s_folder(tmp_path, folder):
    outside = tmp_path / "secret.csv"
    outside.write_text("Description,Qty,Rate\nSalary,1,999\n")
    assert "outside the folder" in refused("boq_processor", {"file_path": str(outside)})
    assert run("boq_processor", {}, file_path=str(outside))["item_count"] == 1
    assert "outside the folder" in refused("safety_world_detector", {"file_path": str(outside)})


def test_a_bill_whose_items_stand_under_their_category_is_read(folder):
    from openpyxl import Workbook
    book = Workbook()
    book.active.title = "Summary"
    for row in (["No.", "Description", "Amount"], [1, "Bill 1", 0]):
        book["Summary"].append(row)
    bill = book.create_sheet("Bill")
    for row in (["No.\nStt", "Category\nNhom", "Unit\nDon vi", "Quantity/unit\nSL", "Total quantity\nTong", "Unit Price\nGia", "Amount\nTien"],
                [1, "Sofa", "pcs", 1, 7, 100, 700]):
        bill.append(row)
    book.save(folder / "b.xlsx")
    told = run("boq_processor", {"file_path": "b.xlsx"})
    assert told["sheet"] == "Bill" and told["sheets_not_read"] == ["Summary"] and told["status"] == "partial"
    assert (told["line_items"][0]["description"], told["line_items"][0]["quantity"], told["total_cost"]) == ("Sofa", 7.0, 700.0)


def test_a_request_does_not_change_what_the_product_said_by_the_field_s_other_name():
    said = {"product_type": "life_fyc", "premium": 1000, "agent_level": "senior"}
    assert "not the request's" in refused("agency_commission_engine", {"annualized_premium": 1000000}, **said)
    assert "not the request's" in refused("agency_commission_engine", {"schedule_key": "pc_new"}, **said)
    assert run("agency_commission_engine", {"annualized_premium": 1000, "line_of_business": "life"}, **said)["total_commission"] == 900.0
    assert "not the request's" in refused("agency_commission_engine", {"issue_date": "2025-02-01"}, operation="apply_chargeback", product_type="pc_new",
                                          original_commission=1000, effective_date="2026-01-01", cancellation_date="2026-01-11")


def test_nothing_looked_through_is_not_clean():
    for text in (None, "  ", 5):
        assert "needs text" in refused("level_certifier", {"action": "scan_canary", "text": text, "canaries": ["X"]})
    assert "a list" in refused("level_certifier", {"action": "scan_canary", "text": "clean", "canaries": "LVL"})
    assert "no env var name" in refused("subprocess_env_guard", {"action": "audit", "names": [None, "PATH"]})
    assert run("subprocess_env_guard", {"action": "classify", "name": "NPM_CONFIG__AUTHTOKEN"})["result"]["secret"] is True


def test_a_gap_that_is_no_number_is_no_rule_and_no_judgment():
    rule = {"rule_id": "R", "system_a": "a", "system_b": "b", "min_gap_mm": 100, "precedence": "code", "source": {"doc": "d", "clause": "1", "text_hash": "h"}}
    found = {"kind": "clearance", "category_a": "a", "category_b": "b", "distance_m": math.nan}
    assert "no number" in refused("clearance_rules", {"action": "evaluate", "findings": [found], "rules": [{**rule, "min_gap_mm": "nan"}]})
    told = run("clearance_rules", {"action": "evaluate", "findings": [found], "rules": [rule]})
    assert told["judged"] == 0 and "not a number" in told["not_judged"][0]["why"]


def test_every_call_is_counted_and_how_many_are_scored():
    run("monitoring", {"provider": "n"}, action="add_provider")
    for n in range(12):
        run("monitoring", {"provider": "n", "latency_ms": 10, "success": n > 4}, action="record_call")
    row = run("monitoring", action="leaderboard", window_size=5)["leaderboard"][0]
    assert (row["total_calls"], row["calls_scored"], row["error_rate_percent"]) == (12, 5, 0.0)


def test_a_vector_of_unknown_origin_is_not_compared_with_an_embedded_text():
    run("vector", {"action": "add", "id": "own", "embedding": [1.0] * 384}, collection="mix")
    assert "mean nothing together" in refused("vector", {"action": "search", "query": "raft slab", "threshold": -1}, collection="mix")


def test_what_is_kept_is_there_at_the_next_call_and_is_each_user_s_own():
    run("agency_hierarchy", {"operation": "upsert_node", "node": {"id": "c1", "role": "carrier", "name": "Gulf"}})
    assert run("agency_hierarchy", {"operation": "path_to_root", "node_id": "c1"})["count"] == 1
    assert "operation is required" in refused("agency_hierarchy", None)
    run("dashboard", {"action": "add_widget", "widget_id": "w1", "title": "Costs"}, user_id="alice")
    assert run("dashboard", {"action": "list_widgets"}, user_id="bob")["count"] == 0
    refused("dashboard", {"action": "remove_widget", "widget_id": "w1"}, user_id="bob")
    assert run("dashboard", {"action": "list_widgets"}, user_id="alice")["count"] == 1


def test_a_worker_s_new_details_count_and_skills_are_a_list():
    assert "list of texts" in refused("dispatch_matching", {"operation": "register_job", "job_id": "J", "required_skills": "welding"})
    assert "distance_km" in refused("dispatch_matching", {"operation": "register_job", "job_id": "J", "distance_km": -30})
    run("dispatch_matching", {"operation": "register_worker", "worker_id": "B", "skills": ["plumbing"]})
    told = run("dispatch_matching", {"operation": "register_worker", "worker_id": "B", "skills": ["welding"], "capacity": 5})
    assert (told["skills"], told["capacity"], told["changed"]) == (["welding"], 5, ["skills", "capacity"])


def test_a_request_is_woken_by_an_answer_from_another_thread():
    run_bus = _one_adapter("event_bus")

    def later(event):
        threading.Thread(target=lambda: (time.sleep(0.2), run_bus(input={"correlation_id": event["correlation_id"], "response": {"y": 3}}, action="respond"))).start()

    run_bus(action="subscribe", topic="request.slow", handler=later)
    begun = time.monotonic()
    assert run_bus(input={"target_block": "slow"}, action="request", default_timeout=8)["response"] == {"y": 3}
    assert time.monotonic() - begun < 4


def _one_adapter(block):
    spec = importlib.util.spec_from_file_location(f"one_{block}", ROOT / "block_registry" / block / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


def test_one_call_can_raise_the_threshold_and_not_lower_it():
    run("cerebrum_self_healing", {"action": "enable_auto_heal", "enabled": True})
    ask = {"action": "handle_error", "error_event": {"event_id": "e"}, "patch": {"success": True, "confidence": 0.9}, "auto_apply": True}
    assert run("cerebrum_self_healing", ask)["may_apply"] is True
    assert "may_apply" not in run("cerebrum_self_healing", ask, threshold=0.95)
    assert "cannot lower" in refused("cerebrum_self_healing", {**ask, "threshold": 0.1})
    assert "true or false" in refused("cerebrum_self_healing", {**ask, "auto_apply": "false"})


def test_many_reviews_of_one_pair_are_flagged():
    for n in range(4):
        run("review_reputation", {"operation": "submit", "reviewer": "fan", "reviewee": "x", "task_id": n, "rating": 4 + n % 2})
    assert run("review_reputation", {"operation": "fraud_weight", "reviewee": "x"})["flags"] == ["same_pair_repeat"]
    assert "rating" in refused("review_reputation", {"operation": "submit", "reviewer": "a", "reviewee": "x", "task_id": 9, "rating": "nan"})


def test_a_write_that_fails_leaves_the_old_file(folder):
    (folder / "keep.txt").write_text("the only copy")
    refused("local_drive", {"operation": "write", "file_path": "keep.txt", "content": "new \ud800 text"})
    assert (folder / "keep.txt").read_text() == "the only copy" and [p.name for p in folder.iterdir()] == ["keep.txt"]


def test_an_alert_without_a_quote_and_a_wrong_condition_are_told():
    told = run("market_data", {"alerts": [{"ticker": "MSFT", "condition": "ABOVE", "value": 1}], "quotes": {"AAPL": 2}}, action="evaluate_alerts")
    assert told["without_a_quote"] == ["MSFT"] and told["count"] == 0
    assert "no condition" in refused("market_data", {"alerts": [{"ticker": "A", "condition": "HIGHER", "value": 1}], "quotes": {"A": 2}})


def test_null_is_nobody():
    producer = {"producer_id": "p", "name": None, "agency_id": "a", "status": "active"}
    assert "name is required" in refused("producer_record", {"producer": producer}, operation="upsert")
    assert "base_agent_id" in refused("hat_framework", {"manifest": {"id": "h", "kind": "hat", "base_agent_id": None}}, action="register")
    assert "required" in refused("evidence_chain", {"action": "record", "tenant_id": " ", "action_type": " ", "principal_id": " "})
    assert "message required" in refused("error_tracking", {"action": "capture_message", "message": "   "})


def test_what_does_not_fit_is_kept_named_or_refused():
    told = run("power_bi_connector", {"action": "normalize", "records": [{"total_sales": 5000, "currency": "USD"}]})
    assert told["records"][0]["other"] == {"currency": "USD"}
    assert "none of the fields" in refused("power_bi_connector", {"action": "normalize", "records": [{"a": 1}]})
    assert "32767" in refused("power_bi_connector", {"action": "export_xlsx", "rows": [{"text": "x" * 40000}]})
    assert "empty" in refused("mep_zoning", {"elements": []})
    told = run("mep_zoning", {"action": "buffer_gids", "plan": {"element_gids": ["a"]}, "elements_by_id": {"a": {"id": "a", "bbox": [0, 0, 0, 1, 1, 1]}, "g": {"id": "g"}}})
    assert told["without_box"] == ["g"]


@pytest.mark.parametrize("action", ["tender_bid_analysis", "esg_sustainability_report", "as_built_deviation_report", "progress_tracker", "cost_estimate"])
def test_construction_makes_no_figures_up(action):
    refused("construction", {}, action=action)
