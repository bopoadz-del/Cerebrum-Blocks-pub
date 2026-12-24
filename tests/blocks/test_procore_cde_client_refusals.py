"""procore_cde_client: input that is no record and an empty id are refused in plain words, before any request.

The account is stood in for by ``http_get``; nothing here calls Procore.
"""

from __future__ import annotations

import asyncio
import io
import json
import os
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlsplit

import pytest

from app.blocks.procore_cde_client import ProcoreCdeClientBlock
from block_registry.procore_cde_client.kprocore import client as procore

ROOT = Path(__file__).resolve().parents[2]
BASE = "https://api.example.test"


@pytest.fixture(autouse=True)
def no_account(monkeypatch):
    for name in ("PROCORE_BASE_URL", "PROCORE_TOKEN"):
        monkeypatch.delenv(name, raising=False)


def _client(answers, size=100):
    """Each address with its answer; a list is given ``size`` rows to a page."""
    calls = []

    def http_get(url, _token):
        calls.append(url)
        path, _, query = url.removeprefix(BASE).partition("?")
        status, body = answers.get(path, (404, {}))
        rows = body.get("data") if isinstance(body, dict) and "data" in body else body
        if query and isinstance(rows, list):
            page = int(parse_qs(query)["page"][0])
            rows = rows[(page - 1) * size:page * size]
            body = {"data": rows} if isinstance(body, dict) else rows
        return status, body

    return ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "tok", "http_get": http_get}), calls


def _ask(block, given, params=None):
    return asyncio.run(block.process(given, params))


@pytest.mark.parametrize("given", [5, 12.5, True, "   ", "44", ["44"], [], b"x"])
def test_input_that_is_no_record_is_refused(given):
    block, calls = _client({})
    out = _ask(block, given, {"action": "list_documents"})
    assert out["status"] == "error" and "input must be an object" in out["error"] and calls == []


@pytest.mark.parametrize("given", [None, {}, {"action": ""}, {"action": "drop"}, {"action": ["list_documents"]}, {"text": "  "}])
def test_an_action_it_does_not_have_is_refused_and_the_real_ones_named(given):
    block, calls = _client({})
    out = _ask(block, given)
    assert out["status"] == "error" and "list_documents" in out["error"] and calls == []


@pytest.mark.parametrize("action", ["list_documents", "get_document", "list_mail", "download_document", "post_mail"])
@pytest.mark.parametrize("project", [None, "", "   ", "../7", "7/users", "7?x=1", True, 4.5, ["7"]])
def test_a_missing_or_wrong_project_id_is_refused_before_any_request(action, project):
    block, calls = _client({})
    out = _ask(block, {"action": action, "project_id": project, "document_id": "9"})
    assert out["status"] == "error" and out["error"].startswith("project_id") and calls == []


@pytest.mark.parametrize("action", ["get_document", "download_document"])
@pytest.mark.parametrize("document", [None, "", " ", "9/../8"])
def test_a_missing_or_wrong_document_id_is_refused(action, document):
    block, calls = _client({})
    out = _ask(block, {"action": action, "project_id": "44", "document_id": document})
    assert out["status"] == "error" and out["error"].startswith("document_id") and calls == []


@pytest.mark.parametrize("project", ["", None, "a b"])
def test_the_methods_refuse_an_empty_id_too(project):
    block, calls = _client({})
    for out in (block.list_documents(project), block.list_mail(project), block.get_document(project, "9"), block.download_document(project, "9")):
        assert out["status"] == "error" and out["error"].startswith("project_id")
    assert calls == []


@pytest.mark.parametrize("project,rows", [("44", [{"id": 9, "name": "plan.pdf", "revision": "A"}]), (7, [{"id": 1, "title": "Letter"}, {"id": 2}])])
def test_the_documents_of_a_project_are_read(project, rows):
    block, calls = _client({f"/rest/v1.0/projects/{project}/documents": (200, rows)})
    out = _ask(block, {"action": "list_documents", "project_id": project})
    assert out["status"] == "ok" and [d["id"] for d in out["documents"]] == [str(r["id"]) for r in rows]
    assert out["documents"][0]["title"] == (rows[0].get("name") or rows[0]["title"]) and out["total"] == len(rows)
    assert [parse_qs(urlsplit(c).query)["page"] for c in calls] == [["1"], ["2"]]


def test_one_document_and_the_questions_of_a_project_are_read():
    block, _calls = _client({"/rest/v1.0/projects/44/documents/9": (200, {"id": 9, "name": "plan.pdf"}),
                             "/rest/v1.0/projects/44/rfis": (200, {"data": [{"id": 3, "subject": "Beam B2", "status": "open"}]})})
    assert _ask(block, {"action": "get_document", "project_id": "44", "document_id": 9})["document"]["filename"] == "plan.pdf"
    (mail,) = _ask(block, {"action": "list_mail", "project_id": "44"})["mail"]
    assert mail == {"id": "3", "subject": "Beam B2", "mail_type": "RFI", "status": "open"}


@pytest.mark.parametrize("body", [[1, 2], {"data": ["x"]}, {"error": "no"}, "text"])
def test_an_answer_that_is_no_list_of_records_is_an_error(body):
    block, _calls = _client({"/rest/v1.0/projects/44/documents": (200, body)})
    assert _ask(block, {"action": "list_documents", "project_id": "44"})["status"] == "error"


@pytest.mark.parametrize("code", [401, 403])
def test_the_status_procore_refuses_with_is_told(monkeypatch, code):
    def refuse(request, timeout):
        raise HTTPError(request.full_url, code, "refused", {}, io.BytesIO(b""))

    monkeypatch.setattr(procore, "urlopen", refuse)
    out = ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "tok"}).list_documents("44")
    assert out["status"] == "error" and out["http_status"] == code


def test_without_an_account_it_says_so():
    out = _ask(ProcoreCdeClientBlock(), {"action": "list_documents", "project_id": "44"})
    assert (out["status"], out["error"], out["error_kind"]) == ("error", "procore not configured", "unavailable")


def test_revision_0_is_a_revision_and_a_row_without_an_id_is_no_document():
    """The first issue of a drawing, revision 0, was answered as a drawing without a revision."""
    path = "/rest/v1.0/projects/7/documents"
    block, _calls = _client({path: (200, [{"id": 1, "name": "A", "revision": 0}, {"id": 2, "name": "B", "revision": "C"}, {"id": 3, "name": "D"}])})
    out = _ask(block, {"action": "list_documents", "project_id": 7})
    assert [d["revision"] for d in out["documents"]] == ["0", "C", ""]
    nameless, _calls = _client({path: (200, [{"name": "A"}])})
    assert _ask(nameless, {"action": "list_documents", "project_id": 7})["status"] == "error"


def test_an_id_below_zero_is_no_id():
    block, calls = _client({})
    assert _ask(block, {"action": "list_documents", "project_id": -1})["status"] == "error" and calls == []


@pytest.mark.parametrize("count,size", [(250, 100), (100, 100), (7, 3), (0, 100)])
@pytest.mark.parametrize("action,tail,name", [("list_documents", "documents", "documents"), ("list_mail", "rfis", "mail")])
def test_every_page_is_read_however_many_rows_the_service_gives(count, size, action, tail, name):
    """One page was read, and nothing said that there may be more."""
    block, _calls = _client({f"/rest/v1.0/projects/7/{tail}": (200, [{"id": n} for n in range(1, count + 1)])}, size)
    out = _ask(block, {"action": action, "project_id": 7})
    assert out["status"] == "ok" and out["total"] == count and [r["id"] for r in out[name]] == [str(n) for n in range(1, count + 1)]


def test_a_service_that_knows_no_pages_ends_the_list():
    block = ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "t", "http_get": lambda _url, _token: (200, [{"id": 1}, {"id": 2}])})
    assert block.list_documents("7")["total"] == 2


def test_a_list_that_breaks_half_way_is_not_given_as_a_whole_one():
    def http_get(url, _token):
        return (200, [{"id": 1}]) if "page=1&" in url else (500, {})

    out = ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "t", "http_get": http_get}).list_documents("7")
    assert out["status"] == "error" and "page 2" in out["error"] and "documents" not in out and out["error_kind"] == "unavailable"


@pytest.mark.parametrize("body", [{"id": None, "name": "a"}, {"name": "a"}, {"id": " "}])
def test_a_document_without_an_id_is_no_document(body):
    """It came back with the id "None", an id that does not exist."""
    block, _calls = _client({"/rest/v1.0/projects/7/documents/9": (200, body), "/rest/v1.0/projects/7/documents": (200, [{"id": 4}, body])})
    one, many = _ask(block, {"action": "get_document", "project_id": 7, "document_id": 9}), _ask(block, {"action": "list_documents", "project_id": 7})
    assert one["status"] == "error" and "no id" in one["error"]
    assert [d["id"] for d in many["documents"]] == ["4"] and "1 row(s) without an id" in many["problems"][0]


@pytest.mark.parametrize("address", ["http://api.example.test", "api.example.test", "ftp://x", "https://", "https://user:pw@x.test", "https://x.test?a=1", "https://[x"])
def test_the_token_goes_over_https_only(monkeypatch, address):
    """It was sent over plain http, and an address without https:// crashed."""
    monkeypatch.setattr(procore, "urlopen", lambda *_a, **_k: pytest.fail("a request was made"))
    out = ProcoreCdeClientBlock(None, {"base_url": address, "token": "sk-secret"}).list_documents("44")
    assert out["status"] == "error" and "https://" in out["error"] and "sk-secret" not in json.dumps(out)


def test_a_token_that_ends_in_a_new_line_works_and_a_broken_one_is_never_shown():
    seen = []
    ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "tok\n", "http_get": lambda _u, t: (seen.append(t), (200, []))[1]}).list_documents("1")
    broken = ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "sk-a\nb"}).list_documents("1")
    assert seen[0] == "tok" and broken["status"] == "error" and "sk-a" not in json.dumps(broken)


def test_the_token_is_not_sent_on_to_another_address():
    """The library follows an answer that points elsewhere, and takes the token with it."""
    met = []

    class Server(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 - the library's name
            met.append(self.path)
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.end_headers()

        def log_message(self, *_args):
            return None

    server = HTTPServer(("127.0.0.1", 0), Server)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        with pytest.raises(HTTPError) as refused:
            procore.urlopen(procore.Request(f"http://127.0.0.1:{server.server_port}/a", headers={"Authorization": "Bearer t"}), timeout=5)
        assert refused.value.code == 302 and met == ["/a"]
    finally:
        server.shutdown()
        server.server_close()
    block = ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "t", "http_get": lambda _u, _t: (302, {})})
    assert "not sent on" in block.list_documents("1")["error"]


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    """Through its adapter the account could not be given at all; it is now read from the environment."""
    shutil.copytree(ROOT / "block_registry/procore_cde_client", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    code = ("import sys, os; sys.path.insert(0, 'part'); import block\n"
            "print(block.run(action='list_documents', project_id='1')['error'])\n"
            "os.environ.update(PROCORE_BASE_URL='https://x.test', PROCORE_TOKEN='t')\n"
            "import kprocore.client as c\n"
            "c.ProcoreReader._request = lambda self, path: (200, [{'id': 5}] if 'page=1&' in path else [])\n"
            "print(block.run(action='list_documents', project_id='1')['documents'][0]['id'], block.run(input={'action': 'list_mail', 'project_id': 2})['total'])\n"
            "print(block.run(input='x')['status'], block.run()['status'])")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PROCORE_")}
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True, env=env)
    assert done.stdout.splitlines() == ["procore not configured", "5 1", "error error"]


def _paged(pages):
    def http_get(url, _token):
        n = int(parse_qs(urlsplit(url).query)["page"][0])
        return 200, [{"id": i} for i in (pages[n - 1] if n <= len(pages) else [])]

    return ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "t", "http_get": http_get})


@pytest.mark.parametrize("pages,total,named", [
    ([range(100), range(100), range(100, 150)], 150, "page 2"), ([range(5), range(5), range(3), range(5, 9)], 9, "page 2, 3"), ([range(5), range(4, 9), range(9, 11)], 11, None),
    ([range(100), range(100, 200), range(100, 200)], 200, "page 3")])
def test_a_page_that_repeats_the_one_before_it_does_not_end_the_list(pages, total, named):
    """When page 2 only repeated page 1, the 50 documents of page 3 were lost and nothing said so."""
    out = _paged(pages).list_documents("7")
    assert out["status"] == "ok" and out["total"] == total
    assert (named in out["problems"][0] and "may" in out["problems"][0]) if named else out["problems"] == []


@pytest.mark.parametrize("rows,told", [(100, True), (99, False)])
def test_a_service_that_gives_one_page_for_ever_is_only_whole_when_the_page_is_not_full(rows, told):
    block = ProcoreCdeClientBlock(None, {"base_url": BASE, "token": "t", "http_get": lambda _u, _t: (200, [{"id": n} for n in range(rows)])})
    out = block.list_mail("7")
    assert out["total"] == rows and bool(out["problems"]) is told and (not told or "there may be more" in out["problems"][0])
