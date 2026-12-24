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
    graph["answer"] = lambda request: httpx.Response(200, content=b"plan") if request.url.path.endswith("/content") else httpx.Response(200, json={"id": "01A", "size": 4})
    out = _ask(given, **params)
    assert (out["status"], out["size_bytes"], out["content_base64"]) == ("success", 4, "cGxhbg==")


def test_a_network_that_is_down_is_an_error_and_not_a_crash(monkeypatch, graph):
    for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.setenv(f"ONEDRIVE_{name}", "x")

    def down(_request):
        raise httpx.ConnectError("no route")

    graph["answer"] = down
    assert _ask()["status"] == "error" and _ask("01A", operation="download")["status"] == "error"


def test_a_token_answer_without_a_token_is_an_error_and_no_crash(graph, monkeypatch):
    for name in ("CLIENT_ID", "CLIENT_SECRET", "REFRESH_TOKEN"):
        monkeypatch.setenv(f"ONEDRIVE_{name}", "x")
    for answer in (httpx.Response(200, content=b"<html>Sign in to the network</html>"), httpx.Response(200, json={}), httpx.Response(200, json=[])):
        graph["answer"] = lambda _request, answer=answer: answer
        for given, params in ((None, {}), ("01ABC", {"operation": "download"})):
            out = _ask(given, **params)
            assert out["status"] == "error" and "gave no token" in out["error"]


# ── whose OneDrive it is ──────────────────────────────────────────────────────


def _file(request):
    if request.url.path.endswith("/content"):
        return httpx.Response(200, content=b"plan")
    return httpx.Response(200, json={"id": "01A", "name": "a.pdf", "size": 4} if "/items/" in request.url.path else {"value": [{"id": "1", "name": "a.pdf"}]})


@pytest.mark.parametrize("given,params", [({"access_token": "theirs"}, {}), (None, {"access_token": " theirs "})])
def test_a_callers_own_token_opens_the_callers_own_files(monkeypatch, graph, given, params):
    """One sign-in served every user of a product, so each of them saw the same OneDrive."""
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "the-deployments")
    graph["answer"] = _file
    listed = _ask(given, **params)
    got = _ask({**(given or {}), "operation": "download", "file_id": "01A"}, **params)
    assert (listed["status"], listed["mode"], got["status"], got["mode"]) == ("success", "caller_token", "success", "caller_token")
    assert [r.headers["authorization"] for r in graph["requests"]] == ["Bearer theirs"] * 3
    assert _ask()["mode"] == "deployment_token" and graph["requests"][-1].headers["authorization"] == "Bearer the-deployments"


@pytest.mark.parametrize("token", ["", "   ", "two words", "a\nb", 5, ["t"], False])
@pytest.mark.parametrize("asked", [{}, {"operation": "download", "file_id": "01A"}])
def test_an_empty_token_is_not_the_deployments_sign_in(monkeypatch, graph, token, asked):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "the-deployments")
    out = _ask({**asked, "access_token": token})
    assert out["status"] == "error" and "sign in first" in out["error"] and out["error_kind"] == "unavailable"
    assert graph["requests"] == [] and "the-deployments" not in str(out)


def test_limit_and_folder_are_read_from_the_input_too(monkeypatch, graph):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    assert _ask({"limit": 7, "folder_id": "01F!2"})["status"] == "success"
    assert _ask({"query": "plan"}, folder_id="01F!2")["status"] == "success"
    first, second = (r.url for r in graph["requests"])
    assert first.path == "/v1.0/me/drive/items/01F!2/children" and first.params["$top"] == "7"
    assert second.path == "/v1.0/me/drive/items/01F!2/search(q='plan')"


@pytest.mark.parametrize("folder_id", ["../root", "a/b", " ", "..", 7])
def test_a_wrong_folder_is_refused_and_not_answered_with_the_top_level(monkeypatch, graph, folder_id):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    assert "folder_id" in _ask({"folder_id": folder_id})["error"] and graph["requests"] == []


@pytest.mark.parametrize("code,kind", [(401, "unavailable"), (403, "input"), (429, "unavailable"), (500, "unavailable"), (503, "unavailable"),
                                       (404, "input"), (400, "input")])
def test_a_sign_in_that_is_not_taken_is_no_mistake_in_the_request(monkeypatch, graph, code, kind):
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "t")
    graph["answer"] = lambda _request: httpx.Response(code, json={})
    for given in ({}, {"operation": "download", "file_id": "01A"}):
        out = _ask(given)
        assert (out["status"], out["error_kind"]) == ("error", kind)
