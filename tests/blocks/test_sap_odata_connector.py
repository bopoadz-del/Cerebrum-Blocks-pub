"""The SAP OData block as a product uses it: a copy of its folder, read against a small server that stands inside this test.

The block was a stub, and its old tests held that: a configured call was refused too. Those are replaced. What they held
rightly is kept at the end: without settings it refuses and names them, and it says that it knows no other action.
"""

from __future__ import annotations

import asyncio
import base64
import importlib.util
import json
import shutil
import threading
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASIC = "Basic " + base64.b64encode(b"reader:pa:ss").decode()
#: name -> (OData version, rows on one page, rows as SAP writes them)
SETS = {
    "/sap/ledger/Accounts": ("2", 2, [
        {"__metadata": {"uri": "x"}, "Account": a, "Balance": b, "CreatedOn": "/Date(1706659200000)/", "Texts": {"__deferred": {"uri": "y"}}}
        for a, b in (("100000", "10.10"), ("113100", "20.20"), ("400000", "-5.05"), ("400001", "0.10"), ("O'Hara", "1.00"))]),
    "/sap/buying/Orders": ("4", 3, [{"@odata.etag": "e", "Order": f"45{n:03}", "Net": n} for n in range(1, 8)]),
    "/sap/empty/Nothing": ("4", 3, []),
}


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self):
        self.asked, self.first = [], []
        super().__init__(("127.0.0.1", 0), Asked)


class Asked(BaseHTTPRequestHandler):
    def log_message(self, *_):
        return None

    def _say(self, code, body, **headers):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        for name, value in {"content-length": len(data), **headers}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        url = urlsplit(self.path)
        query = {k: v[0] for k, v in parse_qs(url.query).items()}
        self.server.asked.append((url.path, query, dict(self.headers)))
        if self.server.first:
            return self._say(*self.server.first[0][:2], **(self.server.first.pop(0)[2:] or [{}])[0])
        if self.headers["Authorization"] not in (BASIC, "Bearer tok-9"):
            return self._say(401, {"error": {"code": "", "message": {"lang": "en", "value": "Logon failed"}}})
        if url.path not in SETS:
            return self._say(404, {"error": {"message": "Resource not found"}})
        version, size, rows = SETS[url.path]
        start, top = int(query.get("$skiptoken", 0)), int(query.get("$top", len(rows)))
        shown, name = rows[start:min(start + size, top)], url.path.rsplit("/", 1)[-1]
        more = min(start + size, len(rows), top)
        following = more < min(len(rows), top)
        keep = "".join(f"&{k}={v}" for k, v in query.items() if k == "$top")
        if version == "2":  # as SAP behind a gateway: the link names the inner host
            link = {"__next": f"https://inner.invalid:44300{url.path}?$skiptoken={more}{keep}"} if following else {}
            return self._say(200, {"d": {"results": shown, **link}})
        link = {"@odata.nextLink": f"{name}?$skiptoken={more}{keep}"} if following else {}
        text = json.dumps({"@odata.context": "$metadata", "value": shown, **link})
        for n in range(1, 8):  # amounts as bare numbers, with a cent that a float would not keep
            text = text.replace(f'"Net": {n}}}', f'"Net": {n}00000000000000.10}}')
        return self._say(200, text.encode())


@pytest.fixture
def server():
    made = Server()
    thread = threading.Thread(target=made.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True)
    thread.start()
    yield made
    made.shutdown()
    made.server_close()
    thread.join(5)


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    here = tmp_path_factory.mktemp("product") / "vendor" / "blocks" / "sap_odata_connector"
    shutil.copytree(ROOT / "block_registry" / "sap_odata_connector", here, ignore=shutil.ignore_patterns("__pycache__"))
    spec = importlib.util.spec_from_file_location("sap_block", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import kodata

    assert Path(kodata.__file__).is_relative_to(here), "the code that runs is the block's own"
    return module


def _settings(server, **changed):
    return {"SAP_ODATA_BASE_URL": f"http://127.0.0.1:{server.server_port}", "SAP_ODATA_USERNAME": "reader", "SAP_ODATA_PASSWORD": "pa:ss",
            "SAP_GL_ACCOUNTS_SERVICE": "/sap/ledger/", "SAP_GL_ACCOUNTS_ENTITY": "Accounts", "SAP_GL_ACCOUNTS_VERSION": "2",
            "SAP_PO_HEADERS_SERVICE": "sap/buying", "SAP_PO_HEADERS_ENTITY": "Orders", "SAP_PO_HEADERS_VERSION": "4", **changed}


@pytest.fixture
def waited():
    return []


@pytest.fixture
def sap(block, server, waited):
    return block.Sap(_settings(server), sleep=waited.append)


# ---------- every page, both versions ----------
def test_accounts_are_read_to_the_last_page_in_version_2(sap, server):
    out = sap.gl_accounts()
    assert [r["Account"] for r in out.rows] == ["100000", "113100", "400000", "400001", "O'Hara"]
    assert (out.pages, out.may_be_more) == (3, False) and sum(Decimal(r["Balance"]) for r in out.rows) == Decimal("26.35")
    assert out.rows[0] == {"Account": "100000", "Balance": "10.10", "CreatedOn": "2024-01-31T00:00:00"}
    assert len(server.asked) == 3, "the inner host in SAP's link was never asked"


def test_orders_are_read_to_the_last_page_in_version_4_and_amounts_stay_exact(sap):
    out = sap.purchase_orders()
    assert [r["Order"] for r in out.rows] == [f"45{n:03}" for n in range(1, 8)] and out.pages == 3
    assert sum(r["Net"] for r in out.rows) == Decimal("2800000000000000.70") and "@odata.etag" not in out.rows[0]


@pytest.mark.parametrize("top,pages", [(1, 1), (3, 1), (4, 2)])
def test_a_number_of_rows_is_kept_and_it_says_there_may_be_more(sap, server, top, pages):
    out = sap.purchase_orders(top=top)
    assert (len(out.rows), out.pages, out.may_be_more) == (top, pages, True) and server.asked[0][1]["$top"] == str(top)


def test_an_empty_set_has_no_rows(sap):
    assert sap.read("sap/empty", "Nothing").rows == []


def test_more_rows_than_allowed_are_refused_and_not_cut(block, sap):
    with pytest.raises(block.Refused, match="more than 4 rows"):
        sap.gl_accounts(max_rows=4)
    assert len(sap.gl_accounts(max_rows=5).rows) == 5


# ---------- the question ----------
@pytest.mark.parametrize("version,where,asked", [
    ("2", {"Name": "O'Hara' or 1 eq 1"}, "Name eq 'O''Hara'' or 1 eq 1'"),
    ("4", {"Name": "a&$top=1#x y+z"}, "Name eq 'a&$top=1#x y+z'"),
    ("2", {"Net": {"ge": Decimal("12.50"), "lt": 100}}, "Net ge 12.50M and Net lt 100"),
    ("4", {"Net": {"ge": Decimal("12.50")}}, "Net ge 12.50"),
    ("2", {"On": {"ge": date(2026, 1, 31)}}, "On ge datetime'2026-01-31T00:00:00'"),
    ("4", {"On": {"ge": date(2026, 1, 31)}}, "On ge 2026-01-31"),
    ("2", {"At": datetime(2026, 1, 31, 9, tzinfo=UTC)}, "At eq datetimeoffset'2026-01-31T09:00:00Z'"),
    ("4", {"At": datetime(2026, 1, 31, 9, tzinfo=UTC)}, "At eq 2026-01-31T09:00:00Z"),
    ("2", {"Id": UUID(int=7), "Open": True}, "Id eq guid'00000000-0000-0000-0000-000000000007' and Open eq true"),
    ("4", {"Id": {"guid": "00000000-0000-0000-0000-000000000007"}, "Net": {"le": {"decimal": "5.00"}}}, "Id eq 00000000-0000-0000-0000-000000000007 and Net le 5.00"),
    ("2", {"Code": {"in": ["1000", "2000"]}, "Name": {"contains": "x"}}, "(Code eq '1000' or Code eq '2000') and substringof('x',Name)"),
    ("4", {"To/Name": {"startswith": "A"}, "Name": {"contains": "x"}, "End": None}, "startswith(To/Name,'A') and contains(Name,'x') and End eq null"),
])
def test_a_condition_is_written_as_the_version_wants_it_and_a_value_cannot_change_it(sap, server, version, where, asked):
    sap.read("sap/empty", "Nothing", where=where, version=version)
    assert server.asked[0][1] == {"$filter": asked}


def test_fields_order_and_linked_entities_are_asked_for(sap, server):
    sap.gl_accounts(select=["Account", "Balance"], order=["Account", "-Balance"], expand=["Texts"], top=2)
    assert server.asked[0][1] == {"$select": "Account,Balance", "$orderby": "Account asc,Balance desc", "$expand": "Texts", "$top": "2"}


def test_the_fields_of_a_ready_question_can_be_a_setting(block, server):
    block.Sap(_settings(server, SAP_GL_ACCOUNTS_SELECT="Account, Name")).gl_accounts(top=1)
    assert server.asked[0][1]["$select"] == "Account,Name"


@pytest.mark.parametrize("question", [
    {"where": {"Net": 12.5}}, {"where": {"Net": {"near": 5}}}, {"where": {"Net": {}}}, {"where": {"Net": {"in": []}}}, {"where": {"a b": 1}},
    {"where": {"": 1}}, {"where": "Net eq 1"}, {"where": []}, {"where": {"Net": {"decimal": "much"}}}, {"where": {"Net": {"decimal": "NaN"}}},
    {"where": {"On": {"date": "2026-02-30"}}}, {"where": {"Net": object()}}, {"where": {"At": datetime(2026, 1, 1)}, "version": "4"},
    {"select": "Account"}, {"select": ["Account,Balance"]}, {"select": [5]}, {"order": ["Account desc"]}, {"order": 5}, {"expand": ["a;b"]},
    {"top": 0}, {"top": -1}, {"top": "5"}, {"top": True}, {"top": 2.5}, {"max_rows": 0}, {"version": "3"},
])
def test_a_question_that_cannot_be_asked_is_refused_with_a_reason(block, sap, server, question):
    with pytest.raises(block.Refused) as why:
        sap.read("sap/ledger", "Accounts", **{"version": "2", **question})
    assert str(why.value) and server.asked == []


def test_a_date_without_a_version_is_refused_and_a_text_is_not(block, sap):
    with pytest.raises(block.Refused, match="which version"):
        sap.read("sap/empty", "Nothing", where={"On": date(2026, 1, 1)})
    assert sap.read("sap/empty", "Nothing", where={"Name": "x"}).rows == []


@pytest.mark.parametrize("service,entity", [("", "A"), ("   ", "A"), (None, "A"), (5, "A"), ("sap/../x", "A"), ("sap/x?y", "A"), ("https://x.invalid", "A"),
                                            ("sap/x", ""), ("sap/x", "A/B"), ("sap/x", "$batch"), ("sap/x", None), ("sap/x", "A('1')")])
def test_a_service_or_an_entity_that_is_none_is_refused(block, sap, server, service, entity):
    with pytest.raises(block.Refused):
        sap.read(service, entity)
    assert server.asked == []


# ---------- signing in, waiting, failing ----------
def test_both_ways_to_sign_in(block, server):
    block.Sap(_settings(server, SAP_ODATA_CLIENT="100")).gl_accounts(top=1)
    token = _settings(server, SAP_ODATA_USERNAME="", SAP_ODATA_PASSWORD="", SAP_ODATA_TOKEN="tok-9")
    block.Sap(token).gl_accounts(top=1)
    fresh = iter(["old", "tok-9"])
    odata = block.OData(token["SAP_ODATA_BASE_URL"], token=lambda: next(fresh))
    with pytest.raises(block.ServiceError):
        odata.read("sap/ledger", "Accounts")
    assert len(odata.read("sap/ledger", "Accounts", top=1).rows) == 1
    headers = [{k.lower(): v for k, v in h.items()} for _, _, h in server.asked]
    assert [h["authorization"] for h in headers] == [BASIC, "Bearer tok-9", "Bearer old", "Bearer tok-9"]
    assert headers[0]["sap-client"] == "100" and "sap-client" not in headers[1]


@pytest.mark.parametrize("busy,waits", [
    ([(429, b"", {"retry_after": 7}), (503, b"")], [7, 2]), ([(503, b""), (503, b""), (429, b"")], [1, 2, 4]),
])
def test_a_busy_service_is_asked_again(sap, server, waited, busy, waits):
    server.first = list(busy)
    assert len(sap.gl_accounts().rows) == 5 and waited == waits


def test_a_service_may_name_the_time_to_ask_again(sap, server, waited):
    server.first = [(503, b"", {"retry_after": (datetime.now(UTC) + timedelta(seconds=20)).strftime("%a, %d %b %Y %H:%M:%S GMT")})]
    assert sap.gl_accounts(top=1).rows and 17 < waited[0] <= 20


@pytest.mark.parametrize("answers,words,code,asked", [
    ([(503, b"")] * 9, "still busy", 503, 4), ([(429, b"", {"retry_after": 900})], "asks to wait 900 seconds", 429, 1),
    ([(401, {"error": {"message": {"value": "Wrong pa:ss"}}})], r"sign-in \(401\): Wrong \*\*\*", 401, 1),
    ([(403, b"no")], "may not read", 403, 1), ([(404, b"<html>")], "no such service", 404, 1), ([(500, b"")], "500", 500, 1),
    ([(302, b"", {"location": "https://login.invalid/"})], "elsewhere", 302, 1), ([(200, b"<html>Sign in</html>")], "no JSON", None, 1),
    ([(200, {"d": {"Account": "1"}})], "no list of rows", None, 1), ([(200, {"error": {"message": "odd"}})], "odd", None, 1),
    ([(200, {"value": [1]})], "no list of rows", None, 1), ([(200, b"")], "no JSON", None, 1),
    ([(200, {"value": [], "@odata.nextLink": "Accounts?a=1"}), (200, {"value": [], "@odata.nextLink": "Accounts?a=1"})], "circle", None, 2),
    ([(200, {"value": [], "@odata.nextLink": "Other?a=1"})], "something else", None, 1),
])
def test_what_the_service_does_not_give_is_said_and_never_guessed(block, sap, server, answers, words, code, asked):
    server.first = list(answers)
    with pytest.raises(block.ServiceError, match=words) as why:
        sap.gl_accounts()
    assert why.value.code == code and len(server.asked) == asked and "pa:ss" not in str(why.value)


def test_a_time_limit_and_a_host_that_is_not_there(block, server):
    slow = block.Sap(_settings(server), timeout_s=0.2)

    class Waits:
        def get(self, url, headers, timeout):
            import httpx

            raise httpx.ReadTimeout("slow")

    with pytest.raises(block.ServiceError, match=r"within 0\.2 seconds"):
        block.Sap(_settings(server), Waits(), timeout_s=0.2).gl_accounts()
    server.shutdown()
    server.server_close()
    with pytest.raises(block.ServiceError, match="could not be reached|within 0"):
        slow.gl_accounts()


@pytest.mark.parametrize("changed", [
    {"SAP_ODATA_BASE_URL": "http://sap.invalid"}, {"SAP_ODATA_BASE_URL": "sap.invalid"}, {"SAP_ODATA_BASE_URL": "https://u:p@sap.invalid"},
    {"SAP_ODATA_TOKEN": "tok-9"}, {"SAP_ODATA_VERSION": "V2"}, {"SAP_ODATA_CLIENT": "1"},
])
def test_a_setting_that_is_wrong_is_refused(block, server, changed):
    with pytest.raises(block.Refused):
        block.Sap(_settings(server, **changed)).gl_accounts()
    assert server.asked == []


@pytest.mark.parametrize("empty", ["SAP_ODATA_BASE_URL", "SAP_ODATA_USERNAME", "SAP_ODATA_PASSWORD", "SAP_PO_HEADERS_SERVICE", "SAP_PO_HEADERS_ENTITY"])
def test_a_setting_that_is_missing_is_named(block, server, empty):
    with pytest.raises(block.NotSetUp) as why:
        block.Sap(_settings(server, **{empty: "  "})).purchase_orders()
    assert why.value.missing == [empty] and server.asked == []


# ---------- by name: run() and the Store's class ----------
@pytest.fixture
def bare(monkeypatch):
    from block_registry.sap_odata_connector.kodata import SETTINGS

    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    return monkeypatch


def test_run_reads_what_the_environment_names(block, server, bare):
    assert block.run(action="list_gl_accounts")["status"] == "unavailable"
    for name, value in _settings(server).items():
        bare.setenv(name, value)
    out = block.run(input={"action": "list_po_headers", "where": {"Net": {"gt": {"decimal": "0"}}}})
    assert (out["status"], out["count"], out["pages"]) == ("ok", 7, 3) and out["rows"][0]["Net"] == "100000000000000.10"
    json.dumps(out)
    assert block.run(action="read", service="sap/ledger", entity="Accounts", top=1)["rows"][0]["Account"] == "100000"


@pytest.mark.parametrize("given", [{}, {"input": 5}, {"input": "  "}, {"input": []}, {"action": "create_po"}, {"action": "list_gl_accounts", "vendor": "x"}])
def test_a_call_with_nothing_or_something_else_is_refused(block, server, bare, given):
    out = block.run(**given)
    assert out["status"] in ("refused", "unavailable") and out["reason"]


def test_the_stores_class_runs_the_same_code_and_refuses_without_settings(server, bare):
    from app.blocks import get_block

    def ask(config, given):
        return asyncio.run(get_block("sap_odata_connector")(config=config).execute(given))

    for action in ("list_gl_accounts", "list_po_headers"):
        env = ask({}, {"action": action})
        assert env["status"] == "refused" and "not configured" in env["error"] and "sap_odata_base_url" in env["detail"]["missing"]
    assert set(ask({}, {"action": "status"})["result"]["missing"]) == {"sap_odata_base_url", "sap_odata_username", "sap_odata_password"}
    config = {k.lower(): v for k, v in _settings(server).items()}
    assert ask(config, {"action": "status"})["result"]["configured"] is True
    env = ask(config, {"action": "list_gl_accounts", "where": {"Account": "100000"}})
    assert (env["block_id"], env["status"], env["result"]["count"]) == ("sap_odata_connector", "ok", 5)
    for given in ({}, None, 12345, {"text": "  "}, {"action": "write_vendor"}):
        env = ask(config, given)
        assert env["status"] == "refused" and "action" in env["error"]


# ---------- what a second lane broke ----------
@pytest.mark.parametrize("answer", [
    {"d": {"results": [{"Order": "1", "Items": {"results": [{"Item": "10"}], "__next": "Orders('1')/Items?$skiptoken=1"}}]}},
    {"value": [{"Order": "1", "Items": [{"Item": "10"}], "Items@odata.nextLink": "Orders('1')/Items?$skiptoken=1"}]},
    {"value": [{"Order": "1", "Items": [{"Item": "10", "Lots": [], "Lots@odata.nextLink": "Items('10')/Lots?$skiptoken=1"}]}]},
])
def test_rows_inside_a_row_that_were_cut_off_are_not_left_out_in_silence(block, sap, server, answer):
    server.first = [(200, answer)]
    with pytest.raises(block.ServiceError, match="only a part of the rows that stand inside a row"):
        sap.read("sap/buying", "Orders", expand=["Items"])


def test_rows_inside_a_row_that_are_whole_are_read(sap, server):
    server.first = [(200, {"d": {"results": [{"Order": "1", "Items": {"results": [{"Item": "10"}, {"Item": "20"}], "__next": None}}]}})]
    assert sap.read("sap/buying", "Orders", expand=["Items"]).rows == [{"Order": "1", "Items": [{"Item": "10"}, {"Item": "20"}]}]


@pytest.mark.parametrize("where", [{"Name": "\ud83d"}, {"At": datetime(1, 1, 1, tzinfo=UTC).replace(tzinfo=timezone(timedelta(hours=3)))},
                                   {"At": {"ge": {"datetime": "9999-12-31T23:00:00-05:00"}}}])
def test_a_value_that_cannot_be_written_is_refused(block, sap, server, where):
    with pytest.raises(block.Refused):
        sap.read("sap/buying", "Orders", where=where, version="4")
    assert server.asked == []


@pytest.mark.parametrize("figure", ["NaN", "Infinity"])
def test_a_figure_that_is_none_is_no_answer(block, sap, server, figure):
    server.first = [(200, f'{{"value": [{{"Net": {figure}}}]}}'.encode())]
    with pytest.raises(block.ServiceError):
        sap.read("sap/buying", "Orders")


# ---------- configured, or not ----------
_GL = "SAP_GL_ACCOUNTS"


@pytest.mark.parametrize("changed,whole,accounts", [
    ({"SAP_ODATA_BASE_URL": "http://sap.invalid"}, False, False), ({"SAP_ODATA_VERSION": "3"}, False, False), ({"SAP_ODATA_TOKEN": "tok-9"}, False, False),
    ({"SAP_ODATA_CLIENT": "1"}, False, False), ({"SAP_ODATA_USERNAME": "", "SAP_ODATA_PASSWORD": "", "SAP_ODATA_TOKEN": "tok\n9"}, False, False),
    ({"SAP_ODATA_USERNAME": "a:b"}, False, False), ({f"{_GL}_VERSION": "3"}, True, False), ({f"{_GL}_SERVICE": "sap/../x"}, True, False),
    ({f"{_GL}_ENTITY": "Two Words"}, True, False), ({f"{_GL}_SELECT": "Account, No Field"}, True, False), ({f"{_GL}_ENTITY": ""}, True, False), ({}, True, True),
])
def test_status_is_configured_only_for_settings_that_are_then_taken(block, server, changed, whole, accounts):
    """It said configured for an address without https, for version 3 and for two sign-ins; every reading was then refused."""
    sap = block.Sap(_settings(server, **changed))
    told = block.act(sap, "status", {})
    assert (told["configured"], told["gl_accounts_configured"], told["po_headers_configured"]) == (whole, accounts, whole) and server.asked == []
    assert whole or told["wrong"]
    assert accounts or told["gl_accounts_wrong"] or told["gl_accounts_missing"]
    assert "tok-9" not in str(told) and "tok\\n9" not in str(told) and "SAP was not asked" in told["note"]
    for action, ready in (("list_gl_accounts", accounts), ("list_po_headers", whole)):
        assert (block.act(sap, action, {})["status"] == "ok") is ready


@pytest.mark.parametrize("version", [2, "2", " 2 "])
def test_the_version_may_be_a_number(block, sap, server, version):
    """It was refused with "version is 2 or 4, not 2"."""
    out = block.act(sap, "read", {"service": "sap/buying", "entity": "Orders", "where": {"Net": {"gt": {"decimal": "0"}}}, "version": version})
    assert out["status"] == "ok" and server.asked[0][1]["$filter"] == "Net gt 0M"


@pytest.mark.parametrize("version", [3, 0, True, 2.0, ["2"], "V2"])
def test_a_version_that_is_none_is_refused(block, sap, server, version):
    out = block.act(sap, "read", {"service": "sap/buying", "entity": "Orders", "version": version})
    assert out["status"] == "refused" and "2 or 4" in out["reason"] and server.asked == []


@pytest.mark.parametrize("before", [0, 275, 290])
@pytest.mark.parametrize("code", [200, 400])
@pytest.mark.parametrize("sign_in", [{"token": "tok-0123456789-abcdefghij"}, {"token": lambda: "tok-0123456789-abcdefghij"}, {"username": "u", "password": "tok-0123456789-abcdefghij"}])
def test_a_secret_at_the_cut_of_a_long_refusal_is_not_shown(before, code, sign_in):
    from block_registry.sap_odata_connector.kodata import OData, ServiceError

    class Client:
        def get(self, url, headers, timeout):
            sent = headers["Authorization"].partition(" ")[2]
            words = "x" * before + ("tok-0123456789-abcdefghij " if before % 2 else sent)
            return type("Answer", (), {"status_code": code, "headers": {}, "text": json.dumps({"error": {"message": {"value": words}}})})()

    service = OData("https://sap.test", client=Client(), version="4", **sign_in)
    with pytest.raises(ServiceError) as why:
        service.read("s", "E")
    sent = service._headers()["Authorization"].partition(" ")[2]
    assert "tok-" not in str(why.value) and sent[:6] not in str(why.value)
