"""procore_cde_client: input that is no record and an empty id are refused in plain words, before any request.

The account is stood in for by ``http_get``; nothing here calls Procore.
"""

from __future__ import annotations

import asyncio
import io
from urllib.error import HTTPError

import pytest

from app.blocks import procore_cde_client as procore
from app.blocks.procore_cde_client import ProcoreCdeClientBlock

BASE = "https://api.example.test"


def _client(answers):
    calls = []

    def http_get(url, _token):
        calls.append(url)
        return answers.get(url.removeprefix(BASE), (404, {}))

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
    assert out["documents"][0]["title"] == (rows[0].get("name") or rows[0]["title"]) and len(calls) == 1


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
