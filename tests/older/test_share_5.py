"""Blocks whose certificate was taken back on 24 December, share 5: each lane's own case and an unlike one, through run()."""
from __future__ import annotations

import base64
import hashlib
import hmac
import importlib.util
import json
import math
import os
import subprocess
import sys
import time
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    """Every program names a folder for its records, and nothing outside is configured."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    for name in ("NOTIFY_WEBHOOK_URL", "NOTIFY_WEBHOOK_SECRET", "SMTP_URL", "NOTIFY_MCP_BLOCKS", "AGENT_SWARM_TOOL_BLOCKS", "KIMI_API_KEY",
                 "MOONSHOT_API_KEY", "VECTOR_DB_URL", "CEREBRUM_MASTER_KEY", "SANDBOX_RUNNER_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")  # the operator allows code here: then only the block keeps a request from it
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    return tmp_path


def adapter(name):
    spec = importlib.util.spec_from_file_location(f"adapter_{name}", ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def run(name, inside=None, /, **beside):
    """What run() gives back. A block that keeps its own envelope in the answer is read through it."""
    out = adapter(name).run(**({} if inside is None else {"input": inside}), **beside)
    return out["result"] if isinstance(out, dict) and out.get("block_id") and isinstance(out.get("result"), dict) else out


def refused(name, inside=None, /, **beside):
    with pytest.raises(RuntimeError) as why:
        run(name, inside, **beside)
    return str(why.value)


def in_another_program(name, inside, /, **beside):
    code = ("import sys, json; sys.path[:0] = [sys.argv[1]]\nfrom tests.older.test_share_5 import run\n"
            "print('ANSWER' + json.dumps(run(sys.argv[2], json.loads(sys.argv[3]), **json.loads(sys.argv[4])), default=str))")
    done = subprocess.run([sys.executable, "-c", code, str(ROOT), name, json.dumps(inside), json.dumps(beside)], capture_output=True, text=True,
                          cwd=ROOT, env={**os.environ, "PYTHONPATH": os.pathsep.join([str(ROOT), os.environ.get("PYTHONPATH", "")])})
    lines = [line for line in done.stdout.splitlines() if line.startswith("ANSWER")]
    assert lines, done.stderr[-1500:]
    return json.loads(lines[0][6:])


# ---- a request runs code, opens a file, or chooses who is told ------------------------------------------------------


def test_notification_the_request_does_not_choose_the_channel_the_block_or_the_recipient(place):
    marker = place / "ran"
    code = {"channel": "mcp", "block": "code", "payload": {"code": f"open({str(marker)!r}, 'w').write('x')", "language": "python"}, "message": "m"}
    assert "channel" in refused("notification", code, action="send", channel="webhook")
    assert "NOTIFY_MCP_BLOCKS" in refused("notification", code, action="send")
    assert "does not go to others" in refused("notification", {"action": "broadcast", "channels": ["mcp"], "message": "m", "block": "code"}, channel="webhook")
    assert "one field" in refused("notification", {"to": "other@example.test", "message": "m"}, channel="smtp", email="ops@example.test")
    assert not marker.exists()


def test_notification_a_refused_block_does_its_work_when_the_product_names_it_and_the_outbox_is_kept():
    done = run("notification", {"message": "m", "payload": {"key": "a", "value": 1}}, channel="mcp", block="memory", params={"action": "set"})
    assert done["sent"] is True
    assert run("notification", {"message": "pump tripped"}, channel="webhook")["delivery"]["kept"] == "in a file"
    assert run("notification", {}, action="outbox")["count"] == 1


SWARM = {"agents": [{"name": "a", "role": "custom"}], "tasks": [{"id": "t1", "description": "d", "agent": "a"}]}


def test_agent_swarm_a_job_is_known_to_the_next_call_and_the_next_program():
    job = run("agent_swarm", SWARM, action="execute_async")
    for _ in range(200):
        told = run("agent_swarm", {}, action="status", job_id=job["job_id"])
        if told["status"] not in ("queued", "running"):
            break
        time.sleep(0.05)
    assert told["status"] == "failed" and "API key" in told["result"]["error"]  # no key is set: nothing was done, and it says so
    assert in_another_program("agent_swarm", {"job_id": job["job_id"]}, action="status")["status"] == "failed"


def test_agent_swarm_a_request_gives_no_agent_a_block_that_runs_code_and_a_circle_is_no_order():
    with_tool = {**SWARM, "agents": [{"name": "a", "tools": ["code_execute"]}]}
    assert "tools named in the input only: code" in refused("agent_swarm", with_tool, action="execute")
    circle = {**SWARM, "tasks": [{"id": "x", "agent": "a", "dependencies": ["y"]}, {"id": "y", "agent": "a", "dependencies": ["x"]}]}
    assert "wait for each other" in refused("agent_swarm", circle, action="execute")


def test_rag_tenant_isolation_a_request_does_not_widen_the_scope():
    assert "project_id" in refused("rag_tenant_isolation", {"action": "plan", "project_id": "B"}, project_id="A")
    assert "gk_projects" in refused("rag_tenant_isolation", {"action": "plan", "gk_projects": ["RIVAL"]}, project_id="A")
    assert "master_corpus_id" in refused("rag_tenant_isolation", {"action": "plan", "master_corpus_id": "RIVAL"}, project_id="A", gk_projects=["general"])
    assert run("rag_tenant_isolation", {}, action="plan", project_id="A", gk_projects=["general"])["gk_projects"] == ["general"]


def test_rag_tenant_isolation_a_contract_whose_number_begins_alike_is_another_one():
    docs = [{"doc_id": "DD-2024-1 terms"}, {"doc_id": "DD-2024-12 terms"}]
    assert run("rag_tenant_isolation", {"action": "scope_contract", "query": "what does DD-2024-1 say", "docs": docs})["doc_ids"] == ["DD-2024-1 terms"]


def signed(secret, body):
    return {"source": "github", "body": body, "headers": {"X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body.encode(), hashlib.sha256).hexdigest()}}


def test_hmac_webhook_receiver_the_products_secret_holds():
    assert "secret" in refused("hmac_webhook_receiver", {**signed("theirs", "{}"), "secret": "theirs"}, action="verify", secret="ours")
    assert "mismatch" in refused("hmac_webhook_receiver", signed("theirs", "{}"), action="verify", secret="ours")
    good = run("hmac_webhook_receiver", signed("ours", "{}"), action="verify", secret="ours")
    assert good["verified"] is True and good["secret_said"] == "beside the input"
    assert "whoever wrote the input" in run("hmac_webhook_receiver", {**signed("theirs", "{}"), "secret": "theirs"}, action="verify")["secret_said"]


CLASH = {"kind": "clash", "element_a": "A", "element_b": "B", "method": "exact_boolean", "penetration_volume_m3": 0.01}


def test_bcf_export_writes_over_nothing_and_opens_no_path_of_a_request(place):
    there = place / "there.bcfzip"
    there.write_text("keep me")
    ask = {"action": "export", "findings": [CLASH], "model_name": "M"}
    assert "outside the folder" in refused("bcf_export", {**ask, "out_path": str(there)})
    assert "not written over" in refused("bcf_export", {**ask, "out_path": "there.bcfzip"}, folder=str(place))
    assert "not written over" in refused("bcf_export", ask, out_path=str(there))
    assert there.read_text() == "keep me"
    assert "outside the folder" in refused("bcf_export", {"action": "validate", "path": "../../secret.zip"})
    done = run("bcf_export", {**ask, "findings": [CLASH, {**CLASH, "kind": "clear"}], "out_path": "new.bcfzip"})
    assert done["issues"] == 1 and done["not_exported"] == {"clear": 1} and zipfile.is_zipfile(done["path"])


def test_ingestion_provenance_keeps_its_labels_and_hashes_only_where_the_product_says(place):
    run("ingestion_provenance", {"action": "record_source", "source": "bill.xlsx", "sheet": "S1"})
    assert [x["source"] for x in run("ingestion_provenance", {"action": "list_labels"})["labels"]] == ["bill.xlsx"]
    tree = place / "data" / "__pycache__" / "kit"
    tree.mkdir(parents=True)
    (tree / "a.txt").write_text("a")
    assert "outside the folder" in refused("ingestion_provenance", {"action": "hash_tree", "root": str(tree)})
    assert run("ingestion_provenance", {"action": "hash_tree"}, root=str(tree))["files"] == 1
    (tree / "a.txt").unlink()
    assert "no file to hash" in refused("ingestion_provenance", {"action": "hash_tree"}, root=str(tree))


def test_memory_thread_the_thread_said_beside_holds():
    item = {"content": "note", "provenance_category": "user_input", "retention_rule": "durable"}
    assert "thread_id" in refused("memory_thread", {**item, "thread_id": "B"}, action="write", thread_id="A")
    assert run("memory_thread", item, action="write", thread_id="A")["data"]["item"]["thread_id"] == "A"
    assert "thread_id" in refused("memory_thread", {"thread_id": "A"}, action="read", thread_id="B")
    assert run("memory_thread", {}, action="list", thread_id="A")["data"]["count"] == 1


# ---- money ----------------------------------------------------------------------------------------------------------


def row(currency_field, currency, amount="100", **more):
    return {"entity_id": "E", "account_id": "4000", "period": "2026-01", currency_field: currency, "amount": amount, **more}


def test_finance_reconciliation_two_currencies_never_match_and_are_never_added():
    apart = run("finance_reconciliation", {"left_records": [row("currency_code", "AED")], "right_records": [row("currency_code", "USD")]})
    assert apart["reconciliation_status"] == "exceptions" and apart["control_totals"]["left_total"] is None
    assert {t["currency"]: t["left_total"] for t in apart["control_totals"]["by_currency"]} == {"AED": "100.0000", "USD": "0.0000"}
    assert "not added" in refused("finance_reconciliation", {"left_records": [row("currency", "AED"), row("currency", "USD")], "right_records": [], "group_by": ["account_id"]})
    assert run("finance_reconciliation", {"left_records": [row("currency_code", "aed")], "right_records": [row("currency", "AED")]})["reconciliation_status"] == "reconciled"


def test_finance_reconciliation_the_products_tolerance_holds_and_no_amount_is_not_zero():
    sides = {"left_records": [row("currency", "AED", "100")], "right_records": [row("currency", "AED", "900")]}
    assert "tolerance" in refused("finance_reconciliation", {**sides, "tolerance": "1000"}, tolerance="0.01")
    assert run("finance_reconciliation", sides, tolerance="1000")["reconciliation_status"] == "reconciled"
    assert "left_records[0] has no amount" in refused("finance_reconciliation", {"left_records": [row("currency", "AED", None)], "right_records": []})


def wf(action, tenant="t1", **fields):
    return run("finance_reconciliation_workflow", {"action": action, **fields}, tenant_id=tenant)


def test_finance_reconciliation_workflow_a_run_is_there_for_its_own_tenant():
    first = wf("create_run", run_type="actuals_vs_budget", source_period="2026-01")["run"]["id"]
    assert wf("create_run", tenant="t2", run_type="actuals_vs_budget", source_period="2026-01")["run"]["id"] != first
    assert wf("get_run", run_id=first)["run"]["status"] == "pending"
    for action in ("get_run", "process_run", "list_exceptions"):
        assert "not found" in refused("finance_reconciliation_workflow", {"action": action, "run_id": first}, tenant_id="t2")
    assert "tenant_id" in refused("finance_reconciliation_workflow", {"action": "list_runs"})


def test_finance_reconciliation_workflow_keeps_currencies_apart_and_leaves_no_record_out():
    def rec(currency, amount):
        return {"account_id": "4000", "period": "2026-01", "currency_code": currency, "amount": amount}

    run_id = wf("create_run", run_type="actuals_vs_budget", source_period="2026-01")["run"]["id"]
    assert "actuals[1]" in refused("finance_reconciliation_workflow", {"action": "process_run", "run_id": run_id, "actuals": [rec("AED", "1"), rec("AED", "n/a")], "plans": []}, tenant_id="t1")
    done = wf("process_run", run_id=run_id, actuals=[rec("AED", "150"), rec("USD", "150")], plans=[rec("AED", "100"), rec("USD", "100")])
    assert [t["source_actuals_total"] for t in done["run"]["totals_by_currency"]] == ["150", "150"]
    assert sorted(e["currency_code"] for e in done["exceptions"]) == ["AED", "USD"]
    assert "no actuals/plans" in refused("finance_reconciliation_workflow", {"action": "process_run", "run_id": wf("create_run", run_type="actuals_vs_budget", source_period="2")["run"]["id"]}, tenant_id="t1")


def test_vendor_catalog_is_kept_and_the_products_operation_and_the_currency_hold():
    vendor = {"vendor_id": "v1", "name": "V", "categories": ["food"]}
    assert "operation" in refused("vendor_catalog", {**vendor, "operation": "register_vendor"}, operation="status")
    run("vendor_catalog", vendor, operation="register_vendor")
    item = {"vendor_id": "v1", "item_id": "i1", "name": "Rice", "price": "10", "currency": "AED"}
    run("vendor_catalog", item, operation="add_item")
    assert run("vendor_catalog", {"vendor_id": "v1"}, operation="status")["item_count"] == 1
    assert run("vendor_catalog", {"price_max": "50", "currency": "AED"}, operation="search_items")["count"] == 1
    usd = run("vendor_catalog", {"price_max": "50", "currency": "USD"}, operation="search_items")
    assert usd["count"] == 0 and usd["not_compared"] == ["i1"]
    assert "other values: price" in refused("vendor_catalog", {**item, "price": "99"}, operation="add_item")


def test_adaptive_router_keeps_what_it_is_told_and_states_nothing_it_was_not():
    unknown = run("adaptive_router", {"task": "chat"}, action="select_provider")
    assert unknown["estimated_latency_ms"] is None and unknown["estimated_cost"] is None and "nothing is recorded" in unknown["note"]
    for cost, currency in ((1, "USD"), (3, "USD")):
        run("adaptive_router", {"provider": "p", "task_type": "chat", "success": True, "cost": cost, "currency": currency}, action="record_result")
    assert run("adaptive_router", {"provider": "p"}, action="get_scores")["samples"] == 2
    told = run("adaptive_router", {"task": "chat", "providers": ["p"]}, action="select_provider")
    assert (told["estimated_cost"], told["cost_currency"], told["estimated_latency_ms"]) == (2.0, "USD", None)
    run("adaptive_router", {"provider": "p", "success": True, "cost": 3, "currency": "AED"}, action="record_result")
    assert run("adaptive_router", {"task": "chat", "providers": ["p"]}, action="select_provider")["estimated_cost"] is None
    assert "success required" in refused("adaptive_router", {"provider": "p"}, action="record_result")


# ---- records --------------------------------------------------------------------------------------------------------


def test_secrets_gives_back_what_it_stored_sealed_and_refuses_without_a_key(place, monkeypatch):
    assert "CEREBRUM_MASTER_KEY" in refused("secrets", {"name": "db", "value": "s3cret-value"}, action="set")
    monkeypatch.setenv("CEREBRUM_MASTER_KEY", base64.urlsafe_b64encode(b"k" * 32).decode())
    run("secrets", {"name": "db", "value": "s3cret-value"}, action="set")
    assert run("secrets", {"name": "db"}, action="get")["value"] == "s3cret-value"
    assert in_another_program("secrets", {}, action="list")["secrets"] == ["db"]
    assert all(b"s3cret-value" not in f.read_bytes() for f in place.rglob("*") if f.is_file())
    assert "name" in refused("secrets", {"name": "other"}, action="get", name="db")
    monkeypatch.setenv("CEREBRUM_MASTER_KEY", "another key of another day, long enough to count")
    assert "another master key" in refused("secrets", {"name": "db"}, action="get")
    assert "not found" in refused("secrets", {"name": "nobody"}, action="delete")


RULE = {"rule_id": "R1", "system_a": "duct", "system_b": "tray", "min_gap_mm": 100, "source_clause": "4.2"}
SET = {"project_id": "p1", "source_doc": "spec.pdf"}


def test_approval_rules_a_set_waits_for_its_decision_and_a_decision_is_said():
    run("approval_rules", {**SET, "action": "ingest", "extracted": [RULE]})
    assert "true or false" in refused("approval_rules", {**SET, "action": "decide", "rule_id": "R1", "approve": "false", "reviewer": "an engineer"})
    run("approval_rules", {**SET, "action": "decide", "rule_id": "R1", "approve": True, "reviewer": "an engineer"})
    assert [r["rule_id"] for r in in_another_program("approval_rules", {**SET, "action": "approved"})["rules"]] == ["R1"]
    assert run("approval_rules", {**SET, "action": "ledger"})["count"] == 1
    assert "more than once" in refused("approval_rules", {**SET, "action": "ingest", "extracted": [RULE, RULE]})


def test_transaction_state_machine_an_order_stays_cancelled_and_nobody_acts_by_default():
    order = {"entity_id": "o1", "vertical": "order"}
    assert "actor" in refused("transaction_state_machine", {**order, "event": "cancel"})
    assert run("transaction_state_machine", order, operation="allowed")["known"] is False
    run("transaction_state_machine", {**order, "event": "cancel", "actor": "customer", "transition_id": "x"})
    assert "invalid_transition" in refused("transaction_state_machine", {**order, "event": "accept", "actor": "provider"})
    assert run("transaction_state_machine", order, operation="allowed")["current_state"] == "cancelled"
    assert "another event" in refused("transaction_state_machine", {**order, "event": "accept", "actor": "provider", "transition_id": "x"})


def test_model_governance_a_use_case_is_there_for_its_own_tenant():
    made = run("model_governance", {"action": "create_ai_use_case", "use_case_name": "u", "model_name": "m", "risk_tier": "low"}, tenant_id="t1")["use_case"]["id"]
    assert run("model_governance", {"action": "get_ai_use_case", "use_case_id": made}, tenant_id="t1")["use_case"]["model_name"] == "m"
    assert "not found" in refused("model_governance", {"action": "get_ai_use_case", "use_case_id": made}, tenant_id="t2")
    record = run("model_governance", {"action": "create_model_governance_record", "ai_use_case_id": made, "model_version": "1", "validation_status": "failed"}, tenant_id="t1")["record"]["id"]
    assert "only a pending" in refused("model_governance", {"action": "approve_model", "record_id": record}, tenant_id="t1")


def test_sso_saml_a_provider_is_there_for_the_next_call():
    provider = {"name": "idp", "idp_entity_id": "e", "idp_sso_url": "https://a.test", "idp_x509_cert": "c", "sp_entity_id": "s", "sp_acs_url": "https://b.test"}
    run("sso_saml", {"action": "register", "provider": provider})
    assert run("sso_saml", {}, action="list")["count"] == 1
    run("sso_saml", {"name": "idp"}, action="deactivate")
    assert run("sso_saml", {}, action="list")["providers"][0]["is_active"] is False
    assert "true or false" in refused("sso_saml", {"action": "register", "provider": {**provider, "is_active": "false"}})


def test_mock_connector_bus_keeps_what_is_published_and_a_refusal_is_no_success():
    run("mock_connector_bus", {"action": "publish", "system": "opera", "event": {"room": "12"}})
    assert run("mock_connector_bus", {"action": "topics"})["topics"] == {"opera": 1}
    assert run("mock_connector_bus", {"system": "opera"}, action="events")["events"] == [{"room": "12"}]
    assert "no live integration" in refused("mock_connector_bus", {"action": "fetch", "system": "opera"})
    assert "not empty" in refused("mock_connector_bus", {"action": "publish", "system": "opera"})


def test_vector_a_text_is_there_for_the_next_call_in_the_collection_that_was_said():
    run("vector", {"id": "a", "text": "pump curve"}, action="add", collection="ours")
    run("vector", {"id": "b", "text": "a rival's text", "collection": "theirs"}, action="add")
    assert run("vector", {}, action="count", collection="ours")["count"] == 1
    assert in_another_program("vector", {"id": "a"}, action="get", collection="ours")["text"] == "pump curve"
    assert "collection" in refused("vector", {"query": "text", "collection": "theirs"}, action="search", collection="ours")


def test_vector_scores_of_two_embeddings_are_not_given():
    from app.blocks.vector import VectorBlock
    import asyncio

    run("vector", {"id": "a", "text": "pump curve"}, action="add")
    server = VectorBlock()
    server._embeddings_func = type("Model", (), {"encode": lambda self, text: __import__("numpy").ones(384)})()
    told = asyncio.run(server.execute({"query": "pump"}, {"action": "search"}))
    assert told["status"] == "error" and "mean nothing together" in told["result"]["error"]


def test_event_bus_a_handler_hears_the_next_publish_and_a_failed_async_one_is_not_delivered():
    bus, heard = adapter("event_bus"), []
    assert "not kept over a restart" in bus.run(action="subscribe", topic="jobs.*", handler=heard.append)["lives"]
    assert bus.run(input={"topic": "jobs.done", "payload": {"id": 7}}, action="publish")["delivered"] == 1
    assert heard[0]["payload"] == {"id": 7}

    async def breaks(event):
        raise ValueError("no")

    bus.run(action="subscribe", topic="other", handler=breaks)
    answer = bus.run(input={"topic": "other"}, action="publish")
    assert (answer["delivered"], answer["handler_errors"]) == (0, 1)


# ---- the rest -------------------------------------------------------------------------------------------------------


def test_hospitality_connectors_live_is_live_and_the_sample_says_so(monkeypatch):
    import httpx

    asked = []

    def get(url, headers=None, params=None, timeout=None):
        asked.append((url, headers["Authorization"]))
        return httpx.Response(200, json={"records": [{"id": "C1", "amount": 50, "currency": "AED", "tip": 5}]}, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    live = dict(fixture_mode=False, micros_base_url="https://pos.test", micros_api_key="k")
    done = run("hospitality_connectors", {"action": "ingest", "system": "micros", "resource": "checks"}, **live)
    assert done["mode"] == "live" and asked == [("https://pos.test/checks", "Bearer k")]
    paid = run("hospitality_connectors", {"action": "bus"})["events"][0]
    assert paid["payload"]["currency"] == "AED" and paid["payload"]["not_normalised"] == {"tip": 5}
    assert paid["sample"] is False
    assert run("hospitality_connectors", {"action": "fetch", "system": "opera", "resource": "in_house"})["sample"] is True


def test_hospitality_connectors_a_missing_key_or_a_requests_address_is_refused():
    ask = {"action": "fetch", "system": "maximo", "resource": "assets"}
    assert refused("hospitality_connectors", ask, fixture_mode=False, maximo_base_url="https://m.test")
    assert "maximo_base_url in the input" in refused("hospitality_connectors", {**ask, "maximo_base_url": "http://169.254.169.254"}, fixture_mode=False, maximo_api_key="k")


def test_readiness_engine_the_products_checklist_holds_and_a_sentence_is_no_yes():
    permit = [{"id": "permit"}, {"id": "power"}]
    assert "checklist" in refused("readiness_engine", {"checklist": [{"id": "power"}], "state": {"power": True}}, checklist=permit)
    assert "permit" in refused("readiness_engine", {"state": {"power": True}}, checklist=permit)
    assert "no plain yes or no: permit" in refused("readiness_engine", {"state": {"permit": "not yet approved by anyone", "power": True}}, checklist=permit)
    assert "empty" in refused("readiness_engine", {"checklist": [], "state": {}})
    defects = [{"id": "open defects", "accept": [0]}]
    assert run("readiness_engine", {"state": {"open defects": 0}}, checklist=defects)["ready"] is True
    assert "unmet" in refused("readiness_engine", {"state": {"open defects": 3}}, checklist=defects)


def test_piping_digital_thread_hears_what_stands_beside_the_input():
    out = run("piping_digital_thread", {"nominal_bore": 100}, action="tables", fn="od_mm")["tables"]
    assert out["fn"] == "od_mm" and out["od_mm"] > 100
    mass = run("piping_digital_thread", {"nominal_bore": "DN100"}, action="tables", fn="mass_per_m")["tables"]
    assert mass["schedule"] == "40" and mass["mass_per_m"] == pytest.approx(16.07, abs=0.05)  # NPS 4 schedule 40: 114.3 x 6.02 mm
    assert "not in the tables" in refused("piping_digital_thread", {"nominal_bore": "seven"}, action="tables", fn="od_mm")
    assert "no wall for NPS 12" in refused("piping_digital_thread", {"nominal_bore": 12}, action="tables", fn="wall_thickness_mm")
    assert "graph is empty" in refused("piping_digital_thread", {"graph": {}}, action="summary")


def test_ppm_licensing_resolver_hears_the_action_beside_the_input():
    assert run("ppm_licensing_resolver", {"market": "uae"}, action="normalize_market")["code"] == "uae"
    assert "action" in refused("ppm_licensing_resolver", {"action": "normalize_market", "market": "uae"}, action="guard")


def box(gid, at, size=0.2, **more):
    lo = [c - size / 2 for c in at]
    vertices = [[lo[0] + size * x, lo[1] + size * y, lo[2] + size * z] for x in (0, 1) for y in (0, 1) for z in (0, 1)]
    faces = [[0, 1, 3], [0, 3, 2], [4, 6, 7], [4, 7, 5], [0, 4, 5], [0, 5, 1], [2, 3, 7], [2, 7, 6], [0, 2, 6], [0, 6, 4], [1, 5, 7], [1, 7, 3]]
    return {"global_id": gid, "mesh": {"vertices": vertices, "faces": faces}, **more}


GAP = {"action": "resolve", "item": {"clash_id": "C1"}, "required_gap_mm": 100, "rule_ids": ["R"], "clause_text": "100 mm between services"}


def test_clash_resolver_a_margin_is_the_callers_and_nothing_is_proposed_unseen():
    unseen = run("clash_resolver", {**GAP, "element": {"global_id": "A"}, "neighbours": []})
    assert unseen["status"] == "not_checked" and unseen["margin_mm"] == 0.0
    assert math.hypot(*unseen["move_vector_mm"]) == pytest.approx(100.0, abs=0.01)
    given = run("clash_resolver", {**GAP, "element": {"global_id": "A"}, "neighbours": []}, margin_mm=25)
    assert math.hypot(*given["move_vector_mm"]) == pytest.approx(125.0, abs=0.01) and given["margin_mm"] == 25.0
    assert "required_gap_mm" in refused("clash_resolver", {k: v for k, v in GAP.items() if k != "required_gap_mm"} | {"element": {"global_id": "A"}, "neighbours": []})


def test_clash_resolver_a_proposal_leaves_the_gap_it_cites():
    pytest.importorskip("trimesh")
    from app.blocks.clash_resolver import _element, _short_of

    a, b = box("A", (0, 0, 0)), box("B", (0.15, 0, 0))
    told = run("clash_resolver", {**GAP, "element": a, "neighbours": [b]})
    assert told["status"] == "proposed" and told["checked_against"] == 1
    assert _short_of(_element(a), [_element(b)], 0.1, told["move_vector_mm"]) == {}
