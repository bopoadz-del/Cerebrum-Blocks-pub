"""The faults an independent certifier named on 24 Dec 2026, one line or two for each block."""

from __future__ import annotations

import asyncio
import importlib
import zipfile
from types import SimpleNamespace

import pytest

from app.core import money_steps


@pytest.fixture(autouse=True)
def own_folder(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def run(block: str, said=None, **beside):
    module = importlib.import_module(f"app.blocks.{block}")
    name = "".join(part.capitalize() for part in block.split("_")) + "Block"
    cls = next(v for k, v in vars(module).items() if k.lower() == name.lower())
    answer = asyncio.run(cls().process(said, beside))
    return answer["result"] if answer.get("status") == "ok" and "block_id" in answer else answer


def refused(answer) -> bool:
    return answer.get("status") in ("error", "refused") or bool(answer.get("error"))


def test_what_stands_beside_the_input_is_read():
    out = run("contract_retrieval", {"text": "Clause 5 does not exist."}, action="coverage", excerpts=[{"document_id": "d1"}], project_document_total=10)
    assert "1 of 10" in out["text"]
    assert run("ticker_ocr_fuzzy", {"text": "$AAPL $MSFT\nJ8"}, valid_tickers=["AAPL"])["tickers"] == ["AAPL"]
    assert run("ticker_ocr_fuzzy", {"candidate": "FOX"}, action="validate")["corrected"] == "FOX"


@pytest.mark.parametrize("block,said", [
    ("contract_retrieval", {"action": "contract_ids", "text": ""}),
    ("ticker_ocr_fuzzy", {"text": 5}),
    ("auth", {"action": "create_key"}),
    ("zone_resolver", {"action": "run"}),
    ("audit_fail_closed", {"action": "record"}),
    ("memory", {"action": "set", "key": "k", "value": 1, "ttl": -5}),
    ("task_messaging", {"task_id": "T", "participants": ["a", "a"]}),
    ("task_messaging", {"task_id": "T", "participants": ["a", None]}),
    ("model_governance", {"tenant_id": "t", "use_case_name": None, "model_name": None, "risk_tier": "low"}),
    ("ingestion_provenance", {"action": "record_source", "source": None}),
    ("estate_maintenance", 5),
    ("estate_maintenance", {"title": "Roof", "due": "whenever"}),
    ("scim_provisioning", {"provider": {"name": "a", "bearer_token": None, "scim_base_url": "https://x"}}),
    ("openbox_scoring", {}),
])
def test_nothing_is_done_for_nobody(block, said):
    assert refused(run(block, said))


def test_a_saml_address_or_certificate_that_does_not_fit_is_refused():
    good = {"name": "okta", "idp_entity_id": "e", "idp_sso_url": "https://a", "idp_x509_cert": "PEM", "sp_entity_id": "s", "sp_acs_url": "https://b"}
    assert not refused(run("sso_saml", {"provider": good}))
    for wrong in ({"idp_x509_cert": None}, {"idp_x509_cert": 5}, {"idp_slo_url": "http://a/slo"}):
        assert refused(run("sso_saml", {"provider": {**good, **wrong}}))


def test_money_keeps_the_decimals_of_its_currency():
    assert [money_steps.decimals(c) for c in ("KWD", "BHD", "OMR", "JPY", "SAR")] == [3, 3, 3, 0, 2]
    quote = run("pricing_surge", {"distance_km": 3, "duration_min": 0}, base_fare="0.500", per_km="0.125", per_min="0", currency="KWD")
    assert quote["total"] == "0.875"
    row = {"premium": "1.235", "producer_code": "a", "channel": "b", "period": "2026-01", "currency": "KWD"}
    assert run("distribution_analytics", {"records": [row, row]})["metrics"]["total_gwp"] == 2.47
    assert refused(run("distribution_analytics", {"records": [{**row, "premium": "12,50"}]}))
    assert refused(run("distribution_analytics", "premium,producer_code,channel,period\n1,a,b,2026-01,000\n"))


def test_a_build_up_total_is_worked_from_the_figures_in_the_decimals_of_its_currency():
    from block_registry.formula_executor.kformulas.quantities import cost_buildups as b

    rates = dict(cement_kg_m3=400, cement_price_per_t=25, aggregate_price_per_t=4, water_price_per_m3=1, microsilica_kg_m3=0, microsilica_price_per_kg=0,
                 plasticizer_lit_m3=0, plasticizer_price_per_lit=0, plant_cost_per_m3=2, labour_cost_per_m3=3, erection_per_m3=0, power_per_m3=0,
                 indirect_per_m3=0, indirect_percent=10, margin_percent=5, waste_percent=3)
    concrete = getattr(b.cost_buildup_concrete, "__wrapped__", b.cost_buildup_concrete)
    exact = ((0.4 * 25 + 1.839 * 4 + 0.16) * 1.03 + 5) * 1.1 / 0.95
    for currency, decimals in (("KWD", 3), ("SAR", 2), ("JPY", 0)):
        for m3 in (2, 20000):
            assert concrete(m3, **rates, currency=currency)["total_project_value"] == round(exact * m3, decimals)
    crane = getattr(b.crane_cost_estimate, "__wrapped__", b.crane_cost_estimate)
    hire = crane(1, 3, 1250.4, False, False, 100.25, 100.25, remote_area_factor=1, currency="KWD")
    assert (hire["mobilization"], hire["grand_total"]) == (100.25, 3951.7)


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_a_blank_field_is_none_wherever_it_is_said(blank):
    """The base copies the request into what stands beside it: a blank taken out of the input came back that way."""
    for said, beside in (({"text": blank}, {}), ({}, {"text": blank})):
        assert refused(run("contract_retrieval", said, action="contract_ids", **beside))
        assert refused(run("ticker_ocr_fuzzy", said, action="extract", valid_tickers=["AAPL"], **beside))
    assert refused(run("audit_fail_closed", {"path": blank, "method": blank, "status_code": blank}, action="record", actor="op"))
    assert refused(run("audit_fail_closed", {"action": "record", "path": blank, "status_code": 200}, actor="op"))
    for project in (blank, [], {}, ["p1"], True):
        assert refused(run("rag_tenant_isolation", {"action": "plan"}, project_id=project))
        assert refused(run("rag_tenant_isolation", {"action": "plan", "project_id": project}))
    assert refused(run("rag_tenant_isolation", {"action": "plan", "project_id": "p1", "gk_projects": ["m"], "master_corpus_id": ["m"]}))
    good = {"name": "okta", "idp_entity_id": "e", "idp_sso_url": "https://a", "idp_x509_cert": "PEM", "sp_entity_id": "s", "sp_acs_url": "https://b"}
    for field in good:
        assert refused(run("sso_saml", {}, action="register", provider={**good, field: blank}))
    assert run("sso_saml", {}, action="register", provider=good)["provider"]["name"] == "okta"


def test_a_message_of_spaces_goes_nowhere(monkeypatch):
    from app.blocks.notification import NotificationBlock

    async def sent(self, data):
        raise AssertionError("it was sent")

    monkeypatch.setattr(NotificationBlock, "_send_webhook", sent)
    for said, beside in ((None, "   "), ({}, "   "), ({"message": None}, " "), ({"message": " "}, None)):
        assert refused(run("notification", said, channel="webhook", message=beside))


def test_a_dependency_resolves_to_a_version_its_constraint_takes():
    for block, numbers in (("lib", ("1.4.0", "2.0.0")), ("tool", ("0.2.9", "0.3.0"))):
        for number in numbers:
            run("version", {"block_id": block, "version": number, "changelog": ["c"]}, action="publish_version")
    needs = {"lib": "^1.0.0", "tool": "~0.2.1"}
    run("version", {"block_id": "app2", "version": "1.0.0", "dependencies": needs}, action="publish_version")
    run("version", {"block_id": "app3", "version": "1.0.0", "dependencies": {"lib": ">=3.0.0", "tool": ">=0.2.0"}}, action="publish_version")
    tree = lambda block: run("version", {"block_id": block, "version": "1.0.0"}, action="dependency_tree")["dependency_tree"]["dependencies"]
    assert {name: found["resolved"] for name, found in tree("app2").items()} == {"lib": "1.4.0", "tool": "0.2.9"}
    assert tree("app3")["tool"]["resolved"] == "0.3.0"
    assert tree("app3")["lib"]["resolved"] is None and "2.0.0" in tree("app3")["lib"]["error"]


@pytest.mark.parametrize("answer,source,verdict", [
    ("The cargo limit is 2000 kilograms.", "The cargo limit is 1,200 kg.", "block"),
    ("The cargo limit is 500 pounds.", "The cargo limit is 500 kg.", "block"),
    ("The cargo limit is 500 pounds.", "The cargo limit is 500 lb.", "pass"),
    ("The fee is 500 pounds.", "Fee: £500.", "pass"),
    ("The fare is 2,500 dollars.", "Fare SAR 2,500.", "block"),
    ("The fare is 2000 riyals.", "Fare SAR 2,000.", "pass"),
    ("The runway is 3,400 feet.", "The runway is 3,400 metres.", "block"),
    ("The tank holds 900 US gallons.", "The tank holds 900 imperial gallons.", "block"),
    ("Cruise is 900 km/h.", "The leg is 900 km.", "block"),
    ("Take 40 cubic metres.", "Volume 40 m³.", "pass"),
    ("It takes 2000 widgets.", "It takes 1,200 widgets.", "flag-as-estimate"),
    ("It takes 2,000 widgets.", "It takes 1,200 widgets.", "block"),
])
def test_a_unit_is_the_same_however_it_is_written(answer, source, verdict):
    out = run("aviation_grounding_gate", {"query": "what is it", "answer": answer, "citations": [{"text": source}]})
    assert out["verdict"] == verdict, out
    if "widgets" in answer:
        assert "2000 widgets" in str(out["figure_checks"]) or verdict == "block"


def test_a_count_nobody_gave_is_not_nobody(monkeypatch):
    monkeypatch.delenv("DATABASE_URL", raising=False)
    said = {"source_id": "nvr", "camera_id": "hall-1", "zones": [{"zone_id": "hall", "occupancy_pct": 64}, {"zone_id": "yard", "count": 0}],
            "queues": [{"queue_id": "till", "avg_wait_seconds": 95}], "anomalies": [{"anomaly_type": "crowding"}]}
    out = run("video_metadata_ingest", said, auto_trigger=False)
    assert any("confidence" in name for name in out["not_given"]) and any("severity" in name for name in out["not_given"])
    kept = run("video_metadata_ingest", {}, action="list", camera_id="hall-1")["events"][0]
    assert [zone["count"] for zone in kept["zones"]] == [None, 0]
    assert (kept["queues"][0]["length"], kept["queues"][0]["threshold_exceeded"]) == (None, None)


@pytest.mark.parametrize("line,days", [
    ("Generator lead time 12.5 weeks.", 87.5), ("Generators lead time 1,200 days.", 1200), ("Generator: 22 weeks.", None), ("Generator | 22 weeks", None),
    ("The generator, which takes 30 days, is on the list.", None), ("Generator\n16 weeks\nChiller\n60 days", None), ("CDU - lead time 10 weeks", 70),
    ("The generator (as listed) has a lead time of 8 to 10 weeks.", 70), ("The generator takes 5 months.", None), ("The generator takes 30 working days.", None),
    ("The 20-week generator lead time applies.", 140),
])
def test_a_lead_time_is_read_as_it_is_written_or_said_not_to_be(line, days):
    out = run("document_engine", {"text": line})
    found = next(s for s in out["equipment_specs"] if s["equipment"] == ("Cdu" if "CDU" in line else "Generator"))
    bought = [a["duration"] for a in out["downstream"]["schedule_engine"]["procurement_activities"] if a["activity_name"].endswith(found["equipment"])]
    if days is None:
        assert found["source"] == "ontology_default" and bought == []
        assert any(time in found["not_read"] for time in ("5 months", "30 working days", "22 weeks", "30 days", "16 weeks"))
    else:
        assert (found["lead_time_days"], bought) == (days, [days]) and "source" not in found


def test_a_lead_time_in_a_spreadsheet_is_read(tmp_path):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    for row in (("Equipment", "Lead time"), ("Generator", "22 weeks"), ("Chiller", "60 days")):
        book.active.append(row)
    book.save(tmp_path / "list.xlsx")
    out = run("document_engine", {"file_path": "list.xlsx"})
    assert {s["equipment"]: s["lead_time_days"] for s in out["equipment_specs"] if "source" not in s} == {"Generator": 154, "Chiller": 60}


@pytest.mark.parametrize("header,row,wants", [
    (["Category", "Code", "Dimensions", "Unit", "Total quantity", "Unit Price", "Amount"], ["Sofa", "S1", "2x1", "pcs", 7, 1000, 7000], (7, 1000, 7000)),
    (["Description", "Unit", "Total Quantity", "Rate (SAR)"], ["Doors", "nr", 10, 500], (10, 500, 5000)),
    (["Description", "Unit", "Total Quantity", "Rate", "Amount (SAR)"], ["Doors", "nr", 10, 500, 5000], (10, 500, 5000)),
    (["No.", "Description", "Unit", "Qty", "Total Qty", "Unit Price", "Total Price"], [3, "Doors", "nr", 5, 10, 500, 5000], (10, 500, 5000)),
    (["Description", "Unit", "No.", "Rate", "Amount"], ["Doors", "nr", 10, 500, 5000], (10, 500, 5000)),
    (["Description", "Unit", "Amount"], ["Earth", "m3", 40], (40, 0, 0)),
    (["No.", "Description", "Unit", "Rate", "Amount"], [3, "Doors", "nr", 500, 5000], (None, 500, 5000)),
])
def test_a_column_of_a_bill_is_what_its_words_say(tmp_path, header, row, wants):
    (tmp_path / "bill.csv").write_text("\n".join(",".join(map(str, line)) for line in (header, row)), encoding="utf-8")
    out = run("boq_processor", {"file_path": "bill.csv"}, files_dir=str(tmp_path))
    item = out["line_items"][0]
    assert (item["quantity"], item["unit_cost"], item["total_cost"]) == wants
    assert item["description"] in ("Sofa", "Doors", "Earth")
    assert (wants[0] is None) == any("no column of quantities" in told for told in out["warnings"])


def build(action, said=None, **beside):
    from app.containers.construction import ConstructionContainer

    return asyncio.run(ConstructionContainer().process(said or {}, {"action": action, **beside}))


def test_no_action_of_construction_gives_something_for_nothing():
    import json
    from pathlib import Path

    card = json.loads((Path(__file__).resolve().parents[2] / "block_registry/construction/block.json").read_text(encoding="utf-8"))
    actions = next(field for field in card["inputs"] if field["name"] == "action")["options"]
    gives = [action for action in actions for said in ({}, {"project_name": "Tower"}) if not refused(build(action, said))]
    assert set(gives) == {"health_check"}
    for action, field in (("warranty_maintenance_schedule", "systems"), ("change_order_impact", "direct_cost"), ("value_engineering", "boq"),
                          ("risk_register_auto_populate", "risks"), ("om_manual_generator", "equipment_list")):
        assert field in build(action)["error"]
    assert refused(build("risk_register_auto_populate", {"risks": []})) and refused(build("intelligent_workflow", {"goal": "value engineering"}))
    assert build("rfi_generator", {"issues": []})["rfis"] == []  # looked through, and nothing to ask


def test_a_warranty_is_of_the_months_given_from_the_day_given():
    chiller = {"name": "Chiller", "type": "mechanical", "warranty_months": 12}
    out = build("warranty_maintenance_schedule", {"systems": [chiller, {"name": "Roof", "type": "waterproofing"}]}, handover_date="2026-01-01")
    own, usual = out["warranty_register"]
    assert (own["warranty_months"], own["warranty_expiry"], own["dlp_expiry"]) == (12, "2027-01-01", "2027-01-01")
    assert (usual["warranty_expiry"], usual["warranty_months_from"][:7]) == ("2031-01-01", "assumed") and any("Roof" in said for said in out["not_given"])
    assert {t["frequency"]: t["next_due"] for t in out["maintenance_schedule"]} == {"monthly": "2026-02-01", "quarterly": "2026-04-01", "annually": "2027-01-01", "5_yearly": "2031-01-01"}
    short = build("warranty_maintenance_schedule", {"systems": [{**chiller, "warranty_months": 1}]}, handover_date="2026-01-31")["warranty_register"][0]
    assert short["warranty_expiry"] == "2026-02-28"
    undated = build("warranty_maintenance_schedule", {"systems": [chiller]})
    assert undated["warranty_register"][0]["warranty_expiry"] is None and any("handover_date" in said for said in undated["not_given"])
    for wrong in ({"handover_date": "soon", "systems": [chiller]}, {"systems": [{**chiller, "warranty_months": "a year"}]}, {"systems": [{**chiller, "warranty_months": -3}]}):
        assert refused(build("warranty_maintenance_schedule", wrong))


def test_the_saving_told_is_of_the_bill_that_was_given():
    out = build("value_engineering", {"boq": [{"id": 1, "material_type": "steel", "quantity": 1, "total_cost": 1000}, {"id": 2, "material_type": "formwork", "total_cost": 1000}]})
    assert (out["current_project_cost"], out["impact_summary"]["cost_savings"], out["impact_summary"]["cost_savings_percent"]) == (2000, 200, 10)


def test_a_request_does_not_stand_in_for_somebody_else():
    run("billing", {"block": "chat"}, action="record_usage", user_id="alice")
    assert refused(run("billing", {"api_key": "alice"}, action="check_quota", user_id="carol"))
    assert run("billing", {}, action="check_quota", user_id="alice")["used"] == 1
    run("memory", {"action": "set", "key": "x", "value": 1}, _namespace="b")
    run("memory", {"action": "set", "key": "mine", "value": 1, "max_size": 1}, _namespace="a")
    assert run("memory", {"action": "get", "key": "x"}, _namespace="b")["hit"]


def test_the_role_named_is_one_that_has_the_block():
    key = run("auth", {"name": "web"}, action="create_key", role="pro")["api_key"]
    assert run("auth", {"api_key": key, "block": "billing"}, action="check_permission")["required_role"] == "admin"


def test_a_clash_is_committed_once_and_only_on_a_clear_yes():
    clash = {"id": 1, "clash_key": "c", "a_gid": "d", "b_gid": "p", "zone_gids": ["d"], "kind": "hard"}
    elements = {"d": {"discipline": "mechanical"}, "p": {"discipline": "plumbing"}}
    passed = lambda word: [{"vector_mm": [0, 0, -60], "monitors": {m: {"passed": word} for m in ("geometry", "boundary", "integrity")}}]
    assert refused(run("zone_resolver", {"action": "resolve", "clash": clash, "elements": elements, "candidates": passed("no")}))
    for _ in range(2):
        run("zone_resolver", {"action": "run", "elements": elements, "clashes": [{**clash, "candidates": passed(True)}]})
    assert run("zone_resolver", {"action": "committed"})["count"] == 1


def test_a_refused_bcf_export_leaves_no_file(tmp_path):
    from app.blocks.bcf_export import export_bcf

    good = SimpleNamespace(kind="clash", element_a="a", element_b="b", method="m")
    out = tmp_path / "x.bcfzip"
    with pytest.raises((TypeError, ValueError)):
        export_bcf([good, SimpleNamespace(kind="clearance", element_a="a", element_b="b", method="m", distance_m="0.05", required_clearance_m=0.3)], out, "T")
    assert not out.exists()
    export_bcf([good], out, "T")
    assert zipfile.ZipFile(out).testzip() is None


@pytest.mark.parametrize("choice", [{"message": {"content": "50 t at 12 m, and"}, "finish_reason": "length"}, {"message": {"content": ""}, "finish_reason": "stop"}])
def test_a_cut_or_empty_model_answer_is_no_answer(monkeypatch, choice):
    import httpx

    from app.blocks.knowledge import KnowledgeBlock

    async def post(self, url, **_):
        return httpx.Response(200, json={"choices": [choice]}, request=httpx.Request("POST", url))

    monkeypatch.setenv("KIMI_API_KEY", "k")
    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    assert asyncio.run(KnowledgeBlock()._llm_chat([]))["status"] == "error"


def test_an_answer_in_a_code_fence_is_read():
    from app.blocks.llm_enhancer import LLMEnhancerBlock

    assert LLMEnhancerBlock._parse_json_payload('```json\n{"additions": []}\n```') == {"additions": []}


def test_two_trees_have_two_hashes(tmp_path):
    from app.blocks.ingestion_provenance import hash_tree

    for folder, name, content in (("one", "a", "bc"), ("two", "ab", "c")):
        (tmp_path / folder).mkdir()
        (tmp_path / folder / name).write_text(content)
    assert hash_tree(str(tmp_path / "one")) != hash_tree(str(tmp_path / "two"))


def test_pipes_clash_by_their_outside_diameter():
    from app.blocks.piping_digital_thread.tables import outside_radius_m

    assert [round(outside_radius_m(b) * 2000, 1) for b in ('6"', "DN100", 'DN350', '36"')] == [168.3, 114.3, 355.6, 914.4]
    with pytest.raises(ValueError):
        outside_radius_m('5"')


def test_an_event_goes_to_graph_in_the_zone_it_names():
    from datetime import datetime

    from app.blocks.microsoft_365 import _in_utc

    assert _in_utc(datetime.fromisoformat("2026-12-27T10:00:00+03:00")) == "2026-12-27T07:00:00"
