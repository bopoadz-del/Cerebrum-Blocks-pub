"""google_drive and onedrive: a folder the product names keeps a download to itself, and an answer that is not the
service's is neither a file nor an empty list.

Before: ``folder_id`` beside a request's download was left out in silence, and any file of the drive came back; a network's
sign-in page came back as the file, and its "please log in" as a list of 0 files, which a walk called complete. Nothing
here uses the network."""

from __future__ import annotations

import asyncio
import base64

import httpx
import pytest

from app.blocks.google_drive import GoogleDriveBlock
from app.blocks.onedrive import OneDriveBlock

CLIENT = httpx.AsyncClient
PAGE = b"\n<!DOCTYPE html><title>Sign in to the network</title>"
#: file or folder -> the folder it lies in. ``mine`` > ``below`` > plan; ``theirs`` > secret, and a link in mine to it.
ABOVE = {"plan": "below", "below": "mine", "mine": "top", "theirs": "top", "secret": "theirs", "link": "mine", "page": "mine", "shared": None, "top": None}
FOLDERS = {"below", "mine", "theirs", "top"}
BYTES = {"plan": b"%PDF-1.7 plan", "secret": b"%PDF-1.7 secret", "page": PAGE, "shared": b"%PDF"}
MIME = {"page": "text/html"}


class Google:
    block, put = GoogleDriveBlock, {}

    def __call__(self, request):
        path, asked = request.url.path.removeprefix("/drive/v3/files").strip("/"), request.url.params
        if self.put.get("content" if asked.get("alt") == "media" or path.endswith("/export") else "facts"):
            return self.put["content" if asked.get("alt") == "media" or path.endswith("/export") else "facts"]
        if not path:
            return httpx.Response(200, json={"files": []})
        name = "top" if path == "root" else path.split("/")[0]
        if path.endswith("/export"):
            return httpx.Response(200, content=b"PK exported")
        if asked.get("alt") == "media":
            return httpx.Response(200, content=BYTES[name], headers={"content-type": MIME.get(name, "application/pdf")})
        native = "application/vnd.google-apps."
        about = {"id": name, "name": name, "mimeType": native + "folder" if name in FOLDERS else MIME.get(name, "application/pdf")}
        if name == "link":
            about |= {"mimeType": native + "shortcut", "shortcutDetails": {"targetId": "secret"}}
        if name == "doc":
            about |= {"mimeType": native + "document"}
        return httpx.Response(200, json={**about, **({"parents": [ABOVE[name]]} if ABOVE.get(name) else {})})


class Microsoft:
    block, put = OneDriveBlock, {}

    def __call__(self, request):
        path = request.url.path.removeprefix("/v1.0/me/drive/")
        if self.put.get("content" if path.endswith("/content") else "facts"):
            return self.put["content" if path.endswith("/content") else "facts"]
        if not path.startswith("items/") or path.endswith("/children"):
            return httpx.Response(200, json={"value": []})
        name = path.split("/")[1].replace("root", "top")
        if path.endswith("/content"):
            return httpx.Response(200, content=BYTES[name], headers={"content-type": MIME.get(name, "application/octet-stream")})
        about = {"id": name, "name": name, **({"folder": {}} if name in FOLDERS else {"file": {}, "size": len(BYTES[name])})}
        return httpx.Response(200, json={**about, "parentReference": {"id": ABOVE[name]} if ABOVE[name] else {"driveId": "d"}})


@pytest.fixture(params=[Google, Microsoft])
def drive(request, monkeypatch):
    for name in ("SERVICE_ACCOUNT_JSON", "REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.delenv(f"GOOGLE_{name}", raising=False)
        monkeypatch.delenv(f"ONEDRIVE_{name}", raising=False)
    monkeypatch.setenv("GOOGLE_ACCESS_TOKEN", "tok")
    monkeypatch.setenv("ONEDRIVE_ACCESS_TOKEN", "tok")
    service = request.param()
    service.put = {}
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: CLIENT(**kw, transport=httpx.MockTransport(service)))
    service.ask = lambda given=None, **params: asyncio.run(service.block().process(given, params))
    return service


@pytest.mark.parametrize("folder,file,inside", [("mine", "plan", True), ("below", "plan", True), ("root", "plan", True), ("mine", "secret", False), ("theirs", "plan", False),
                                                 ("mine", "shared", False)])
def test_a_folder_the_product_names_keeps_the_download_to_itself(drive, folder, file, inside):
    for out in (drive.ask({"operation": "download", "file_id": file}, folder_id=folder), drive.ask({"query": file}, operation="download", folder_id=folder)):
        if inside:
            assert out["status"] == "success" and base64.b64decode(out["content_base64"]) == BYTES[file]
        else:
            assert out["status"] == "error" and "not in the folder" in out["error"] and "content_base64" not in out


def test_a_shortcut_does_not_lead_out_of_the_folder(drive):
    if isinstance(drive, Google):
        out = drive.ask({"operation": "download", "file_id": "link"}, folder_id="mine")
        assert out["status"] == "error" and "not in the folder" in out["error"]
        assert drive.ask({"operation": "download", "file_id": "link"})["status"] == "success"


@pytest.mark.parametrize("answer", [
    httpx.Response(200, content=PAGE, headers={"content-type": "text/html; charset=utf-8"}), httpx.Response(200, content=PAGE),
    httpx.Response(200, json={"message": "please log in"})])
def test_a_page_of_another_is_no_file(drive, answer):
    drive.put = {"content": answer}
    out = drive.ask("plan", operation="download")
    assert out["status"] == "error" and out["error_kind"] == "unavailable" and "sign-in" in out["error"] and "content_base64" not in out
    drive.put = {}
    page = drive.ask("page", operation="download")  # a file may be a page itself
    assert page["status"] == "success" and base64.b64decode(page["content_base64"]) == PAGE


@pytest.mark.parametrize("answer", [
    httpx.Response(200, content=PAGE), httpx.Response(200, json={"message": "please log in"}), httpx.Response(200, json=[]), httpx.Response(200, json={"files": None, "value": None}),
    httpx.Response(200, json={"files": ["x"], "value": ["x"]}), httpx.Response(200, json={"files": [{}], "value": [{}]})])
def test_an_answer_of_another_is_no_empty_list(drive, answer):
    drive.put = {"facts": answer}
    for given, params in ((None, {}), ("plan", {}), ("plan", {"operation": "download"}), *([("mine", {"operation": "walk"})] if isinstance(drive, Google) else [])):
        out = drive.ask(given, **params)
        assert out["status"] == "error" and out["error_kind"] == "unavailable" and "sign-in" in out["error"], out
    drive.put = {}
    assert drive.ask()["total"] == 0 and drive.ask()["status"] == "success"


def test_an_export_that_is_a_message_is_no_document(drive):
    if isinstance(drive, Google):
        assert drive.ask("doc", operation="download")["file_name"] == "doc.docx"
        drive.put = {"content": httpx.Response(200, json={"message": "please log in"})}
        assert drive.ask("doc", operation="download")["status"] == "error"


@pytest.mark.parametrize("before", [0, 485, 497])
def test_a_secret_at_the_cut_of_a_long_refusal_is_not_shown(drive, monkeypatch, before):
    secret = "refresh-0123456789-abcdef"
    for name, value in (("REFRESH_TOKEN", secret), ("CLIENT_ID", "id"), ("CLIENT_SECRET", "hush-hush-0001")):
        monkeypatch.setenv(f"GOOGLE_{name}", value)
        monkeypatch.setenv(f"ONEDRIVE_{name}", value)
    refused = httpx.Response(400, text="x" * before + secret + " hush-hush-0001")
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: CLIENT(**kw, transport=httpx.MockTransport(lambda _r: refused)))
    out = drive.ask()
    assert out["status"] == "error" and "failed (400)" in out["error"] and "ref" not in out["error"].split("400")[1] and "hush" not in out["error"]
