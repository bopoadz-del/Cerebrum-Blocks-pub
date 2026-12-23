"""onedrive: no sign-in is an error, no token has a mock branch, and what cannot be a search or a file id is refused.

Before: without sign-in the block answered success with an empty list, and a token that began with "mock_" was answered
with an empty list too. The transport is faked; nothing here calls Microsoft.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest

from app.blocks.onedrive import OneDriveBlock

_VARS = ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN", "ACCESS_TOKEN", "TENANT_ID", "REDIRECT_URI")


@pytest.fixture(autouse=True)
def _no_sign_in(monkeypatch):
    for name in _VARS:
        monkeypatch.delenv(f"ONEDRIVE_{name}", raising=False)


@pytest.fixture
def graph(monkeypatch):
    """Answers each request with what the test puts in ``answer``; keeps the requests."""
    seen = {"requests": [], "answer": lambda _request: httpx.Response(200, json={"value": []})}

    def handle(request):
        seen["requests"].append(request)
        return seen["answer"](request)

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(**kw, transport=httpx.MockTransport(handle)))
    return seen


def _ask(given=None, **params):
    return asyncio.run(OneDriveBlock().process(given, params))


@pytest.mark.parametrize("given,params", [(None, {}), ("budget", {}), (None, {"operation": "list"}), ("01ABC", {"operation": "download"})])
def test_without_sign_in_the_answer_is_an_error(graph, given, params):
    out = _ask(given, **params)
    assert out["status"] == "error" and "No OneDrive credentials configured" in out["error"]
    assert out["error_kind"] == "unavailable" and graph["requests"] == []


@pytest.mark.parametrize("token", ["mock_token", "mock_x"])
def test_no_token_is_answered_without_asking_onedrive(monkeypatch, graph, token):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", token)
    graph["answer"] = lambda _request: httpx.Response(401, json={})
    out = _ask()
    assert out["status"] == "error" and "401" in out["error"] and "mode" not in out
    assert graph["requests"][0].headers["authorization"] == f"Bearer {token}"


@pytest.mark.parametrize("given", ["   ", {"query": " \n"}, 12345, True, ["a"], {"query": 5}])
def test_what_is_no_search_text_is_refused_before_any_request(monkeypatch, graph, given):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    out = _ask(given)
    assert out["status"] == "error" and out["error"] and graph["requests"] == []


@pytest.mark.parametrize("limit", [0, -5, 1001, "ten", True])
def test_a_wrong_limit_is_refused(monkeypatch, graph, limit):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    assert "limit" in _ask(limit=limit)["error"] and graph["requests"] == []


@pytest.mark.parametrize("file_id", ["../root", "a/b", "a?b=1", "..", " ", 7])
def test_a_wrong_file_id_is_refused(monkeypatch, graph, file_id):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    assert _ask(operation="download", file_id=file_id)["status"] == "error" and graph["requests"] == []


@pytest.mark.parametrize("more,said", [({"@odata.nextLink": "https://graph.microsoft.com/v1.0/next"}, True), ({}, False)])
def test_a_list_says_when_onedrive_has_more(monkeypatch, graph, more, said):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    graph["answer"] = lambda _request: httpx.Response(200, json={"value": [{"id": "1", "name": "a.pdf", "size": 9}], **more})
    out = _ask()
    assert (out["status"], out["total"], out["has_more"]) == ("success", 1, said)


@pytest.mark.parametrize("text", ["what? #1", "a/b & c"])
def test_a_search_text_stays_inside_its_place_in_the_address(monkeypatch, graph, text):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    assert _ask(text)["status"] == "success"
    url = graph["requests"][0].url
    assert url.path == f"/v1.0/me/drive/search(q='{text}')" and set(url.params) == {"$select", "$top"}


@pytest.mark.parametrize("given,params", [({"operation": "download", "file_id": "01A"}, {}), (None, {"operation": "download", "file_id": "01A"})])
def test_a_file_is_downloaded_by_its_id(monkeypatch, graph, given, params):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    graph["answer"] = lambda _request: httpx.Response(200, content=b"plan")
    out = _ask(given, **params)
    assert (out["status"], out["size_bytes"], out["content_base64"]) == ("success", 4, "cGxhbg==")


def test_a_network_that_is_down_is_an_error_and_not_a_crash(monkeypatch, graph):
    for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.setenv(f"ONEDRIVE_{name}", "x")

    def down(_request):
        raise httpx.ConnectError("no route")

    graph["answer"] = down
    assert _ask()["status"] == "error" and _ask("01A", operation="download")["status"] == "error"
