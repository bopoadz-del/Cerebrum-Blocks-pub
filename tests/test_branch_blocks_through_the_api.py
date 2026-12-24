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
from app.core.auth import key_id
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
    "construction_v2": ({"text": "Pour 30 m3 of concrete."}, '"value": 30'),
    "cpm_engine": ({"action": "compute", "activities": ACTIVITIES}, '"project_duration": 5'),
    "database": ({"action": "query", "sql": "select 1 as a"}, '"rows": [{"a": 1}]'),
    "drawing_qto": ({"action": "read", "file_path": "no.dxf"}, "File not found"),
    "formula_executor": ({"operation": "list"}, '"formula_library"'),
    "formula_executor_v2": ({"task": "add", "variables": {"a": 1}}, "sandbox runner"),
    "google_drive": ({"action": "list"}, "Not authenticated"),
    "historical_benchmark": ({"benchmark": "index", "start": "2026-01-02", "end": "2026-06-30", "series": {
        "a": [{"date": "2026-01-02", "value": 50}, {"date": "2026-06-30", "value": 60}], "index": [{"date": "2026-01-02", "value": 400}, {"date": "2026-06-30", "value": 420}]}},
        '"difference_points": 15.0'),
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

    def post(block, given, params=None, as_it_is=False):
        if not as_it_is:  # where a file is stands beside the input, also for the operator's key
            params = {**(params or {}), **{k: v for k, v in given.items() if k == "file_path"}}
            given = {k: v for k, v in given.items() if k != "file_path"}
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


@pytest.mark.parametrize("switched_on", [True, False], ids=["in the Store", "by its adapter"])
@pytest.mark.parametrize("block", sorted(set(CALLS) - {"kernel_harness", "audit", "audit_chain", "multi_tenant_rbac", "migration"}))
def test_what_stands_in_params_counts_as_what_stands_in_input(api, block, switched_on, monkeypatch):
    """primavera answered "the action is None" to an action in params. The blocks left out take their place or their person from
    the product alone, and have their own tests."""
    # also while its card waits to be signed again
    for place in (route, server):
        monkeypatch.setattr(place, "BLOCK_REGISTRY", {block: store.get_block(block)} if switched_on else {})
    given, expected = CALLS[block]
    body = api(block, {}, given)
    said = json.dumps(body["result"] if body.get("result") is not None else {k: v for k, v in body.items() if k != "metadata"}, ensure_ascii=False)
    assert expected in said, said[:600]
    name = next(iter(given))
    other = api(block, {name: "something else"}, given, as_it_is=True)
    assert other["status"] in ("error", "refused") and name in json.dumps({k: v for k, v in other.items() if k != "metadata"}), other
    assert other.get("confidence") in (0.0, None), "what was not done has no confidence"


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
    mine = server_scope({"id": key_id("cb_dev_key")})
    api("audit", {"action": "log", "event": "opened", "tenant_id": "another", "user_id": "someone"}, {"tenant_id": "another"})
    found = api("audit", {"action": "query", "tenant_id": "another"})["result"]
    assert "another" not in json.dumps(found) and "someone" not in json.dumps(found)
    assert found["count"] == 1 and mine["user_id"] in json.dumps(found), found


@pytest.fixture
def signed_in(api, monkeypatch):
    """Ask as the holder of another key: the server's customer and person are that key's. The block is switched on here
    also while its card waits to be signed again."""
    from app.blocks.multi_tenant_rbac import MultiTenantRbacBlock

    for place in (route, server):
        monkeypatch.setattr(place, "BLOCK_REGISTRY", {"multi_tenant_rbac": MultiTenantRbacBlock})

    def ask_as(key, person):
        auth = {"id": key, "email": person, "tier": "admin", "role": "admin", "is_admin": True}
        app.dependency_overrides[route.require_api_key] = lambda: auth
        return lambda given, params=None: api("multi_tenant_rbac", given, params)["result"]

    yield ask_as
    app.dependency_overrides.pop(route.require_api_key, None)


@pytest.mark.parametrize("person,member,role,rights", [("ana@yard.example", "bo", "clerk", ["invoice.read"]), ("tom@school.example", "li", "marker", ["mark.read", "mark.write"])])
def test_the_roles_block_works_for_the_signed_in_person_through_the_route(signed_in, person, member, role, rights):
    """No role could be given its rights and no member be named: the route keeps permissions and user_id for itself."""
    ask = signed_in("k1", person)
    made = ask({"action": "create_tenant", "name": "Yard", "rights": [*rights, "report.write"]})
    assert (made["status"], made["tenant_id"], made["owner_id"]) == ("ok", "apikey:k1", person), made
    assert ask({"action": "set_role", "role": role, "rights": rights})["status"] == "ok"
    assert ask({"action": "add_member", "member_id": member, "role": role}) == {"status": "ok", "user_id": member, "role": role}
    assert ask({"action": "list_roles"})["roles"][role] == rights
    assert {m["user_id"]: m["role"] for m in ask({"action": "list_members"})["members"]} == {person: "owner", member: role}
    assert ask({"action": "create_project", "project_id": "north"})["owner_id"] == person
    assert ask({"action": "put_on_project", "project_id": "north", "member_id": member, "role": role})["user_id"] == member
    assert ask({"action": "check", "permission": "report.write"})["allowed"] is True and ask({"action": "list_tenants"})["tenants"] == ["apikey:k1"]
    # the names the route keeps for itself never reach the block, and what is then missing is said
    gone = ask({"action": "set_role", "role": "second", "permissions": rights})
    assert gone["status"] == "error" and "permissions" in gone["error"], gone


@pytest.mark.parametrize("asker", ["asked_by", "owner_id"])
def test_a_request_through_the_route_that_names_another_asker_is_refused(signed_in, asker):
    owner = signed_in("k1", "ana@yard.example")
    owner({"action": "create_tenant", "rights": ["invoice.read"]})
    owner({"action": "set_role", "role": "clerk", "rights": ["invoice.read"]})
    owner({"action": "add_member", "member_id": "bo@yard.example", "role": "clerk"})
    before = owner({"action": "list_members"})["members"]
    clerk = signed_in("k1", "bo@yard.example")
    climb = {"action": "change_member", "member_id": "bo@yard.example", "role": "owner"}
    for given, params in (({**climb, asker: "ana@yard.example"}, None), (climb, {asker: "ana@yard.example"}), (climb, None)):
        out = clerk(given, params)
        assert out["status"] == "error" and out["code"] in (400, 403), out
    for action in ("check", "list_projects", "list_tenants"):
        out = clerk({"action": action, "asked_by": "ana@yard.example", **({"permission": "invoice.read"} if action == "check" else {})})
        assert out["status"] == "error" and out.get("allowed") is not True, out
    # another key is another customer, whatever the request calls it
    stranger = signed_in("k2", "ana@yard.example")
    assert stranger({"action": "list_members", "tenant_id": "apikey:k1"})["code"] == 404
    assert signed_in("k1", "ana@yard.example")({"action": "list_members"})["members"] == before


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
