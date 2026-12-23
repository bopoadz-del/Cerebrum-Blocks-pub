"""Every call through the Store's API carries three words of the server's own: ``tenant_id``, ``user_id`` and
``_namespace``. A block that refuses a word it does not know is not given them; one that takes them gets the server's,
never the request's."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.blocks as store
import app.dependencies as server
import app.routers.execute as route
from app.core.trust_scope import enforce_trust_scope, server_scope, words_taken_by
from app.core.universal_base import UniversalBlock
from app.main import app

ROOT = Path(__file__).resolve().parents[1]
IFC = str(ROOT / "tests" / "fixtures" / "sample_office.ifc")
WORDS = ("_namespace", "tenant_id", "user_id")
ACTIVITIES = [{"id": "A", "name": "Dig", "duration": 3}, {"id": "B", "name": "Pour", "duration": 2, "predecessors": ["A"]}]

#: Block -> (what is asked, what the answer must hold: the block's work, or its own reason why it cannot work here).
CALLS = {
    "audit": ({"action": "log", "event": "opened"}, '"evidence_id"'),
    "audit_chain": ({"action": "verify_chain"}, "nothing is recorded for this customer"),
    "bim": ({"action": "parse_ifc", "file_path": IFC}, '"status": "success"'),
    "bim_extractor": ({"file_path": IFC}, '"status": "success"'),
    "code": ({"operation": "analyze", "code": "a = 1\n"}, '"valid": true'),
    "connector_messaging": ({"action": "health"}, '"provider_supported": true'),
    "connector_sheet_write": ({"action": "health"}, '"provider_supported": true'),
    "construction": ({"action": "health_check"}, '"total_actions"'),
    "construction_v2": ({"text": "Pour 30 m3 of concrete."}, '"value": 30'),
    "cpm_engine": ({"action": "compute", "activities": ACTIVITIES}, '"project_duration": 5'),
    "database": ({"action": "query", "sql": "select 1 as a"}, '"rows": [{"a": 1}]'),
    "drawing_qto": ({"action": "read", "file_path": "no.dxf"}, "File not found"),
    "formula_executor": ({"operation": "list"}, '"formula_library"'),
    "formula_executor_v2": ({"task": "add", "variables": {"a": 1}}, "sandbox runner"),
    "google_drive": ({"action": "list"}, "Not authenticated"),
    "historical_benchmark": ({"action": "record", "formula_id": "f", "predicted": 10, "actual": 11}, '"sample_count": 1'),
    "learning_engine": ({"operation": "record_correction", "correction_data": {"formula_id": "g", "predicted": 10, "actual": 11}}, '"sample_count": 1'),
    "library_container": ({"action": "list_backends"}, '"status": "success"'),
    "migration": ({"action": "status"}, "MIGRATION_DATABASE"),
    "multi_tenant_rbac": ({"action": "list_tenants"}, '"tenants": []'),
    "onedrive": ({"action": "list"}, "No OneDrive credentials"),
    "pint_validation": ({"value": 30, "unit": "m3"}, '"overall": "pass"'),
    "primavera": ({"action": "build", "rows": [{"id": "A", "name": "Dig", "duration_days": {"value": 3, "basis": {"assumed": True, "reason": "a test"}}}], "project_start": "2030-01-06", "work_weekdays": [6, 0, 1, 2, 3], "holidays": []}, '"status": "ok"'),
    "primavera_parser": ({"file_path": "no.xer"}, "File not found"),
    "procore_cde_client": ({"action": "list_documents", "project_id": "1"}, "procore not configured"),
    "project_reasoner": ({"request": "what is late"}, "No session provided"),
    "recommendation_template": ({"variance_data": [{"item": "x", "variance_pct": 12}]}, '"severity": "high"'),
    "sandbox": ({"action": "create"}, ""),
    "sap_odata_connector": ({"action": "status"}, '"configured": false'),
    "spec_analyzer": ({"text": "Concrete shall be C40/50 to BS EN 206."}, '"BS EN 206"'),
    "sympy_reasoning": ({"expression": "(18.4 - 16) * 2850"}, "6840"),
    "user_auth": ({"action": "people"}, '"people": []'),
    "vdc_bcf_export": ({"clashes": []}, "output_path required"),
    "vdc_clash_detection": ({"elements": []}, "elements is an empty list"),
    "whatsapp_webhook": ({"action": "status"}, '"can_receive": false'),
    "kernel_harness": ({"question": "who is there"}, ""),
}
#: Those that refuse a word they do not know. Their adapters run where the Store has no class of theirs switched on.
STRICT = {"bim_extractor", "database", "drawing_qto", "primavera", "sap_odata_connector", "user_auth", "whatsapp_webhook"}


@pytest.fixture
def api(tmp_path, monkeypatch):
    for name in ("WHATSAPP_PHONE_NUMBER_ID", "SAP_ODATA_BASE_URL", "MIGRATION_DATABASE", "MIGRATION_STEPS", "SANDBOX_RUNNER_URL", "SANDBOX_ALLOW_IN_PROCESS"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("DATABASE_URL", f"sqlite:///{(tmp_path / 'app.db').as_posix()}")
    monkeypatch.setenv("AUTH_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setattr(server, "block_instances", {})  # each block opens in this test's folder
    client = TestClient(app, headers={"Authorization": "Bearer cb_dev_key"})

    def post(block, given, params=None):
        answer = client.post("/execute", json={"block": block, "input": given, "params": params or {}})
        assert answer.status_code == 200, answer.text[:600]
        return answer.json()

    return post


@pytest.mark.parametrize("block", CALLS)
def test_one_action_of_every_block_goes_through_the_real_route(api, block):
    given, expected = CALLS[block]
    body = api(block, given)
    said = json.dumps(body["result"] if body.get("result") is not None else {k: v for k, v in body.items() if k != "metadata"}, ensure_ascii=False)
    assert expected in said, said[:600]
    assert not [w for w in WORDS if w in str(body.get("error") or (body.get("result") or {}).get("error") or "")], said[:600]


@pytest.mark.parametrize("block", sorted(STRICT))
def test_a_strict_block_answers_through_its_adapter_too(api, block, monkeypatch):
    """A Store that has not switched the block on runs the adapter, in a process of its own."""
    monkeypatch.setattr(route, "BLOCK_REGISTRY", {})
    given, expected = CALLS[block]
    body = api(block, given)
    assert body["source_id"] == f"{block}-registry"
    said = json.dumps(body["result"], ensure_ascii=False)
    assert expected in said, said[:600]
    refused = body["result"].get("status") == "error" and bool(body["result"].get("error"))
    assert body["status"] == ("error" if refused else "success")


def test_a_block_that_takes_the_words_gets_the_servers_and_not_the_requests(api):
    mine = server_scope({"id": "anonymous"})
    api("audit", {"action": "log", "event": "opened", "tenant_id": "another", "user_id": "someone"}, {"tenant_id": "another"})
    found = api("audit", {"action": "query", "tenant_id": "another"})["result"]
    assert "another" not in json.dumps(found) and "someone" not in json.dumps(found)
    assert found["count"] == 1 and mine["user_id"] in json.dumps(found), found


@pytest.mark.parametrize("words,left", [(None, set(WORDS)), ((), set()), (("user_id",), {"user_id"})])
def test_the_requests_own_are_taken_out_whatever_the_block_takes(words, left):
    claimed = {"tenant_id": "another", "user_id": "someone", "_namespace": "theirs", "sql": "select 1"}
    data, params, warned = enforce_trust_scope(claimed, claimed, {"id": "k1", "email": "k1@example.com"}, words)
    for got in (data, params):
        assert set(got) == {"sql"} | left
        assert not {"another", "someone", "theirs"} & set(got.values())
    assert len(warned) == 6


def test_a_block_whose_card_names_one_of_the_words_is_given_it():
    """One left out here would be a block that no longer knows whose data it works on."""
    wrong = {}
    for name in {**store._EXTENDED_BLOCK_DEFS, **dict.fromkeys(CALLS)}:
        card = ROOT / "block_registry" / name / "block.json"
        if not card.is_file():
            continue
        said = {i.get("name") for i in json.loads(card.read_text(encoding="utf-8")).get("inputs") or []} & set(WORDS)
        source = ROOT / "app" / "blocks" / f"{name}.py"
        if said and source.is_file() and "server_words" in source.read_text(encoding="utf-8"):
            taken = words_taken_by(store.get_block(name))
            if taken is not None and said - set(taken):
                wrong[name] = said
    assert wrong == {}
    assert words_taken_by(UniversalBlock) is None and words_taken_by(None) is None
