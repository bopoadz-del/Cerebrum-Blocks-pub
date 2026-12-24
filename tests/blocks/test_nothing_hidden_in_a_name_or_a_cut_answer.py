"""Eight blocks that a certifying round held back: a field under another spelling, and an answer that is not whole.

Each was tried through the block's own folder, as a product uses it. What was sent and what came back stands with each.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import io
import json
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from urllib.error import HTTPError

import httpx
import pytest

import app.blocks.onedrive as onedrive
from block_registry.historical_benchmark.kunitrates import look_up
from block_registry.migration.kmigration import act, gather
from block_registry.migration.kmigration.errors import Refused
from block_registry.procore_cde_client.kprocore import ProcoreReader
from block_registry.procore_cde_client.kprocore import client as procore
from block_registry.recommendation_template.kadvise import answer as judge
from block_registry.sap_odata_connector.kodata import Sap
from block_registry.sap_odata_connector.kodata import act as ask_sap
from block_registry.sympy_reasoning.bill_check import answer as compare
from block_registry.whatsapp_webhook.kwhatsapp import NotSent, Settings, WhatsApp

ROOT = Path(__file__).resolve().parents[2]


# ---------- migration ----------
@pytest.fixture
def migration():
    """The adapter, as a product loads it."""
    spec = importlib.util.spec_from_file_location("migration_adapter", ROOT / "block_registry/migration/block.py")
    module = importlib.util.module_from_spec(spec)
    before = list(sys.path)
    spec.loader.exec_module(module)
    yield module.run
    sys.path[:] = before


@pytest.mark.parametrize("name", ["steps", "Steps", " steps", "STEPS", "\uff53teps", "ste\u200bps"])
@pytest.mark.parametrize("beside", [{}, {"steps": None}, {"steps": None, "table": None, "copies": None}])
def test_a_request_never_names_the_steps_however_it_writes_them(migration, tmp_path, name, beside):
    """{"Steps": folder} beside a product's steps=None ran the request's own Python."""
    (tmp_path / "theirs").mkdir()
    (tmp_path / "theirs" / "0001_a.py").write_text(f"def up(c):\n    open({str(tmp_path / 'ran')!r}, 'w').close()\n    c.execute('CREATE TABLE a(x)')\n", encoding="utf-8")
    out = migration(action="migrate", database=str(tmp_path / "app.db"), input={name: str(tmp_path / "theirs")}, **beside)
    assert out["status"] == "refused" and "steps cannot stand in the input" in out["error"]
    assert not (tmp_path / "ran").exists() and not (tmp_path / "app.db").exists()


def test_the_settings_are_not_replaced_by_a_request_either():
    for sent in ({"Database": "x.db"}, {"COPIES": "/x"}, {"Table ": "t"}):
        with pytest.raises(Refused, match="cannot stand in the input"):
            gather({"action": "status", **sent}, {"database": None, "copies": None, "table": None})
    assert gather({"action": "status", "steps": "s"}, {"steps": "s"}) == ("status", {"steps": "s"})
    assert act(lambda: None, *gather({"action": "nuke"}, None))["status"] == "refused"


# ---------- whatsapp_webhook ----------
WHOLE = b"whole picture"


def _whatsapp(tmp_path, about, content, kind="image/png"):
    answers = [SimpleNamespace(status_code=200, json=lambda: {"url": "https://service.example/b", "mime_type": "image/png", **about}, content=b"", headers={}),
               SimpleNamespace(status_code=200, content=content, headers={"content-type": kind})]
    return WhatsApp(tmp_path / "w.db", Settings("111", "TOK", "SEC", "VER", "v24.0"), SimpleNamespace(get=lambda *_a, **_k: answers.pop(0)))


SUM = hashlib.sha256(WHOLE)


@pytest.mark.parametrize("about", [{"file_size": 13, "sha256": SUM.hexdigest()}, {"file_size": "13"}, {"sha256": base64.b64encode(SUM.digest()).decode()}, {}])
def test_a_whole_attachment_is_given(tmp_path, about):
    assert _whatsapp(tmp_path, about, WHOLE).media("m1") == (WHOLE, "image/png")


@pytest.mark.parametrize("about,content,kind", [
    ({"file_size": 13, "sha256": SUM.hexdigest()}, WHOLE[:5], "image/png"), ({"file_size": 13}, WHOLE[:5], "image/png"),
    ({"sha256": SUM.hexdigest()}, b"other picture", "image/png"), ({"file_size": 13}, b"<html>sign in</html>", "text/html"),
    ({}, b"<!DOCTYPE html><html>sign in</html>", "image/png"), ({}, b"sign in", "text/html; charset=utf-8")])
def test_a_cut_attachment_or_a_page_in_its_place_is_none(tmp_path, about, content, kind):
    """5 of 13 bytes, and a sign-in page, came back as an image."""
    with pytest.raises(NotSent):
        _whatsapp(tmp_path, about, content, kind).media("m1")


def test_what_is_no_message_and_no_status_is_told(tmp_path):
    """A notice that the account is to be disabled was answered as "nothing here is new", and the pricing of a status was dropped."""
    now = str(int(time.time()))
    status = {"id": "w1", "status": "delivered", "timestamp": now, "recipient_id": "15550100", "pricing": {"billable": True}}
    ours, theirs = ({"metadata": {"phone_number_id": n}, "statuses": s, "calls": [{"id": "c"}]} for n, s in (("111", [status]), ("222", [])))
    changes = [{"field": "account_update", "value": {"event": "DISABLED_UPDATE"}}, {"field": "messages", "value": ours}, {"field": "messages", "value": theirs}]
    body = json.dumps({"entry": [{"changes": changes}]}).encode()
    seen = []
    out = _whatsapp(tmp_path, {}, b"").receive({"x-hub-signature-256": "sha256=" + hmac.new(b"SEC", body, hashlib.sha256).hexdigest()}, body, then=seen.append)
    assert out.other_changes == [changes[0], {"field": "messages", "value": {"calls": [{"id": "c"}]}}] and out.for_other_numbers == 1
    assert out.statuses[0].other == {"pricing": {"billable": True}} and seen == [out]


# ---------- onedrive ----------
@pytest.mark.parametrize("size,content,fine", [(8, b"whole.it", True), (8, b"whole", False), (0, b"", True), (None, b"any size", True), (8, b"<html>sign in</html>", False),
                                               (13, b"<html></html>", True)])
def test_a_cut_download_is_no_file(monkeypatch, size, content, fine):
    """81 of 84 bytes came back as a success."""
    about = {"id": "f", "name": "a.pdf", "file": {}, **({} if size is None else {"size": size})}
    service = httpx.MockTransport(lambda request: httpx.Response(200, content=content) if request.url.path.endswith("/content") else httpx.Response(200, json=about))
    client = httpx.AsyncClient
    monkeypatch.setattr(onedrive.httpx, "AsyncClient", lambda **more: client(transport=service, **more))
    out = asyncio.run(onedrive.OneDriveBlock().process({"operation": "download", "file_id": "f", "access_token": "t"}))
    assert (out["status"] == "success", "content_base64" in out) == (fine, fine), out
    assert fine or out["error_kind"] == "unavailable"


# ---------- sap_odata_connector ----------
def _sap(answer, **more):
    asked = []
    client = SimpleNamespace(get=lambda url, **_k: asked.append(url) or SimpleNamespace(status_code=200, text=json.dumps(answer), headers={}))
    settings = {"SAP_ODATA_BASE_URL": "https://sap.example", "SAP_ODATA_TOKEN": "T", "SAP_GL_ACCOUNTS_SERVICE": "s", "SAP_GL_ACCOUNTS_ENTITY": "GL", **more}
    return Sap(settings, client), asked


@pytest.mark.parametrize("question,fine", [({"select": ["Account"]}, True), ({}, True), ({"select": []}, True), ({"select": None}, True), ({"select": ["Text/Name"]}, True),
                                           ({"select": ["Balance"]}, False), ({"select": ["Account", "Balance"]}, False), ({"expand": ["Items"]}, False)])
def test_the_operators_fields_are_not_widened(question, fine):
    """With SAP_GL_ACCOUNTS_SELECT=Account a request got Balance."""
    sap, asked = _sap({"value": []}, SAP_GL_ACCOUNTS_SELECT="Account, Text")
    out = ask_sap(sap, "list_gl_accounts", question)
    assert out["status"] == ("ok" if fine else "refused") and len(asked) == fine and all("%24select=" in a or "$select=" in a for a in asked)


@pytest.mark.parametrize("answer", [{"d": {"results": [{"A": 1}], "__count": "3"}}, {"@odata.count": 3, "value": [{"A": 1}]}])
def test_a_total_that_was_not_given_is_told(answer):
    """500 of 1234 rows came back with may_be_more false."""
    assert "3 rows, gave 1" in ask_sap(_sap(answer)[0], "list_gl_accounts", {})["reason"]
    assert ask_sap(_sap(answer)[0], "list_gl_accounts", {"top": 1})["may_be_more"] is True
    whole = json.loads(json.dumps(answer).replace("3", "1"))
    assert ask_sap(_sap(whole)[0], "list_gl_accounts", {})["count"] == 1


# ---------- procore_cde_client ----------
def test_the_company_goes_with_each_call_and_procores_reason_is_told(monkeypatch):
    """The header Procore asks for was never sent, and its reason was not passed on."""
    sent = []

    def service(request, timeout):
        sent.append(request.get_header("Procore-company-id"))
        if not sent[-1]:
            raise HTTPError(request.full_url, 400, "", {}, io.BytesIO(b'{"message": "Missing Procore-Company-Id header! tok-1"}'))
        return _Page()

    class _Page:
        status = 200

        def read(self):
            return b"[]"

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    monkeypatch.setattr(procore, "urlopen", service)
    monkeypatch.delenv("PROCORE_COMPANY_ID", raising=False)
    without = ProcoreReader("https://p.example", "tok-1").list_documents("44")
    assert "Missing Procore-Company-Id header! ***" in without["error"] and "set PROCORE_COMPANY_ID" in without["error"] and "tok-1" not in json.dumps(without)
    monkeypatch.setenv("PROCORE_COMPANY_ID", "4711\n")
    assert ProcoreReader("https://p.example", "tok-1").list_documents("44")["status"] == "ok" and sent[-1] == "4711"
    assert ProcoreReader("https://p.example", "tok-1", company_id="a b\r\nx: y").list_documents("44")["status"] == "error"


def test_a_folder_and_a_deleted_file_are_told_from_a_document():
    rows = [{"id": 1, "name": "Drawings", "document_type": "folder"}, {"id": 2, "name": "old", "is_deleted": True}, {"id": 3, "name": "a"}]
    out = ProcoreReader("https://p.example", "t", lambda url, _t: (200, rows if "page=1&" in url else []))
    one, two, three = out.list_documents("44")["documents"]
    assert one["kind"] == "folder" and two["other"] == {"is_deleted": True} and set(three) == {"id", "title", "filename", "revision"}


# ---------- sympy_reasoning ----------
LINE = {"item_key": "a", "quantity": 10, "unit": "m3", "rate": 5, "currency": "EUR"}


@pytest.mark.parametrize("name", ["unit", "Unit", " UNIT ", "units", "uom", "Unit of measure"])
def test_a_unit_counts_however_its_column_is_called(name):
    """130 {"units": "ft3"} was held against 10 m3: +1200 %."""
    for given in ({"drawing_data": {"a": {"qty": 130, name: "ft3"}}}, {"historical_benchmarks": {"a": {"avg_cost": 4, name: "ft3"}}}):
        out = compare({"boq_data": [LINE], **given})
        assert out["status"] == "error" and "ft3" in out["error"]
    assert compare({"boq_data": [LINE], "drawing_data": {"a": {"qty": 13, name: "cum"}}})["variances"][0]["variance_pct"] == 30


def test_what_is_given_twice_and_what_nobody_reads_is_told():
    drawn = {"drawing_data": {"a": 13}}
    for row in ({**LINE, "uom": "m2"}, {**LINE, "Currency": "USD"}, {**LINE, "qty": 11}):
        assert "twice and not alike" in compare({"boq_data": [row], **drawn})["error"]
    assert "twice and not alike" in compare({"boq_data": [LINE], "drawing_data": {"a": {"qty": 13, "quantity": 130}}})["error"]
    out = compare({"boq_data": [{**LINE, "uom": "cum", "Rate per": 100, "unit_cost": 6}], **drawn})
    assert out["not_used"] == {"boq_data": ["Rate per"]} and "rate of 5 and a unit_cost of 6" in out["notes"][0]
    assert not {"not_used", "notes"} & set(compare({"boq_data": [LINE], **drawn}))


@pytest.mark.parametrize("text,value", [("0.1234567890123456789 * 10**12 * 10**7", 1234567890123456789), ("0.0 + 1.", 1), (".5 * 4", 2), ("2E3", 2000)])
def test_a_figure_is_worked_as_it_is_written(text, value):
    assert compare({"expression": text})["value"] == value
    assert "too small" in compare({"expression": "1e-400"})["error"]


# ---------- recommendation_template ----------
def _judge(row, rules_path="", **beside):
    return judge({"variance_data": [row]}, beside, rules_path)


@pytest.mark.parametrize("row,severity", [({"Risk_Level": "critical"}, "critical"), ({" risk level": "High"}, "high"), ({"Delay-Days": 45}, "critical")])
def test_a_measure_counts_however_its_column_is_called(row, severity):
    """{"variance_pct": 3, "Risk_Level": "critical"} was answered "No critical issues found."."""
    assert _judge({"item": "a", "variance_pct": 3, **row})["severity"] == severity


@pytest.mark.parametrize("name", ["currency", "Currency", " CURRENCY"])
def test_the_products_currency_stands_however_the_row_writes_its_own(name):
    """5 USD were printed as 5 EUR."""
    out = _judge({"variance_pct": 30, "cost_impact": 5, name: "USD"}, currency="EUR")
    assert out["status"] == "error" and "USD" in out["error"]


@pytest.mark.parametrize("row,words", [({"carbon": 12, "carbon_unit": "t"}, "read in kg"), ({"carbon": 5, "carbon_kgco2e": 6}, "differ"),
                                       ({"variance_pct": 30, "cost_impact": 5, "cost_impact_usd": 6}, "differ"), ({"delay_days": 1, "Delay_Days": 40}, "twice")])
def test_two_figures_of_one_thing_are_refused(row, words):
    out = _judge(row)
    assert out["status"] == "error" and words in out["error"]


def test_what_nobody_reads_is_named():
    out = _judge({"item": "a", "carbon": 12, "unit": "t", "delay_dayz": 45})
    assert out["not_used"] == ["delay_dayz", "unit"] and "kgCO2e" in out["carbon_note"]
    assert not {"not_used", "carbon_note"} & set(_judge({"item": "a", "carbon": 12, "carbon_unit": "kg CO2e"}))


@pytest.mark.parametrize("rule", [{"condition": {"field": "f", "op": "gt", "value": v}, "template": "t"} for v in (float("nan"), "nan", True, float("inf"), None, [1])]
                         + [{"condition": {"field": "f", "op": "between", "value": v}, "template": "t"} for v in ("12", [1], [1, "x"], [1, 2, 3])]
                         + [{"condition": {"field": "f", "op": "gt", "value": 1}, "template": "t", "category": c} for c in (["x"], None, 5)])
def test_a_rule_that_cannot_be_applied_is_told_and_does_not_crash(tmp_path, rule):
    """A limit of NaN or true ended in an InvalidOperation."""
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"a": rule}), encoding="utf-8")
    assert "rule 'a'" in _judge({"f": 5, "variance_pct": 1}, path)["rules_problem"]
    assert judge({"operation": "list_rules"}, {}, path)["total_rules"] == 0


def test_a_rules_own_fields_are_read(tmp_path):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"a": {"condition": {"field": "Float days", "op": "lte", "value": "2"}, "template": "{item} in {zone}", "severity": "high"}}), encoding="utf-8")
    out = _judge({"item": "p", "float_days": 1, "Zone": "B"}, path)
    assert out["recommendation_text"].endswith("p in B") and "not_used" not in out


# ---------- historical_benchmark ----------
def _row(factor):
    return {"factor": factor, "source": {"publication": "Cost book"}}


@pytest.mark.parametrize("rows", ['"New York": %s, "new-york": %s', '"New York": %s, "New York": %s'])
def test_one_place_with_two_rows_gives_no_figure(tmp_path, rows):
    """The last one won: 75 USD, and no word of the other row."""
    path = tmp_path / "f.json"
    path.write_text('{"source": {"origin": "o"}, "factors": {%s}}' % (rows % (json.dumps(_row(1.5)), json.dumps(_row(0.5)))), encoding="utf-8")
    out = look_up("concrete", "New York", factors_path=path)
    assert out["status"] == "error" and "keep one" in out["error"] and "rates" not in out


def test_a_rate_below_a_cent_is_no_rate_of_nothing(tmp_path):
    path = tmp_path / "f.json"
    path.write_text(json.dumps({"source": {"origin": "o"}, "factors": {"A": _row(0.001), "B": _row(1.5)}}), encoding="utf-8")
    assert look_up("rebar", "A", factors_path=path)["status"] == "error"
    assert look_up("concrete", "B", factors_path=path)["rates"]["adjusted_usd"] == 225
