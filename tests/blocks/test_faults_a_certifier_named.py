"""One case for each fault an independent certifier named, through run() as a product calls it."""
from __future__ import annotations

import importlib.util
import json
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    data = tmp_path / "data"
    data.mkdir()
    monkeypatch.setenv("DATA_DIR", str(data))
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    return data


def run(block, input=None, **beside):
    spec = importlib.util.spec_from_file_location(f"adapter_{block}", ROOT / "block_registry" / block / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    answer = adapter.run(input=input, **beside)
    return answer["result"] if isinstance(answer, dict) and answer.get("block_id") == block and "result" in answer else answer


def refused(block, input=None, **beside):
    with pytest.raises(RuntimeError) as no:
        run(block, input, **beside)
    return str(no.value)


SOURCE = '"""A block."""\n'


@pytest.mark.parametrize("code", [
    "from os import system as go\ngo('ls')\n", "import os as o\no.system('ls')\n", "from os import *\nsystem('ls')\n", "from subprocess import run\n",
])
def test_validation_finds_a_forbidden_name_under_another_name(code):
    assert run("validation", {"code": SOURCE + code}, action="security_scan")["passed"] is False
    assert run("validation", {"code": SOURCE + "import os\nos.path.join('system')\n"}, action="security_scan")["passed"] is True


def test_validation_says_what_was_not_compared():
    item = {"id": "1", "type": "slab", "cost": 100, "currency": "USD"}
    told = run("validation", {"item": item, "context": {"budget": 200}}, action="validate_pipeline")
    assert told["status"] == "warn" and "currency" in told["stages"][-1]["issues"][0]
    assert "operational" in run("validation", {"item": item}, action="validate_pipeline")["not_checked"]


def test_orchestrator_gives_the_initial_input_to_the_first_step():
    ask = {"block": "config", "params": {"action": "get"}}
    for call in ({"steps": [ask], "initial_input": {"block": "memory"}}, {"steps": [ask], "input": {"initial_input": {"block": "memory"}}}):
        given = call.pop("input", None)
        spec = importlib.util.spec_from_file_location("a", ROOT / "block_registry" / "orchestrator" / "block.py")
        adapter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(adapter)
        told = adapter.run(**call) if given is None else adapter.run(input=given, **call)
        assert "max_size" in told["final_output"]


def test_geometry_a_box_that_is_no_box_is_not_apart():
    box = [0, 0, 0, 1, 1, 1]
    assert run("geometry_engine", {"action": "aabb_overlaps", "box_a": box, "box_b": [1.5, 0, 0, 2, 1, 1], "pad": 0.5}) is True
    adapter = ROOT / "block_registry" / "geometry_engine" / "block.py"
    assert adapter.is_file()
    assert "finite" in refused("geometry_engine", {"action": "aabb_overlaps", "box_a": box, "box_b": box, "pad": float("nan")})
    assert json.loads((ROOT / "block_registry/clash_resolver/block.json").read_text(encoding="utf-8"))["requires"] == ["geometry_engine"]


def test_pdf_reads_beside_the_body_of_a_word_file(folder):
    docx = pytest.importorskip("docx")
    from docx.oxml import parse_xml
    names = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    word = docx.Document()
    word.sections[0].header.paragraphs[0].text = "Contract No HX-778"
    word.add_paragraph("The works start in March.")
    word.element.body.insert(1, parse_xml(f"<w:sdt {names}><w:sdtContent><w:p><w:r><w:t>Retention 5%</w:t></w:r></w:p></w:sdtContent></w:sdt>"))
    word.element.body.insert(2, parse_xml(f"<w:p {names}><w:r><w:pict><w:txbxContent><w:p><w:r><w:t>In a box</w:t></w:r></w:p></w:txbxContent></w:pict></w:r></w:p>"))
    word.save(folder / "a.docx")
    text = run("pdf", {"file_path": "a.docx"})["text"]
    assert all(words in text for words in ("HX-778", "March", "Retention 5%", "In a box"))


def test_pdf_reads_a_table_beside_the_body_of_a_word_file(folder):
    docx = pytest.importorskip("docx")
    from docx.shared import Cm
    word = docx.Document()
    section = word.sections[0]
    section.different_first_page_header_footer = True
    for place, words in ((section.header, "HX-778"), (section.footer, "Page foot"), (section.first_page_header, "Title block")):
        table = place.add_table(1, 2, Cm(15))
        table.cell(0, 0).text, table.cell(0, 1).text = words, "Rev 2"
        table.cell(0, 1).add_table(1, 1).cell(0, 0).text = f"inner of {words}"
    word.add_paragraph("The works start in March.")
    word.save(folder / "a.docx")
    text = run("pdf", {"file_path": "a.docx"})["text"]
    assert "The works start in March." in text
    assert all(f"{words}\tRev 2 inner of {words}" in text for words in ("HX-778", "Page foot", "Title block"))


def test_pdf_names_a_formula_without_a_result(folder):
    openpyxl = pytest.importorskip("openpyxl")
    book = openpyxl.Workbook()
    book.active.append(["Steel", 100, "=B1*2"])
    book.save(folder / "a.xlsx")
    assert "Sheet!C1" in run("pdf", {"file_path": "a.xlsx"})["incomplete"]
    # the same cell once a program has calculated it, and one whose result is an empty text
    with zipfile.ZipFile(folder / "a.xlsx") as old, zipfile.ZipFile(folder / "b.xlsx", "w") as new:
        for name in old.namelist():
            body = old.read(name)
            if name.endswith("sheet1.xml"):
                body = body.replace(b"<f>B1*2</f><v />", b"<f>B1*2</f><v>200</v>").replace(b"<f>B1*2</f><v></v>", b"<f>B1*2</f><v>200</v>").replace(b"<f>B1*2</f><v/>", b"<f>B1*2</f><v>200</v>")
            new.writestr(name, body)
    told = run("pdf", {"file_path": "b.xlsx"})
    assert "200" in told["text"] and "incomplete" not in told


def test_review_does_nothing_for_nobody():
    made = run("review", {"block_id": "pdf", "rating": 4, "review_text": "good"}, action="submit_review", user_id="u1", require_verified=False)["review_id"]
    assert "Nothing to update" in refused("review", {"review_id": made}, action="update_review", user_id="u1")
    assert "user_id" in refused("review", {"review_id": made, "user_id": "  "}, action="flag_review")
    assert "block_id" in refused("review", {}, action="get_rating")
    assert "user_id" in refused("review", {}, action="get_user_reviews")


def test_documentation_reads_a_signature_whole_and_functions_too():
    code = "def size(flow: float, /, head: float = 10.0, *rest, unit: str = 'm3/h', **more) -> float:\n    return 1\n\nclass A:\n    'x'\n    default_config: dict = {'rate': 5}\n"
    told = run("documentation", {"action": "extract_signature", "source_code": code, "method_name": "size"})
    assert told["signature"] == "size(flow: float, /, head: float=10.0, *rest, unit: str='m3/h', **more) -> float"
    assert [p["name"] for p in told["parameters"]] == ["flow", "head", "rest", "unit", "more"]
    assert run("documentation", {"action": "validate_docs", "source_code": code})["issues"] == ["Function size missing docstring"]
    assert "`rate`" in run("documentation", {"action": "generate_docs", "source_code": code})["markdown"]
    assert "block_id" in refused("documentation", {"action": "get_examples"})


def test_analytics_counts_requests_and_nothing_else():
    run("analytics", {"metric": "google_drive_requests", "value": 500}, action="track_event")
    run("analytics", {"metric": "google_drive_request_latency", "value": 80}, action="track_event")
    told = run("analytics", {}, action="cost_analysis", cost_per_1k_requests={"google_drive": 1000.0})
    assert told["total_cost_usd"] == 500.0 and told["metrics_not_counted"] == ["google_drive_request_latency"]


def test_jetson_asks_for_an_action():
    for nothing in (None, {}, 7, [1], "  "):
        refused("jetson_gateway", nothing)


def test_jetson_passes_over_a_device_that_does_not_answer(monkeypatch):
    from app.blocks.jetson_gateway import JetsonGatewayBlock
    asked = []

    async def call(self, device, *_):
        asked.append(device["id"])
        return {"status": "error", "error": "http_503"} if device["id"] == "one" else {"status": "success", "mode": "edge", "device_id": device["id"]}

    monkeypatch.setattr(JetsonGatewayBlock, "_call_device", call)
    monkeypatch.setenv("JETSON_FLEET_REGISTRY", json.dumps({"one": {"url": "http://a"}, "two": {"url": "http://b"}}))
    told = run("jetson_gateway", {"action_name": "drawing_qto"})
    assert told["device_id"] == "two" and "one" in told["devices_without_answer"][0]
    asked.clear()
    assert "503" in refused("jetson_gateway", {"action_name": "drawing_qto", "device_id": "one"}) and asked == ["one"]


def test_workbench_loses_no_change_in_another_encoding(folder):
    import asyncio
    from app.blocks.workbench import WorkbenchBlock
    (folder / "l.txt").write_bytes("prix 10 \u00e9t\u00e9".encode("latin-1"))
    block = WorkbenchBlock()

    def tool(cmd, cwd, timeout):
        (Path(cwd) / "l.txt").write_bytes("prix 20 \u00e9t\u00e9".encode("latin-1"))
        return {"returncode": 0, "stdout": "", "stderr": ""}

    block._cli_runner = tool
    told = asyncio.run(block.process({"brief": "raise it", "mutable_paths": ["l.txt"]}))["result"]
    assert told["changed_paths"] == ["l.txt"] and "-prix 10 \\xe9t\\xe9" in told["diff"] and "+prix 20" in told["diff"] and told["not_utf8"] == ["l.txt"]
    json.dumps(told).encode("utf-8")
    assert "brief" in asyncio.run(block.process({"brief": "   ", "mutable_paths": ["l.txt"]}))["error"]


def test_workbench_ends_all_that_the_tool_started():
    import asyncio
    import time
    from app.blocks.workbench import WorkbenchBlock
    child = "import time; time.sleep(25)"
    parent = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {child!r}])"
    began = time.time()
    told = asyncio.run(WorkbenchBlock()._run_cli([sys.executable, "-c", parent], ".", 1.5))
    assert told["returncode"] == -1 and "Timed out" in told["stderr"] and time.time() - began < 12


def test_failover_a_request_says_nothing_beside_the_input_of_a_block(folder, tmp_path):
    (tmp_path / "secret").mkdir()
    ask = {"payload": {"action": "hash_tree"}, "params": {"root": str(tmp_path / "secret")}}
    refused("failover", ask, chain=["ingestion_provenance"])
    assert "payload" in refused("failover", {"payload": {"a": 1}, "params": {"a": 2}}, chain=["config"])


def test_maximo_reads_its_own_names():
    told = run("ibm_maximo_connector", {"action": "normalise", "resource": "assets", "raw": [{"spi:assetnum": "11430", "spi:siteid": "BEDFORD"}]})
    assert told["events"][0]["payload"]["asset_id"] == "11430" and told["events"][0]["payload"]["siteid"] == "BEDFORD"
    told = run("ibm_maximo_connector", {"action": "normalise", "resource": "workorders", "raw": [{"wonum": "1201", "assetnum": "11430", "status": "WAPPR"}]})
    assert told["events"][0]["payload"] == {"wo": "1201", "asset_id": "11430", "status": "WAPPR"}


def test_reasoner_without_a_key_is_an_error_by_name(monkeypatch):
    from app.core.llm_config import _llm_config
    from app.schemas.project_session import ProjectSession
    key = _llm_config()["env_key"]
    monkeypatch.delenv(key, raising=False)
    assert key in refused("project_reasoner", {"request": "Which concrete?"}, session=ProjectSession.new("s"))
    refused("project_reasoner", 5, session=ProjectSession.new("s"))


def test_geolocation_short_steps_add_up():
    for n in range(101):
        told = run("geolocation_tracking", {"entity_id": "w", "lat": 10 + n * 4e-7, "lng": 20, "seq": n})  # 4.4 cm a step
    assert abs(told["total_km"] - 0.0044) < 0.0001
    refused("geolocation_tracking", {"operation": "eta", "distance_km": 5, "speed_kmh": float("nan")})


def test_video_trigger_takes_a_list_of_types():
    event = {"source_id": "s", "camera_id": "c", "anomalies": [{"anomaly_type": "fire", "severity": "high"}]}
    assert "list" in refused("video_anomaly_trigger", {"metadata": event}, notify_on_types="fireworks", send_notification="false")


def test_chunker_keeps_a_list_in_its_section():
    law = ("Section 5 Duties\nAn insurer shall:\n1. Keep accounts.\n2. File them.\nSection 5A Exemptions\nNone.\nAppendix 1\nForms\n1. Form A\nUse it.\n2. Form B\nUse it too.")
    told = run("regulatory_chunker", {"text": law, "doc": "act"})
    assert [c["section"] for c in told["chunks"]] == ["act s.5", "act s.5A", "act Appendix 1", "act Appendix 1 s.1", "act Appendix 1 s.2"]
    # a guideline with bare numbers whose sentence happens to begin a line with "Section 133 of"
    told = run("regulatory_chunker", {"text": "1. Scope\nThis is issued under\nSection 133 of the Ordinance.\n2. Fees\nNone.", "doc": "g"})
    assert [c["section"] for c in told["chunks"]][0] == "g s.1" and "g s.2" in [c["section"] for c in told["chunks"]]


@pytest.mark.parametrize("number", ["5", "5A", "5.2", "5.2A", "64ZZH", "80CCD", "115JB", "45-IA", "2-201", "3(1)", "3(1)(a)", "12A.3", "7Xyz", "5bis"])
def test_chunker_keeps_the_whole_number_of_a_section(number):
    for law, label in ((f"Section {number} Title\nBody.\nSection 200 Last\nEnd.", f"act s.{number}"), (f"Section {number}. Title\nBody.\nSection 200\nEnd.", f"act s.{number}"),
                       (f"Section 1\nOne.\nAppendix {number}\nForms", f"act Appendix {number}"), (f"Section 1\nOne.\nAnnex {number}\nForms", f"act Annex {number}")):
        told = run("regulatory_chunker", {"text": law, "doc": "act"})
        assert label in [c["section"] for c in told["chunks"]] and told["count"] == 2 and "labels_used_more_than_once" not in told


def test_chunker_takes_no_title_for_a_number():
    for law, label in (("Section 5.Duties\nBody.", "act s.5"), ("SECTION 5-FEES\nBody.", "act s.5-FEES"), ("Section 5(Repealed)\nBody.", "act s.5"),
                       ("Annex to the contract\nBody.", "act Annex"), ("Annex\nA broker shall act.", "act Annex"), ("80CCD. Pension\nBody.", "act s.80CCD")):
        assert [c["section"] for c in run("regulatory_chunker", {"text": law, "doc": "act"})["chunks"]] == [label]


def test_a_token_opens_the_estate_it_was_issued_for():
    who = {"action": "issue", "principal_id": "cara", "tenant_id": "acme", "estate_id": "e1"}
    first = run("estate_bearer_auth", who, pepper="p")["token"]
    run("estate_bearer_auth", {**who, "tenant_id": "globex", "estate_id": "e9", "role": "admin"}, pepper="p")
    ask = {"action": "resolve", "authorization": f"Bearer {first}"}
    assert "denied" in refused("estate_bearer_auth", {**ask, "tenant_id": "globex", "estate_id": "e9"}, pepper="p")
    assert run("estate_bearer_auth", {**ask, "tenant_id": "acme", "estate_id": "e1"}, pepper="p")["role"] == "viewer"


def test_heal_approval_for_somebody_and_two_names_two_digests():
    refused("heal_approval", {"action": "create", "tenant_id": None, "principal_id": None, "action_id": None})
    digest = [run("heal_approval", {"action": "digest", "tenant_id": t, "action_id": a, "principal_id": "u"})["digest"] for t, a in (("a:b", "c"), ("a", "b:c"), ("a\\", "b"), ("a", "\\b"))]
    assert len(set(digest)) == 4


def test_sub_agent_needs_a_task_and_a_name():
    refused("sub_agent_runtime", {"action": "spawn", "payload": {"task": "   "}})
    assert "agent_id" in refused("sub_agent_runtime", {"action": "reap"})


def test_search_the_mock_is_for_test_runs(monkeypatch):
    monkeypatch.setenv("ENV", "production")
    assert "made-up" in refused("search", "x", provider="mock")
    assert "product's to say" in refused("search", {"query": "x", "engines": ["yahoo"]})


def test_mcp_names_what_it_could_not_load(monkeypatch):
    import app.blocks as blocks

    class Registry(dict):
        def __getitem__(self, name):
            if name == "broken":
                raise ImportError("no such package")
            return super().__getitem__(name)

    monkeypatch.setattr(blocks, "BLOCK_REGISTRY", Registry(broken=None, config=blocks.get_block("config")))
    from app.blocks.mcp_adapter import MCPAdapterBlock
    tools, not_loaded = MCPAdapterBlock._catalog()
    assert [t["name"] for t in tools] == ["config"] and "no such package" in not_loaded["broken"]
    for wrong in ("  ", 7):
        refused("mcp_adapter", wrong)


def test_program_finds_a_week_in_terms_of_any_length():
    def week(n):
        return {"number": n, "theme": f"Theme {n}", "readings": [], "case": {"title": f"Case {n}", "decision_question": "Go?"}, "deliverable": {"title": "Memo", "brief": "b", "pages": 1}}

    track = {"schema_version": "track.v1", "id": "ops", "name": "Ops", "audience": "x", "length_weeks": 8, "hours_per_week": 8,
             "rubric": {"bands": {"A": 90, "B": 80, "C": 70, "rewrite_below": 70}, "criteria": [{"name": f"C{n}", "full_marks": "m"} for n in range(5)]},
             "weights": {"memos": 50, "defenses": 30, "capstone": 20},
             "terms": [{"number": 1, "name": "One", "outcome": "o1", "weeks": [week(n) for n in range(1, 7)]}, {"number": 2, "name": "Two", "outcome": "o2", "weeks": [week(7), week(8)]}]}

    def ask(**said):
        return run("program_engine", {"track": track, **said})

    session = {"week": 5, "kind": "framework", "offset": 0, "minutes": 90, "date": "2026-10-05", "name": "Framework"}
    told = ask(operation="session_prompt", week=5, session=session)["result"]
    assert "Theme 5" in told and "Term 1: One" in told
    assert "o2" in ask(operation="defense_prompt", week=7)["result"]
    assert ask(operation="defense_prompt", week=-5)["status"] == "error"
    assert ask(operation="calendar", start="2026-10-05", today="2026-11-03")["result"]["current_week"] == 5
    # by hand: memos 85 x 50, defenses 50 x 30, over 80
    assert ask(operation="average", memo_totals=[90, 80, None], defense_results=["PASS", "FAIL"])["result"]["average"] == 71.875
