"""What a product says beside ``input`` is used, a request cannot change it, and a word nobody knows is refused.

The same tries on every block, through both of its doors: ``run()`` of the folder a product copies, and the Store's class.
A field is said beside the input alone, in it alone, alike in both, and differently in the two. The first three give one
answer; the fourth is refused, and the refusal names the field. Two values of a field must also give two answers: a field
that is dropped in both places would pass for one that is read.
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import secrets
import sys
from pathlib import Path

import pytest

from app.blocks import get_block
from app.core.one_call import NotOneCall, one_call
from tests.blocks.as_the_program import by_the_program
from tests.blocks.primavera_files import yard_xer

ROOT = Path(__file__).resolve().parents[2]
REGISTRY = ROOT / "block_registry"
IFC = str(ROOT / "tests" / "fixtures" / "sample_office.ifc")
WEEK = {"work_weekdays": [0, 1, 2, 3, 4], "project_start": "2026-03-02"}
CHAIN = [{"id": "A", "duration": 5}, {"id": "B", "duration": 3, "predecessors": ["A"]}, {"id": "C", "duration": 6}]
BILL = [{"item_key": "c30", "quantity": 100, "unit": "m3", "rate": 300}]
BOXES = [{"id": "a", "element_type": "IfcWall", "discipline": "s", "min": [0, 0, 0], "max": [2, 2, 2]},
         {"id": "b", "element_type": "IfcDuctSegment", "discipline": "m", "min": [1, 1, 1], "max": [3, 3, 3]}]
CLASHES = [{"id": "c1", "title": "Duct through wall", "element_a": "a", "element_b": "b", "intersection_center": [1, 1, 1]}]
CELLS = [{"row_key": "r1", "column": "Qty", "value": 5, "type": "number"}]
PAST = {name: [{"date": day, "value": value} for day, value in zip(("2026-01-02", "2026-03-31", "2026-06-30"), values)]
        for name, values in {"a": (50, 55, 60), "b": (80, 75, 72), "index": (400, 410, 420)}.items()}
#: What differs from one call to the next and says nothing of what was asked.
PASSING = {"extracted_at", "at", "ts", "duration_ms", "created_at", "expires_at", "started_at", "received_at", "request_id", "evidence_id", "hash",
           "timestamp", "entry_id", "bytes", "guid", "auth_url"}


def a_dxf(place: Path, name: str, side: float) -> str:
    ezdxf = pytest.importorskip("ezdxf")
    doc = ezdxf.new(units=6)
    doc.modelspace().add_lwpolyline([(0, 0), (side, 0), (side, side), (0, side)], close=True, dxfattribs={"layer": "SLAB"})
    doc.modelspace().add_text("DRAWING NO: A-101", height=0.2, dxfattribs={"insert": (1, 1)})
    doc.saveas(place / name)
    return str(place / name)


def a_pdf(place: Path, name: str, grade: str) -> Path:
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    for n in range(3):
        doc.new_page().insert_text((50, 100), f"{n + 1}.1 Concrete shall be grade {grade} to BS EN 206 in every foundation of part {n + 1}.")
    doc.save(place / name)
    return place / name  # spec_analyzer takes no path in text, for a request can send one


def a_xer(place: Path, name: str, **more) -> str:
    (place / name).write_text(yard_xer(**more), encoding="utf-8")
    return str(place / name)


def steps(place: Path) -> dict:
    (place / "steps").mkdir(exist_ok=True)
    (place / "steps" / "0001_a.sql").write_text("CREATE TABLE a (x);", encoding="utf-8")
    (place / "steps" / "0002_b.sql").write_text("CREATE TABLE b (x);", encoding="utf-8")
    return {"database": str(place / "app.db"), "steps": str(place / "steps")}


#: Block -> what a call needs, from a folder of its own, and the tries: (field, one value, another value). A field whose two values cannot
#: give two answers here, for the service behind the block is not set up, stands in ``ALIKE``.
BLOCKS = {
    "primavera": (lambda p: {"action": "critical_path", "activities": CHAIN, **WEEK}, [
        ("action", "critical_path", "write_excel"), ("holidays", ["2026-03-04"], ["2026-03-04", "2026-03-05"]), ("near_critical_band_days", 1, 3),
        ("project_start", "2026-03-02", "2026-04-06"), ("activities", CHAIN, CHAIN[:1])]),
    "primavera file": (lambda p: {"action": "read", "content": yard_xer()}, [("project", "SOUTH", "NORTH"), ("content", yard_xer(), yard_xer(data_date="2026-03-08 07:00"))]),
    "cpm_engine": (lambda p: {"action": "compute", "activities": CHAIN, **WEEK}, [
        ("action", "compute", "gantt"), ("holidays", ["2026-03-04"], ["2026-03-04", "2026-03-05"]), ("near_critical_band_days", 1, 3),
        ("project_start", "2026-03-02", "2026-04-06"), ("activities", CHAIN, CHAIN[:1])]),
    "primavera_parser": (lambda p: {"file_path": a_xer(p, "a.xer")}, [
        ("file_path", lambda p: a_xer(p, "a.xer"), lambda p: a_xer(p, "b.xer", data_date="2026-03-08 07:00")), ("critical_float_days", 0, 99),
        ("max_activities", 1, 2), ("project", "SOUTH", "NORTH")]),
    "drawing_qto": (lambda p: {"file_path": a_dxf(p, "a.dxf", 5)}, [
        ("action", "measure", "title_block"), ("min_area_m2", 0.5, 100), ("area_layer_filter", ["SLAB"], ["WALL"]), ("height_m", 0.2, 0.3),
        ("file_path", lambda p: a_dxf(p, "a.dxf", 5), lambda p: a_dxf(p, "b.dxf", 7))]),
    "bim": (lambda p: {"action": "parse_ifc", "file_path": IFC}, [
        ("action", "parse_ifc", "extract_dwg_metadata"), ("element_types", ["IfcWall"], ["IfcSlab"]), ("file_path", IFC, "no.ifc")]),
    "bim box": (lambda p: {"action": "spatial_query", "file_path": IFC, "bbox": [0, 0, 0, 1, 1, 1]}, [
        ("bbox", [0, 0, 0, 1, 1, 1], [-100, -100, -100, 100, 100, 100]), ("timeout_s", 60, 0)]),
    "bim_extractor": (lambda p: {"file_path": IFC}, [
        ("max_rows", 1, 200), ("element_types", ["IfcWall"], ["IfcSlab"]), ("run_clash_detection", True, False), ("file_path", IFC, "no.ifc")]),
    "construction_v2": (lambda p: {"text": "Pour 30 m3 of concrete within 5 days and 12 m of kerb."}, [
        ("analysis_type", "contract", "schedule"), ("max_measurements", 1, 2), ("extract_materials", True, False), ("text", "Pour 30 m3.", "Pour 40 m3.")]),
    "formula_executor": (lambda p: {"formula_key": "concrete_volume", "input_values": {"length_m": 10, "width_m": 8, "thickness_m": 0.2}}, [
        ("operation", "run", "describe"), ("input_values", {"length_m": 10, "width_m": 8, "thickness_m": 0.2}, {"length_m": 5, "width_m": 8, "thickness_m": 0.2}),
        ("formula_key", "concrete_volume", "unit_cost_total")]),
    "google_drive": (lambda p: {}, [("operation", "auth", "list"), ("limit", 5, 0), ("folder_id", "abc", "a'b"), ("query", "plan", "it's")]),
    "onedrive": (lambda p: {}, [("operation", "auth", "list"), ("limit", 5, 0), ("folder_id", "abc", "a'b"), ("query", "plan", "it's")]),
    "historical_benchmark": (lambda p: {"series": PAST, "benchmark": "index", "start": "2026-01-02", "end": "2026-06-30"}, [
        ("benchmark", "index", "a"), ("end", "2026-06-30", "2026-03-31"), ("items", ["a"], ["a", "b"]), ("series", PAST, {**PAST, "b": PAST["index"]})]),
    "learning_engine": (lambda p: {"operation": "record_correction", "formula_id": "f", "predicted": 100, "actual": 110}, [
        ("operation", "record_correction", "status"), ("formula_id", "f", "g"), ("actual", 110, 120), ("min_samples_for_training", 5, 1),
        ("promotion_mae_threshold", 0.05, 0)]),
    "migration": (lambda p: {"action": "migrate"}, [("action", "migrate", "list_pending"), ("to_version", 1, 2), ("dry_run", True, False)]),
    "procore_cde_client": (lambda p: {"action": "get_document", "project_id": "1", "document_id": "2"}, [
        ("action", "get_document", "post_mail"), ("project_id", "1", "../9"), ("document_id", "2", "a b")]),
    "recommendation_template": (lambda p: {"variance_data": [{"item": "x", "variance_pct": 12, "cost_impact": 400}, {"item": "y", "variance_pct": 60, "cost_impact": 900}]}, [
        ("operation", "recommend", "list_rules"), ("max_recommendations", 1, 2), ("currency", "EUR", "SAR"), ("include_action_items", True, False),
        ("variance_data", [{"item": "x", "variance_pct": 12}], [{"item": "z", "variance_pct": 12}])]),
    "sap_odata_connector": (lambda p: {"action": "list_gl_accounts"}, [("action", "status", "capabilities"), ("top", 5, 6), ("where", "a", "b"), ("select", ["A"], ["B"])]),
    "spec_analyzer": (lambda p: {"file_path": a_pdf(p, "a.pdf", "C40/50")}, [
        ("max_pages", 1, 2), ("file_path", lambda p: a_pdf(p, "a.pdf", "C40/50"), lambda p: a_pdf(p, "b.pdf", "C30/37"))]),
    "spec_analyzer text": (lambda p: {"text": "Concrete shall be C40/50 to BS EN 206."}, [("text", "Concrete shall be C40/50.", "Concrete shall be C30/37.")]),
    "sympy_reasoning": (lambda p: {"boq_data": BILL, "historical_benchmarks": {"c30": {"avg_cost": 240}}}, [
        ("variance_threshold_pct", 10, 50), ("historical_benchmarks", {"c30": {"avg_cost": 240}}, {"c30": {"avg_cost": 100}}),
        ("boq_data", BILL, [{**BILL[0], "quantity": 7}])]),
    "sympy_reasoning sum": (lambda p: {"expression": "2 + 2"}, [("expression", "2 + 2", "2 + 3")]),
    "vdc_bcf_export": (lambda p: {"clashes": CLASHES, "output_path": str(p / "a.bcfzip")}, [
        ("action", "export", "import"), ("output_path", lambda p: str(p / "a.bcfzip"), lambda p: str(p / "b.bcfzip")), ("clashes", CLASHES, CLASHES * 0)]),
    "vdc_clash_detection": (lambda p: {"elements": BOXES}, [("action", "detect", "export"), ("elements", BOXES, BOXES[:1])]),
    "whatsapp_webhook": (lambda p: {"action": "status"}, [("action", "status", "window")]),
    "whatsapp_webhook window": (lambda p: {"action": "window"}, [("to", "+15550100", "+15550101")]),
    "audit": (lambda p: {"action": "query", "tenant_id": "yard"}, [("limit", 5, 0), ("event", "opened", 7)]),
    "audit_chain": (lambda p: {"action": "verify_chain", "tenant_id": "yard"}, [("action", "verify_chain", "no_such")]),
    "multi_tenant_rbac": (lambda p: {"action": "check", "tenant_id": "yard", "user_id": "ana", "permission": "a"}, [("permission", "a", "b"), ("resource_id", "n", "s")]),
    "database": (lambda p: {"action": "query", "sql": "select 1 as a"}, [("action", "query", "health"), ("sql", "select 1 as a", "select 2 as a"), ("params", [1], ["x"])]),
    "user_auth": (lambda p: {"action": "people"}, [("action", "people", "check"), ("limit", 1, 0), ("role", "admin", "user")]),
    "connector_sheet_write": (lambda p: {"action": "diff", "target": "s1", "updates": CELLS}, [
        ("action", "diff", "health"), ("target", "s1", "s2"), ("updates", CELLS, [{**CELLS[0], "value": 6}]), ("current", {"r1/Qty": 4}, {"r1/Qty": 5})]),
    "connector_messaging": (lambda p: {"action": "send", "to": "+15550100", "body": "hi"}, [("action", "health", "send"), ("to", "+15550100", "+15550101"), ("body", "hi", "  ")]),
    "code": (lambda p: {"operation": "analyze", "code": "a = 1\n"}, [("operation", "analyze", "run"), ("code", "a = 1\n", "def f():\n    pass\n"), ("timeout", 5, 99), ("language", "python", "cobol")]),
    "formula_executor_v2": (lambda p: {"task": "add a", "variables": {"a": 1}}, [("task", "add a", "add b"), ("variables", {"a": 1}, {"not a name": 1})]),
    "library_container": (lambda p: {"action": "list_backends"}, [("action", "list_backends", "evaluate")]),
    "library_container sum": (lambda p: {"action": "evaluate", "backend": "sympy", "expression": "x"}, [("backend", "abacus", "slide rule"), ("variables", {"x": 1}, {"1": 1})]),
    "pint_validation": (lambda p: {"value": 30, "unit": "m3"}, [("value", 30, 31), ("unit", "m3", "kg"), ("metric", "volume_m3", "temperature_degc"),
                                                              ("context", {"metric": "volume_m3"}, {"metric": "temperature_degc"})]),
    "sandbox": (lambda p: {"action": "check_safety", "code": "a = 1"}, [("action", "check_safety", "no_such"), ("code", "a = 1", "import os\nos.system('x')"), ("language", "python", "bash")]),
    "project_reasoner": (lambda p: {"request": "what is late"}, [("request", "what is late", "  "), ("document_excerpts", [{"snippet": "a"}], [{"snippet": "b"}])]),
    "kernel_harness": (lambda p: {"folder": str(p / "yard"), "company": "Yard", "user": "7", "question": "what"}, [("question", "what", "why"), ("user", "7", "assistant-keeper")]),
}
#: What is not set up here answers both values alike, or refuses before it looks at them.
ALIKE = {("formula_executor_v2", "task"), ("sap_odata_connector", "top"), ("sap_odata_connector", "where"), ("sap_odata_connector", "select"), ("whatsapp_webhook window", "to"), ("project_reasoner", "document_excerpts"),
         ("connector_messaging", "to"), ("kernel_harness", "question"), ("bim_extractor", "max_rows"), ("multi_tenant_rbac", "resource_id"),
         ("multi_tenant_rbac", "permission"), ("recommendation_template", "include_action_items"), ("audit", "event"), ("user_auth", "role"),
         ("database", "params"), ("sandbox", "language"), ("library_container sum", "variables"), ("construction_v2", "extract_materials"), ("primavera_parser", "project"),
         ("primavera file", "project"), ("drawing_qto", "min_area_m2")}
NO_CLASS = {"kernel_harness"}
TRIES = [(name, *each) for name, (_, tries) in BLOCKS.items() for each in tries]


@pytest.fixture(autouse=True)
def _nothing_is_set_up(monkeypatch):
    for name in ("WHATSAPP_PHONE_NUMBER_ID", "SAP_ODATA_BASE_URL", "PROCORE_ACCESS_TOKEN", "LOCATION_FACTORS_PATH", "RECOMMENDATION_RULES_PATH", "SANDBOX_RUNNER_URL",
                 "SANDBOX_ALLOW_IN_PROCESS", "GOOGLE_ACCESS_TOKEN", "GOOGLE_REFRESH_TOKEN", "GOOGLE_SERVICE_ACCOUNT_JSON", "ONEDRIVE_ACCESS_TOKEN", "ONEDRIVE_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("AUTH_SECRET", secrets.token_urlsafe(48))
    monkeypatch.setattr(sys, "path", list(sys.path))
    before = set(sys.modules)
    yield
    # a folder's code is loaded under its own name; another test loads a copy of the same folder under that name
    for name in [n for n, m in sys.modules.items() if n not in before and n.split(".")[0] not in ("app", "block_registry")
                 and str(getattr(m, "__file__", None) or "").startswith(str(REGISTRY))]:
        del sys.modules[name]


def _folder(name):
    """The block's own folder, loaded as a product loads it."""
    path = REGISTRY / name / "block.py"
    spec = importlib.util.spec_from_file_location(f"one_call_{name}", path)
    module = importlib.util.module_from_spec(spec)
    try:
        spec.loader.exec_module(module)
    except ModuleNotFoundError as exc:
        if exc.name in ("regex",):
            pytest.skip(f"{exc.name} is not installed here")
        raise
    return module


def _said(answer):
    """An answer without what passes: the same call gives the same."""
    if isinstance(answer, dict):
        return {k: _said(v) for k, v in answer.items() if k not in PASSING}
    return [_said(v) for v in answer] if isinstance(answer, (list, tuple)) else answer


class Doors:
    def __init__(self, name, door, tmp_path, monkeypatch):
        self.name, self.block, self.door, self.tmp, self.set, self.n = name, name.split()[0], door, tmp_path, monkeypatch, 0

    def ask(self, inside, beside, also=None):
        """One call in a folder of its own, for a block that keeps something must not remember the call before."""
        self.n += 1
        place = self.tmp / f"place{self.n}"
        place.mkdir()
        self.set.setenv("DATA_DIR", str(place))
        self.set.setenv("DATABASE_URL", f"sqlite:///{(place / 'app.db').as_posix()}")
        need = BLOCKS[self.name][0](place)
        value = lambda fields: {k: v(place) if callable(v) else v for k, v in fields.items()}
        inside, beside = value(inside), value(beside)
        rest = {k: v for k, v in need.items() if k not in inside and k not in beside}
        if self.block in ("audit", "audit_chain", "multi_tenant_rbac"):  # who and for which customer are only ever the product's
            beside = {**{k: rest.pop(k) for k in ("tenant_id", "user_id") if k in rest}, **beside}
        inside = by_the_program({**rest, **inside, **(also or {})})  # a place in text is no request's: test_places_are_the_programs
        self.set.chdir(place)
        if self.door == "class":
            config = {"database": steps(place)["database"], "migrations_dir": steps(place)["steps"]} if self.block == "migration" else {}
            block = get_block(self.block)(config=config)
            out = asyncio.run(block.process(inside, beside))
        else:
            if self.block == "migration":
                beside = {**steps(place), **beside}
            if self.block in ("audit", "audit_chain", "multi_tenant_rbac"):
                beside = {"database_url": f"sqlite:///{(place / 'own.db').as_posix()}", **beside}
            try:
                out = _folder(self.block).run(input=inside, **beside)
            except RuntimeError as exc:  # some folders raise a refusal with its reason
                out = {"status": "error", "error": str(exc)}
        words = json.dumps(_said(out), default=str)
        for where in (json.dumps(str(place))[1:-1], json.dumps(json.dumps(str(place))[1:-1])[1:-1], place.as_posix()):
            words = words.replace(where, "HERE")
        return json.loads(words)


@pytest.fixture(params=["run", "class"])
def doors(request, tmp_path, monkeypatch):
    def of(name):
        if request.param == "class" and name.split()[0] in NO_CLASS:
            pytest.skip("the Store holds no class of it")
        return Doors(name, request.param, tmp_path, monkeypatch)

    return of


def _refused(out, *names):
    words = json.dumps({k: v for k, v in out.items() if k not in ("not_given", "input_values")})
    done = out.get("status") in ("ok", "success", "partial") or (out.get("status") is None and not out.get("error"))
    return not done and all(name in words for name in names)


@pytest.mark.parametrize("name,field,one,other", TRIES, ids=[f"{t[0]}-{t[1]}" for t in TRIES])
def test_what_the_product_says_is_used_and_not_the_requests_to_change(doors, name, field, one, other):
    door = doors(name)
    beside, inside = door.ask({}, {field: one}), door.ask({field: one}, {})
    assert beside == inside, "beside the input it is not read as in it"
    assert door.ask({field: one}, {field: one}) == beside, "said alike in both it is another call"
    if (name, field) not in ALIKE:
        assert door.ask({}, {field: other}) != beside, "the two values give one answer: is it read at all?"
    for a, b in ((one, other), (other, one)):
        out = door.ask({field: a}, {field: b})
        assert _refused(out), out
        assert any(word in json.dumps(out) for word in (field, *(k for k in (one if isinstance(one, dict) else ())))), out


@pytest.mark.parametrize("name", BLOCKS)
def test_a_word_that_is_not_known_is_refused_by_its_name(doors, name):
    door = doors(name)
    for inside, beside in (({}, {"holydays": ["2026-03-04"]}), ({"holydays": ["2026-03-04"]}, {})):
        out = door.ask(inside, beside)
        assert _refused(out, "holydays"), out


def test_every_block_carries_the_same_file():
    ours = (ROOT / "app" / "core" / "one_call.py").read_text(encoding="utf-8")
    copies = sorted(REGISTRY.glob("*/*/onecall.py"))
    assert len(copies) >= 18 and [p for p in copies if p.read_text(encoding="utf-8") != ours] == []


@pytest.mark.parametrize("inside,beside,answer", [
    ({"a": 1}, {"b": 2}, {"a": 1, "b": 2}), ({"a": None}, {"a": 1}, {"a": 1}), (None, None, {}), ({"a": [1, 2]}, {"a": (1, 2)}, {"a": (1, 2)}), ({"a": 5}, {"a": 5.0}, {"a": 5.0}),
    ({"path": "x"}, {"a": 1}, {"file_path": "x", "a": 1}), ({"path": "x"}, {"file_path": "x"}, {"file_path": "x"}),
])
def test_one_call_is_made_of_two_places(inside, beside, answer):
    assert one_call(inside, beside, ("a", "b", "file_path"), (("file_path", "path"),)) == answer


@pytest.mark.parametrize("inside,beside,why", [
    ({"a": 1}, {"a": 2}, "a is said beside the input and differently in it"), ({"a": True}, {"a": 1}, "a is said"), ({"a": "5"}, {"a": 5}, "a is said"),
    ({"path": "x"}, {"file_path": "y"}, "path and file_path, one field by two names"), ({"path": "x", "file_path": "y"}, {}, "are given and differ"),
    ({"filepath": "x"}, {}, "did you mean 'file_path'"), ({}, {"zz": None}, "no field 'zz'"), ("x", {}, "must be an object"), ({"a": {"b": [1]}}, {"a": {"b": [2]}}, "a is said"),
])
def test_what_is_not_one_call_is_refused_with_the_field(inside, beside, why):
    with pytest.raises(NotOneCall, match="^") as refusal:
        one_call(inside, beside, ("a", "b", "file_path"), (("file_path", "path"),))
    assert why in str(refusal.value)

