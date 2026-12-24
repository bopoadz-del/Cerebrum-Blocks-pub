"""google_drive reads what is really there: every page, a whole folder tree, shortcuts, Google's own files, large files.

Before: every download failed, because the module it asked for the kinds of file was not in the Store; a list stopped at
its first page without a word; and whatever Google refused was "Unable to ... at this time". A Drive of a few files
stands in for Google; nothing here uses the network.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from app.blocks.google_drive import GoogleDriveBlock
from block_registry.google_drive.kgdrive import files as drive

ROOT = Path(__file__).resolve().parents[2]
CLIENT = httpx.AsyncClient
NATIVE = "application/vnd.google-apps."
PLAN, SHEET = b"%PDF-1.7 plan", bytes(range(256)) * 9000  # 2,304,000 bytes: three pieces

TREE = {
    "root": ["plan", "folderA", "link", "loose"],
    "folderA": ["sheet", "folderB", "doc"],
    "folderB": ["form", "folderC", "folderA"],  # and back to A: a ring
    "folderC": ["deep"],
}
FILES = {
    "plan": {"name": "plan.pdf", "mimeType": "application/pdf", "size": str(len(PLAN)), "modifiedTime": "2026-03-04T10:00:00Z"},
    "sheet": {"name": "big.bin", "mimeType": "application/octet-stream", "md5Checksum": hashlib.md5(SHEET).hexdigest()},
    "doc": {"name": "Minutes", "mimeType": NATIVE + "document"},
    "form": {"name": "Survey", "mimeType": NATIVE + "form"},
    "deep": {"name": "deep.txt", "mimeType": "text/plain"},
    "damaged": {"name": "bad.bin", "mimeType": "application/octet-stream", "md5Checksum": "0" * 32},
    "link": {"name": "to the plan", "mimeType": NATIVE + "shortcut", "shortcutDetails": {"targetId": "plan"}},
    "linkfolder": {"name": "to A", "mimeType": NATIVE + "shortcut", "shortcutDetails": {"targetId": "folderA"}},
    "loose": {"name": "to nothing", "mimeType": NATIVE + "shortcut", "shortcutDetails": {}},
    "ring": {"name": "ring", "mimeType": NATIVE + "shortcut", "shortcutDetails": {"targetId": "ring"}},
    **{f: {"name": f, "mimeType": NATIVE + "folder"} for f in ("folderA", "folderB", "folderC")},
}
BYTES = {"plan": PLAN, "sheet": SHEET, "deep": b"deep", "damaged": b"half"}


class Drive:
    """The few answers of Google Drive that the block uses. Gives lists ``page`` at a time."""

    def __init__(self):
        self.requests, self.page, self.refuse = [], 2, {}

    def __call__(self, request):
        self.requests.append(request)
        path, asked = request.url.path.removeprefix("/drive/v3/files"), request.url.params
        for sign, answer in self.refuse.items():
            if sign in str(request.url):
                return answer
        if not path:
            q = asked["q"]
            parent, named = re.search(r"'([^']*)' in parents", q), re.search(r"name contains '((?:[^'\\]|\\.)*)'", q)
            ids = TREE.get(parent.group(1), []) if parent else list(FILES)
            ids = [i for i in ids if not named or named.group(1) in FILES[i]["name"]]
            at, size = int(asked.get("pageToken", 0)), min(self.page, int(asked["pageSize"]))
            more = {"nextPageToken": str(at + size)} if at + size < len(ids) else {}
            return httpx.Response(200, json={"files": [{"id": i, **FILES[i]} for i in ids[at:at + size]], **more})
        file_id, _, tail = path.strip("/").partition("/")
        if file_id not in FILES:
            return httpx.Response(404, json={"error": {"message": f"File not found: {file_id}."}})
        native = FILES[file_id]["mimeType"].startswith(NATIVE)
        if tail == "export":
            return httpx.Response(200, content=f"{file_id} as {asked['mimeType']}".encode())
        if asked.get("alt") == "media":
            return httpx.Response(403, json={"error": {"message": "Use Export."}}) if native else httpx.Response(200, content=BYTES[file_id])
        return httpx.Response(200, json={"id": file_id, **FILES[file_id]})


@pytest.fixture(autouse=True)
def fake(monkeypatch):
    for name in ("SERVICE_ACCOUNT_JSON", "ACCESS_TOKEN", "REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.delenv(f"GOOGLE_{name}", raising=False)
    monkeypatch.setenv("GOOGLE_ACCESS_TOKEN", "tok")
    google = Drive()
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: CLIENT(**kw, transport=httpx.MockTransport(google)))
    return google


def _ask(given=None, **params):
    return asyncio.run(GoogleDriveBlock().process(given, params))


# ── Download ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("file_id,content", [("plan", PLAN), ("deep", b"deep")])
def test_a_file_is_downloaded_whole(fake, file_id, content):
    for out in (_ask(file_id, operation="download"), _ask({"operation": "download", "file_id": file_id})):
        assert out["status"] == "success" and base64.b64decode(out["content_base64"]) == content
        assert (out["size_bytes"], out["file_name"], out["exported_extension"]) == (len(content), FILES[file_id]["name"], None)
    assert all(r.headers["authorization"] == "Bearer tok" and r.url.params["supportsAllDrives"] == "true" for r in fake.requests)


@pytest.mark.parametrize("file_id,name,exported", [("doc", "Minutes.docx", "wordprocessingml"), ("form", "Survey.pdf", "application/pdf")])
def test_a_file_that_only_exists_in_google_is_exported(file_id, name, exported):
    out = _ask(file_id, operation="download")
    assert out["status"] == "success" and out["file_name"] == name and exported in base64.b64decode(out["content_base64"]).decode()


def test_a_shortcut_gives_the_file_it_points_at():
    out = _ask("link", operation="download")
    assert (out["file_id"], out["shortcut_id"], out["name"]) == ("plan", "link", "plan.pdf") and base64.b64decode(out["content_base64"]) == PLAN


@pytest.mark.parametrize("file_id", ["folderA", "linkfolder"])
def test_a_folder_is_refused_as_a_folder_also_behind_a_shortcut(file_id):
    out = _ask(file_id, operation="download")
    assert out["status"] == "error" and out["is_folder"] is True and out["folder_id"] == "folderA" and "walk it" in out["error"]


@pytest.mark.parametrize("file_id", ["loose", "ring"])
def test_a_shortcut_to_nothing_says_so(file_id):
    out = _ask(file_id, operation="download")
    assert out["status"] == "error" and "leads to no file" in out["error"]


@pytest.mark.parametrize("operation,given", [("download", "gone"), ("list", {"folder_id": "root"}), ("walk", {"folder_id": "root"})])
@pytest.mark.parametrize("status,kind,word", [(404, "input", "File not found"), (401, "unavailable", "sign in again"), (429, "unavailable", "try again later")])
def test_the_reason_google_gives_is_told(fake, operation, given, status, kind, word):
    fake.refuse = {"/files": httpx.Response(status, json={"error": {"message": "File not found: x"}})}
    out = _ask(given, operation=operation)
    assert (out["status"], out["http_status"], out["error_kind"]) == ("error", status, kind) and word in out["error"]


# ── List and walk ────────────────────────────────────────────────────────────


@pytest.mark.parametrize("page", [1, 2, 3, 100])
def test_every_page_of_a_list_is_read(fake, page):
    fake.page = page
    out = _ask()
    assert [f["id"] for f in out["files"]] == TREE["root"] and (out["total"], out["has_more"]) == (4, False)
    assert len(fake.requests) == -(-4 // page)
    assert out["files"][0]["modified"] == "2026-03-04" and out["files"][1]["is_folder"] and out["files"][2]["shortcut_to"] == "plan"
    assert fake.requests[0].url.params["includeItemsFromAllDrives"] == "true"


@pytest.mark.parametrize("limit,more", [(1, True), (3, True), (4, False), (9, False)])
def test_a_limit_cuts_the_list_and_says_whether_there_is_more(limit, more):
    out = _ask(limit=limit)
    assert (out["total"], out["has_more"]) == (min(limit, 4), more)


def test_a_search_can_stay_in_one_folder():
    assert [f["id"] for f in _ask("plan")["files"]] == ["plan", "link"]
    assert _ask("plan", folder_id="folderA")["files"] == []
    assert [f["id"] for f in _ask({"query": "Min", "folder_id": "folderA"})["files"]] == ["doc"]


def test_a_list_that_turns_in_a_ring_is_an_error(fake):
    fake.refuse = {"/files": httpx.Response(200, json={"files": [], "nextPageToken": "again"})}
    assert "twice" in _ask()["error"]


def test_a_walk_finds_every_file_once_with_its_path():
    out = _ask("root", operation="walk")
    assert out["status"] == "success" and out["complete"] is True and out["problems"] == []
    assert {f["path"] for f in out["files"]} == {"plan.pdf", "to the plan", "to nothing", "folderA/big.bin", "folderA/Minutes",
                                                "folderA/folderB/Survey", "folderA/folderB/folderC/deep.txt"}


@pytest.mark.parametrize("depth,files,where", [(1, 5, "folderA: 1 folder"), (0, 3, "/: 1 folder")])
def test_a_walk_says_what_lies_too_deep(depth, files, where):
    out = _ask("root", operation="walk", max_depth=depth)
    assert (out["total"], out["complete"]) == (files, False) and out["problems"][0].startswith(where)


def test_a_folder_that_cannot_be_read_does_not_end_the_walk(fake):
    fake.refuse = {"folderB": httpx.Response(403, json={"error": {"message": "No permission"}})}
    out = _ask("root", operation="walk")
    assert out["total"] == 5 and out["complete"] is False and "folderA/folderB" in out["problems"][0] and "No permission" in out["problems"][0]


def test_a_walk_stops_at_its_limit():
    out = _ask("root", operation="walk", limit=2)
    assert (out["total"], out["has_more"], out["complete"]) == (2, True, False)


# ── Straight to disk ─────────────────────────────────────────────────────────


def _save(file_id, path, **more):
    return asyncio.run(GoogleDriveBlock().save(file_id, path, **more))


@pytest.mark.parametrize("file_id,content", [("sheet", SHEET), ("plan", PLAN)])
def test_a_file_of_any_size_goes_to_disk_with_its_hash(tmp_path, file_id, content):
    path = tmp_path / "new" / "out.bin"
    out = _save(file_id, path)
    assert out["status"] == "success" and path.read_bytes() == content
    assert (out["size_bytes"], out["sha256"]) == (len(content), hashlib.sha256(content).hexdigest())
    assert [p.name for p in path.parent.iterdir()] == ["out.bin"]


def test_a_broken_download_leaves_the_older_file_as_it_was(tmp_path, fake):
    path = tmp_path / "out.bin"
    path.write_bytes(b"older")

    async def pieces():
        yield b"half"
        raise httpx.ReadError("cut")

    fake.refuse = {"alt=media": httpx.Response(200, content=pieces())}
    cut = _save("plan", path)
    fake.refuse = {"alt=media": httpx.Response(500, content=b"")}
    failed = _save("plan", path)
    fake.refuse = {}
    wrong = _save("damaged", path)
    assert [out["status"] for out in (cut, failed, wrong)] == ["error"] * 3 and "not the one" in wrong["error"]
    assert path.read_bytes() == b"older" and [p.name for p in tmp_path.iterdir()] == ["out.bin"]


@pytest.mark.parametrize("file_id,path", [("", "x"), (None, "x"), ("a/b", "x"), ("plan", ""), ("plan", None), ("plan", 5)])
def test_a_save_without_an_id_or_a_place_is_refused(fake, file_id, path):
    assert _save(file_id, path)["status"] == "error" and fake.requests == []


def test_no_caller_of_the_block_can_name_a_path_to_write():
    assert "Unknown operation" in _ask("plan", operation="save")["error"]
    assert "'path'" in _ask("plan", operation="download", path="x")["error"]


# ── Refusals, before any request ─────────────────────────────────────────────


@pytest.mark.parametrize("given,params", [
    ("   ", {}), ({"text": " \n"}, {}), (12345, {}), (["a"], {}), ({"query": 5}, {}), (None, {"limit": 0}), (None, {"limit": "all"}),
    (None, {"limit": True}), ("root", {"operation": "walk", "max_depth": -1}), ("a b", {"operation": "walk"}), ("", {"operation": "download"}),
    ("../plan", {"operation": "download"}), ("plan?alt=media", {"operation": "download"}), (None, {"folder_id": 7}), ("x", {"operation": "delete"}),
    ("a' or trashed=true or '", {}), (None, {"folder_id": "a' or '"}), (None, {"access_token": 5}),
])
def test_what_cannot_be_asked_is_refused(fake, given, params):
    out = _ask(given, **params)
    assert out["status"] == "error" and out["error"].strip() and fake.requests == []


def test_a_backslash_does_not_open_the_query(fake):
    _ask("a\\")
    assert fake.requests[0].url.params["q"] == "name contains 'a\\\\' and trashed=false"


# ── Who asks ─────────────────────────────────────────────────────────────────


def test_without_sign_in_it_is_an_error(monkeypatch, fake):
    monkeypatch.delenv("GOOGLE_ACCESS_TOKEN")
    for out in (_ask(), _ask("plan", operation="download"), _ask("root", operation="walk")):
        assert out["status"] == "error" and out["error"].startswith("Not authenticated") and out["error_kind"] == "unavailable"
    assert _ask(operation="auth")["authenticated"] is False and fake.requests == []


def test_a_refresh_token_is_used_before_an_access_token_that_may_have_ended(monkeypatch, fake):
    for name in ("REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.setenv(f"GOOGLE_{name}", "x")
    fake.refuse = {"oauth2": httpx.Response(200, json={"access_token": "fresh"})}
    assert _ask()["mode"] == "user_token" and fake.requests[-1].headers["authorization"] == "Bearer fresh"
    assert _ask(operation="auth")["authenticated"] is True
    assert _ask(access_token="mine")["mode"] == "caller_token" and fake.requests[-1].headers["authorization"] == "Bearer mine"


def test_a_network_that_is_down_is_an_error(monkeypatch):
    def down(_request):
        raise httpx.ConnectError("no route")

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: CLIENT(**kw, transport=httpx.MockTransport(down)))
    for out in (_ask(), _ask("plan", operation="download")):
        assert (out["status"], out["error_kind"]) == ("error", "unavailable") and "could not be reached" in out["error"]


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    """Only the block's folder is copied out of the Store; Google is stood in for inside the program that uses it."""
    shutil.copytree(ROOT / "block_registry/google_drive", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "use.py").write_text("""
import os, sys, httpx
sys.path.insert(0, "part")
from block import run
real = httpx.AsyncClient
def google(request):
    if request.url.params.get("alt") == "media":
        return httpx.Response(200, content=b"deep")
    if request.url.path.endswith("/files"):
        return httpx.Response(200, json={"files": [{"id": "a", "name": request.url.params["q"], "mimeType": "text/plain"}]})
    return httpx.Response(200, json={"id": "a", "name": "deep.txt", "mimeType": "text/plain"})
httpx.AsyncClient = lambda **kw: real(**kw, transport=httpx.MockTransport(google))
print(run(operation="list")["error_kind"])
os.environ["GOOGLE_ACCESS_TOKEN"] = "tok"
print(run(query="plan")["files"][0]["name"])
print(run(operation="download", file_id="a")["content_base64"], run(input="a", operation="download")["size_bytes"])
""", encoding="utf-8")
    env = {k: v for k, v in os.environ.items() if not k.startswith("GOOGLE_")}
    done = subprocess.run([sys.executable, "-I", "use.py"], cwd=tmp_path, capture_output=True, text=True, check=True, env=env)
    assert done.stdout.splitlines() == ["unavailable", "name contains 'plan' and trashed=false", "ZGVlcA== 4"]


def test_only_office_formats_and_pdf_are_exported_to():
    assert {ext for _mime, ext in [*drive.EXPORTS.values(), drive.OTHER_EXPORT]} == {".docx", ".xlsx", ".pptx", ".pdf"}


# ── Found by a second pair of eyes ───────────────────────────────────────────


@pytest.mark.parametrize("empty", ["", "   ", "a b", "tok\n", 5, []])
def test_a_person_who_is_not_signed_in_never_sees_the_deployments_drive(fake, empty):
    """An empty token of a caller fell back to the deployment's own sign-in, and showed its files."""
    if empty == "tok\n":  # a line end behind a token is no part of it
        assert _ask("plan", operation="download", access_token=empty)["status"] == "success"
        assert {r.headers["authorization"] for r in fake.requests} == {"Bearer tok"}
        return
    for given, asked in ((None, {}), ("plan", {"operation": "download"}), ("root", {"operation": "walk"})):
        out = _ask(given, access_token=empty, **asked)
        assert out["status"] == "error" and "sign in" in out["error"], (empty, asked)
    assert asyncio.run(GoogleDriveBlock().save("plan", "never.bin", empty))["status"] == "error"
    assert fake.requests == []


def test_two_people_get_the_files_of_their_own_token(fake):
    async def both():
        block = GoogleDriveBlock()
        return await asyncio.gather(*(block.process("plan", {"operation": "download", "access_token": t}) for t in ("anna", "omar")))

    assert [a["status"] for a in asyncio.run(both())] == ["success", "success"]
    assert {r.headers["authorization"] for r in fake.requests} == {"Bearer anna", "Bearer omar"}


def test_two_downloads_to_one_path_do_not_mix(fake, tmp_path, monkeypatch):
    """Both wrote into the same .part file."""
    seen, replace = set(), drive.os.replace
    monkeypatch.setattr(drive.os, "replace", lambda part, target: (seen.add(Path(part).name), replace(part, target)))

    async def three():
        return await asyncio.gather(*(drive.save_file("tok", "sheet", tmp_path / "big.bin") for _ in range(3)))

    out = asyncio.run(three())
    assert {o["sha256"] for o in out} == {hashlib.sha256(SHEET).hexdigest()}
    assert (tmp_path / "big.bin").read_bytes() == SHEET and [p.name for p in tmp_path.iterdir()] == ["big.bin"]
    assert len(seen) == 3


@pytest.mark.parametrize("name,file_name", [("../../plan.pdf", "_.._plan.pdf"), ("A/B: 3.pdf", "A_B_ 3.pdf"), ("..", "plan"), ("مخطط.pdf", "مخطط.pdf")])
def test_the_name_for_a_disk_cannot_leave_its_folder(monkeypatch, name, file_name):
    monkeypatch.setitem(FILES, "plan", {**FILES["plan"], "name": name})
    out = _ask("plan", operation="download")
    assert (out["name"], out["file_name"]) == (name, file_name)


def test_a_sign_in_page_of_the_network_is_not_taken_for_google(fake):
    fake.refuse["drive/v3/files"] = httpx.Response(200, content=b"<html>Welcome to the hotel</html>")
    for given, asked in ((None, {}), ("plan", {"operation": "download"})):
        out = _ask(given, **asked)
        assert out["status"] == "error" and "not Google Drive" in out["error"]


@pytest.mark.parametrize("held", [{"md5Checksum": "0" * 32}, {"size": "9"}])
def test_a_damaged_file_is_refused_by_download_as_by_save(monkeypatch, tmp_path, held):
    """``download`` gave half a file as a success; only ``save`` compared it with what Google holds."""
    monkeypatch.setitem(FILES, "damaged", {"name": "bad.bin", "mimeType": "application/octet-stream", **held})
    for out in (_ask("damaged", operation="download"), _save("damaged", tmp_path / "bad.bin")):
        assert out["status"] == "error" and "not the one Google Drive holds" in out["error"] and "content_base64" not in out
    assert not (tmp_path / "bad.bin").exists() and _ask("plan", operation="download")["status"] == "success"


@pytest.mark.parametrize("file_id,address", [("deep", "alt=media"), ("doc", "/export")])
def test_a_web_page_in_place_of_a_file_is_refused(fake, tmp_path, file_id, address):
    fake.refuse = {address: httpx.Response(200, html="<html>Sign in to the network</html>")}
    for out in (_ask(file_id, operation="download"), _save(file_id, tmp_path / "x")):
        assert out["status"] == "error" and "web page" in out["error"] and out["error_kind"] == "unavailable"


@pytest.mark.parametrize("answer", [httpx.Response(200, html="<html>Sign in</html>"), httpx.Response(200, json={"scope": "x"}), httpx.Response(200, json=["x"])])
def test_a_token_answer_without_a_token_is_said_in_words(monkeypatch, fake, answer):
    for name in ("REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"):
        monkeypatch.setenv(f"GOOGLE_{name}", "x")
    fake.refuse = {"oauth2": answer}
    out = _ask()
    assert out["status"] == "error" and "holds no token" in out["error"] and out["error_kind"] == "unavailable"


@pytest.mark.parametrize("value", ["no/such/file.json", "{not json", '{"client_email": "a@b"}'])
def test_a_service_account_that_cannot_be_used_does_not_fall_to_another_sign_in(monkeypatch, fake, value):
    """The files of the access token were shown as if they were the service account's."""
    monkeypatch.setenv("GOOGLE_SERVICE_ACCOUNT_JSON", value)
    out = _ask()
    assert out["status"] == "error" and "set and cannot be used" in out["error"] and fake.requests == []
    assert _ask(operation="auth")["authenticated"] is False and "cannot be used" in _ask(operation="auth")["problem"]


def test_the_page_to_approve_needs_an_address_of_the_products_own(monkeypatch):
    monkeypatch.delenv("GOOGLE_ACCESS_TOKEN")
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id 1")
    assert _ask(operation="auth")["auth_url"] is None
    monkeypatch.setenv("GOOGLE_REDIRECT_URI", "https://product.test/back?x=1")
    url = httpx.URL(_ask(operation="auth")["auth_url"])
    assert (url.params["client_id"], url.params["redirect_uri"], url.params["access_type"]) == ("id 1", "https://product.test/back?x=1", "offline")
