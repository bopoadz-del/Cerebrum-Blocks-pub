"""Where a file or a folder is, is the program's word, and a sign-in the operator set is the operator's.

Before: with an ordinary key ``primavera`` wrote over any .xlsx on the server, and read any .xer whose path was sent; and a
drive the operator had signed in to was open to every key."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app.dependencies as server
from app.core.one_call import NotOneCall, one_call
from app.main import app
from tests.blocks.primavera_files import yard_xer

ROOT = Path(__file__).resolve().parents[2]
WORK = [{"id": "A", "name": "Dig", "duration": 3}]
CLASH = [{"id": "c1", "title": "Duct", "element_a": "a", "element_b": "b", "intersection_center": [1, 1, 1]}]
YARD, ROAD, OPERATOR = "yard-key-0001", "road-key-0002", "cb_dev_key"


@pytest.fixture
def ask(monkeypatch, tmp_path):
    import app.routers.upload as upload

    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setattr(upload, "DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CEREBRUM_API_KEY_YARD", YARD)
    monkeypatch.setenv("CEREBRUM_API_KEY_ROAD", ROAD)
    for name in ("GOOGLE_SERVICE_ACCOUNT_JSON", "GOOGLE_REFRESH_TOKEN", "ONEDRIVE_REFRESH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(server, "block_instances", server._Instances())
    server.auth_manager.reload()
    client = TestClient(app)

    def post(key, path, body=None, **more):
        return client.post(path, headers={"Authorization": f"Bearer {key}"}, **({"json": body} if body is not None else {}), **more)

    yield post
    monkeypatch.undo()
    server.auth_manager.reload()


@pytest.fixture
def theirs(tmp_path):
    """Files of another customer."""
    (tmp_path / "theirs.xer").write_text(yard_xer(), encoding="utf-8")
    (tmp_path / "theirs.xlsx").write_bytes(b"theirs")
    (tmp_path / "theirs.pdf").write_bytes(b"%PDF-1.4 theirs")
    return tmp_path


def _calls(at):
    xer, xlsx, pdf = str(at / "theirs.xer"), str(at / "theirs.xlsx"), str(at / "theirs.pdf")
    return {
        "primavera reads": ("primavera", {"action": "read", "file_path": xer}), "primavera compares": ("primavera", {"action": "compare", "baseline": xer, "update": {"file_path": xer}}),
        "primavera writes": ("primavera", {"action": "write_excel", "activities": WORK, "output_path": xlsx, "overwrite": True}), "parser": ("primavera_parser", {"file_path": xer}), "parser bare": ("primavera_parser", xer),
        "cpm writes": ("cpm_engine", {"action": "write_excel", "activities": WORK, "path": xlsx, "overwrite": True}), "drawing": ("drawing_qto", {"action": "read", "file_path": pdf}),
        "model": ("bim_extractor", {"file_path": pdf}), "folder": ("bim", {"action": "index_folder", "folder_path": str(at)}), "versions": ("bim", {"action": "compare_versions", "old_version": pdf, "new_version": pdf}),
        "clashes": ("vdc_bcf_export", {"clashes": CLASH, "output_path": xlsx, "overwrite": True}), "specification": ("spec_analyzer", {"file_path": pdf}),
        "container schedule": ("construction", {"action": "parse_primavera_schedule", "file_path": xer}), "container contract": ("construction", {"action": "claims_builder", "contract_file": pdf}),
        "container photos": ("construction", {"action": "safety_compliance_audit", "photos": [pdf]}), "older pdf block": ("pdf", {"file_path": pdf}), "older bill block": ("boq_processor", {"file_path": xlsx}),
        "in a workflow's step": ("workflow", {"action": "run", "steps": [{"block": "primavera", "params": {"action": "read", "file_path": xer}}]}),
        "spaced": ("primavera", {"action": "read", " File_Path\u00a0": xer}),
    }


NAMES = list(_calls(Path()))


@pytest.mark.parametrize("name", NAMES)
@pytest.mark.parametrize("where", ["input", "params"])
def test_an_ordinary_key_names_no_file(ask, theirs, name, where):
    block, given = _calls(theirs)[name]
    body = {"block": block, "input": given} if where == "input" or not isinstance(given, dict) else {"block": block, "params": given}
    answer = ask(YARD, "/execute", body)
    assert answer.status_code == 403 and "the program's to say" in answer.text, answer.text[:400]
    assert (theirs / "theirs.xlsx").read_bytes() == b"theirs" and "A1000" not in answer.text


@pytest.mark.parametrize("path,body", [("/chain", lambda at: {"steps": [{"block": "pdf", "params": {"file_path": str(at / "theirs.pdf")}}], "initial_input": "x"}),
                                       ("/workflow/run", lambda at: {"steps": [{"id": "a", "block": "pdf", "params": {"file_path": str(at / "theirs.pdf")}}]})])
def test_nor_in_a_step(ask, theirs, path, body):
    sent = body(theirs)
    answers = [ask(YARD, prefix + path, sent) for prefix in ("", "/v1")]
    assert 403 in {a.status_code for a in answers} and not {a.status_code for a in answers} - {403, 404}, [a.text[:200] for a in answers]


@pytest.mark.parametrize("block,given,held", [("primavera", {"action": "read"}, "A1000"), ("primavera_parser", {}, "A1000")])
def test_the_content_itself_can_be_sent(ask, block, given, held):
    answer = ask(YARD, "/execute", {"block": block, "input": {**given, "content": yard_xer()}})
    assert answer.status_code == 200 and held in answer.text, answer.text[:300]


def test_a_key_names_the_file_it_has_uploaded_and_no_other_key_does(ask, tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "Steel shall not be Grade 40.")
    sent = ask(YARD, "/upload", files={"file": ("spec.pdf", doc.tobytes(), "application/pdf")})
    path = sent.json()["file_path"]
    for block, given in (("drawing_qto", {"file_path": path, "action": "read"}), ("spec_analyzer", {"file_path": path}), ("pdf", {"file_path": path})):
        mine = ask(YARD, "/execute", {"block": block, "input": given})
        assert mine.status_code == 200 and "Steel shall not be Grade 40." in mine.text, mine.text[:400]
        assert ask(ROAD, "/execute", {"block": block, "input": given}).status_code == 403


@pytest.mark.parametrize("block,given", [("google_drive", {"operation": "list"}), ("onedrive", {"operation": "download", "file_id": "01A"}), ("notification", {"action": "send", "channel": "email", "to": "a@b.test"}),
                                         ("notification", {"action": "outbox"}), ("medical_ehr_connector", {"action": "fetch", "resource": "Patient"}), ("sap_odata_connector", {"action": "status"}),
                                         ("procore_cde_client", {"action": "list_documents", "project_id": "1"}), ("whatsapp_webhook", {"action": "status"})])
def test_the_operators_sign_in_is_not_for_an_ordinary_key(ask, monkeypatch, block, given):
    monkeypatch.setenv("GOOGLE_ACCESS_TOKEN", "the-operators")
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "the-operators")
    for body in ({"block": block, "input": given}, {"block": block, "params": given}):
        assert ask(YARD, "/execute", body).status_code == 403
    step = ask(YARD, "/execute", {"block": "workflow", "input": {"action": "run", "steps": [{"block": block, "params": given}]}})
    # a block of the operator's alone is stopped where the workflow asks for it; one whose card waits for its signature is not there
    assert step.status_code == 403 or "restricted to unlimited-tier" in step.text or "not found" in step.text, step.text[:300]


@pytest.mark.parametrize("block", ["google_drive", "onedrive"])
def test_a_key_that_brings_its_own_token_is_let_in(ask, block):
    for token, said in (("", "sign in first"), ("two words", "sign in first")):  # refused by the block itself, before anything is asked
        answer = ask(YARD, "/execute", {"block": block, "input": {"operation": "list", "access_token": token}})
        assert answer.status_code == 200 and said in answer.text


# ── the folders themselves ───────────────────────────────────────────────────
def _folder(name):
    spec = importlib.util.spec_from_file_location(f"places_{name}", ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _said(block, **call):
    try:
        return json.dumps(_folder(block).run(**call), default=str)
    except RuntimeError as exc:  # some folders raise a refusal
        return str(exc)


@pytest.mark.parametrize("name", [n for n in NAMES if n.split()[0] not in ("container", "older", "in")])
def test_a_products_request_names_no_file_and_the_product_does(theirs, name):
    block, given = _calls(theirs)[name]
    said = _said(block, input=given)
    assert "the program's to say" in said
    assert (theirs / "theirs.xlsx").read_bytes() == b"theirs"
    if isinstance(given, dict):
        assert "the program's to say" not in _said(block, **{k.strip().lower(): v for k, v in given.items()})


@pytest.mark.parametrize("block,given,field", [("primavera", {"action": "write_excel", "activities": WORK}, "output_path"), ("cpm_engine", {"action": "write_excel", "activities": WORK}, "path"),
                                               ("vdc_bcf_export", {"clashes": CLASH}, "output_path")])
def test_a_file_that_stands_there_stays_unless_the_program_says_otherwise(theirs, block, given, field):
    old, new = theirs / "theirs.xlsx", theirs / "new.xlsx"
    for more in ({}, {"overwrite": False}):
        assert "left as it is" in _said(block, input=given, **{field: str(old)}, **more).replace("was left as it is", "left as it is") and old.read_bytes() == b"theirs"
    assert "overwrite is the program's" in _said(block, input={**given, "overwrite": True}, **{field: str(old)}) and old.read_bytes() == b"theirs"
    _said(block, input=given, **{field: str(new)})
    _said(block, input=given, **{field: str(old)}, overwrite=True)
    assert new.stat().st_size > 100 and old.read_bytes() != b"theirs"


@pytest.mark.parametrize("block", ["audit", "audit_chain", "multi_tenant_rbac"])
def test_a_request_names_no_database(tmp_path, block):
    action = {"audit": "log", "audit_chain": "verify_chain", "multi_tenant_rbac": "list_tenants"}[block]
    out = _said(block, input={"action": action, "database_url": f"sqlite:///{(tmp_path / 'x.db').as_posix()}", **({} if block == "multi_tenant_rbac" else {"tenant_id": "yard"})})
    assert "database_url" in out and "beside the input" in out and not (tmp_path / "x.db").exists()


def test_a_path_is_no_requests_and_content_is():
    places = {"file_path": "; send content", "overwrite": ""}
    for inside in ({"file_path": "a"}, {"FILE_PATH ": "a"}, {"overwrite": True}, {"file_path": ["a"]}, {"file_path": {"file_path": "a"}}):
        for takes in (None, ("file_path", "overwrite")):
            with pytest.raises(NotOneCall, match="the program's to say"):
                one_call(inside, {}, takes, places=places)
    assert one_call({"file_path": Path("a")}, {"overwrite": True}, places=places) == {"file_path": "a", "overwrite": True}
    assert one_call({"file_path": b"bytes"}, None, places=places) == {"file_path": b"bytes"} and one_call(None, {"file_path": "a"}, places=places) == {"file_path": "a"}
