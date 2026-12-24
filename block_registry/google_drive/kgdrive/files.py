"""Read files and folders of Google Drive with a token: list, walk a folder tree, download, save to disk.

    files, more = await list_files(token, folder_query("root"))
    tree = await walk_folder(token, folder_id)
    content, about = await read_file(token, file_id)
    about = await save_file(token, file_id, "plan.pdf")   # in pieces, for a file of any size

Read only. Every page of a list is read, shared drives are included, a shortcut is followed to its file, and a file
that only exists in Google (a document, a sheet, a form) is exported. What Google refuses is a ``DriveError`` with its
own reason and HTTP status. Needs httpx; imports nothing of the Store.
"""

from __future__ import annotations

import hashlib
import os
import re
import uuid
from pathlib import Path
from typing import Any

import httpx

API = "https://www.googleapis.com/drive/v3"
FOLDER = "application/vnd.google-apps.folder"
SHORTCUT = "application/vnd.google-apps.shortcut"
_NATIVE = "application/vnd.google-apps."
_OFFICE = "application/vnd.openxmlformats-officedocument."
#: A file that only exists in Google has no bytes to download: (the format it is exported to, its extension).
EXPORTS = {
    _NATIVE + "document": (_OFFICE + "wordprocessingml.document", ".docx"),
    _NATIVE + "spreadsheet": (_OFFICE + "spreadsheetml.sheet", ".xlsx"),
    _NATIVE + "presentation": (_OFFICE + "presentationml.presentation", ".pptx"),
}
#: Any other kind of Google's own (a drawing, a form ...).
OTHER_EXPORT = ("application/pdf", ".pdf")

_FIELDS = "id,name,mimeType,size,modifiedTime,webViewLink,parents,md5Checksum,shortcutDetails"
_ID = re.compile(r"[A-Za-z0-9_-]+")
_NOT_IN_A_NAME = re.compile(r'[\\/:*?"<>|\x00-\x1f]')
_PAGE = 1000  # the most files.list gives at once
_PIECE = 1024 * 1024
_MOST_ABOVE = 200  # folders asked for on the way up from a file
_SHARED = {"supportsAllDrives": "true"}


class DriveError(Exception):
    """What went wrong, in plain words. ``fields`` are for the answer: http_status, is_folder, name ..."""

    def __init__(self, message: str, **fields: Any) -> None:
        super().__init__(message)
        self.fields = fields


def check_id(value: Any, name: str = "file_id") -> str:
    """The id, when it can be one. It stands in the address and in the query, so it holds no other sign."""
    if not isinstance(value, str) or not value.strip():
        raise DriveError(f"{name} is required")
    if not _ID.fullmatch(value.strip()):
        raise DriveError(f"{name} must be the id of a Google Drive file, not a name, a path or an address")
    return value.strip()


def literal(text: str) -> str:
    """The text inside the quotes of a Drive query: a backslash or a quote in it ends nothing."""
    return text.replace("\\", "\\\\").replace("'", "\\'")


def folder_query(folder_id: str) -> str:
    """The query for what stands directly in a folder."""
    return f"'{literal(folder_id)}' in parents and trashed=false"


def export_target(mime: str) -> tuple[str, str] | None:
    """(the format to export to, the extension) of Google's own kinds; None for a file with bytes of its own."""
    if not (mime or "").startswith(_NATIVE):
        return None
    return EXPORTS.get(mime, OTHER_EXPORT)


def _client(token: str, timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(headers={"Authorization": f"Bearer {token}"}, timeout=timeout)


def _refusal(status: int, body: bytes) -> DriveError:
    """Google's own reason, with what it means for the caller."""
    try:
        reason = str(httpx.Response(status, content=body).json()["error"]["message"])
    except (ValueError, KeyError, TypeError):
        reason = body[:200].decode("utf-8", "replace").strip()
    means = {401: " The sign-in has ended: sign in again.", 404: " The file is gone, or this account may not see it.",
             429: " Too many requests: try again later."}.get(status, "")
    kind = "unavailable" if status in (401, 429) or status >= 500 else "input"
    return DriveError(f"Google Drive answered {status}: {reason or 'no reason given'}.{means}", http_status=status, error_kind=kind)


def _unreachable(exc: httpx.HTTPError) -> DriveError:
    return DriveError(f"Google Drive could not be reached: {type(exc).__name__}", error_kind="unavailable")


async def _get(client: httpx.AsyncClient, path: str, params: dict[str, Any]) -> httpx.Response:
    try:
        response = await client.get(f"{API}{path}", params={**params, **_SHARED})
    except httpx.HTTPError as exc:
        raise _unreachable(exc) from exc
    if response.status_code != 200:
        raise _refusal(response.status_code, response.content)
    return response


async def _facts(client: httpx.AsyncClient, path: str, params: dict[str, Any]) -> dict[str, Any]:
    """An answer that is a record. A sign-in page of the network in between is no answer of Google's."""
    try:
        answer = (await _get(client, path, params)).json()
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        raise _not_google()
    return answer


def _not_google() -> DriveError:
    return DriveError("what answered is not Google Drive: the network may ask for a sign-in of its own", error_kind="unavailable")


async def _list(client: httpx.AsyncClient, query: str, limit: int | None) -> tuple[list[dict[str, Any]], bool]:
    files: list[dict[str, Any]] = []
    page, seen = None, set()
    while True:
        wanted = _PAGE if limit is None else min(_PAGE, limit - len(files))
        params: dict[str, Any] = {"q": query, "pageSize": wanted, "orderBy": "folder,name", "includeItemsFromAllDrives": "true",
                                  "fields": f"nextPageToken,files({_FIELDS})"}
        if page:
            params["pageToken"] = page
        answer = await _facts(client, "/files", params)
        found = answer.get("files")
        if not isinstance(found, list) or not all(isinstance(f, dict) and isinstance(f.get("id"), str) for f in found):
            raise _not_google()  # Google names the list also when it is empty
        files.extend(found)
        page = answer.get("nextPageToken")
        if not page:
            return files, False
        if limit is not None and len(files) >= limit:
            return files[:limit], True
        if page in seen:
            raise DriveError("Google Drive gave the same page of the list twice; the list is not complete", error_kind="unavailable")
        seen.add(page)


async def list_files(token: str, query: str, limit: int | None = None) -> tuple[list[dict[str, Any]], bool]:
    """(the files a Drive query finds, whether there are more). Every page is read unless ``limit`` stops it."""
    async with _client(token, 30) as client:
        return await _list(client, query, limit)


async def walk_folder(token: str, folder_id: str, max_depth: int = 8, limit: int | None = None) -> dict[str, Any]:
    """Every file under a folder, each with its ``path`` from there.

    A folder that cannot be read, or lies deeper than ``max_depth``, is named in ``problems`` and the rest goes on; when
    the first folder itself cannot be read that is the error. ``has_more`` is True when ``limit`` stopped the walk.
    """
    files: list[dict[str, Any]] = []
    problems: list[str] = []
    too_deep: dict[str, int] = {}
    entered: set[str] = set()
    waiting: list[tuple[str, str, int]] = [(folder_id, "", 0)]
    async with _client(token, 30) as client:
        while waiting:
            here, path, depth = waiting.pop(0)
            if here in entered:
                continue  # a folder met before: Drive's folders can form a ring
            entered.add(here)
            try:
                found, _more = await _list(client, folder_query(here), None)
            except DriveError as exc:
                if not path:
                    raise
                problems.append(f"{path}: {exc}")
                continue
            for entry in found:
                place = f"{path}/{entry.get('name') or ''}".lstrip("/")
                if entry.get("mimeType") != FOLDER:
                    if limit is not None and len(files) >= limit:
                        return {"files": files, "problems": problems, "has_more": True}
                    files.append({**entry, "path": place})
                elif depth >= max_depth:
                    too_deep[path or "/"] = too_deep.get(path or "/", 0) + 1
                else:
                    waiting.append((str(entry.get("id") or ""), place, depth + 1))
    problems += [f"{path}: {count} folder(s) deeper than {max_depth} level(s) were not read" for path, count in sorted(too_deep.items())]
    return {"files": files, "problems": problems, "has_more": False}


async def _file(client: httpx.AsyncClient, file_id: str) -> dict[str, Any]:
    """What Drive says of the file, of the one a shortcut points at. A folder is refused."""
    asked, seen = file_id, set()
    while True:
        seen.add(file_id)
        about = await _facts(client, f"/files/{file_id}", {"fields": _FIELDS})
        if not isinstance(about.get("mimeType"), str):
            raise _not_google()
        about["id"] = file_id
        name = about.get("name") or file_id
        if about.get("mimeType") == FOLDER:
            raise DriveError(f"'{name}' is a folder, not a file: walk it and download its files",
                             is_folder=True, name=name, mime_type=FOLDER, folder_id=file_id)
        if about.get("mimeType") != SHORTCUT:
            return {**about, "shortcut_id": asked} if asked != file_id else about
        target = (about.get("shortcutDetails") or {}).get("targetId")
        if not target or target in seen:
            raise DriveError(f"'{name}' is a shortcut that leads to no file; the file may have been deleted", name=name)
        file_id = check_id(target)


async def _inside(client: httpx.AsyncClient, about: dict[str, Any], folder_id: str) -> None:
    """The file lies in the folder, or in one below it: by the folders above it, one after another. DriveError when not."""
    if folder_id == "root":  # another name of a folder that has an id of its own
        folder_id = str((await _facts(client, "/files/root", {"fields": "id"})).get("id") or "root")
    waiting, seen = list(about.get("parents") or []), set()
    while waiting:
        here = waiting.pop(0)
        if here == folder_id:
            return
        if here in seen:
            continue
        seen.add(here)
        if len(seen) > _MOST_ABOVE:
            break
        try:
            waiting += (await _facts(client, f"/files/{check_id(here)}", {"fields": "id,parents"})).get("parents") or []
        except DriveError as exc:
            if exc.fields.get("http_status") not in (403, 404):
                raise  # a folder above that this account may not see ends the way up; anything else is no answer
    raise DriveError("this file is not in the folder that was named, nor in one below it", folder_id=folder_id, error_kind="input")


def _source(about: dict[str, Any]) -> tuple[str, dict[str, str], str | None]:
    """(address, parameters, extension of the export) to get the file's content from."""
    target = export_target(about.get("mimeType") or "")
    if target is None:
        return f"/files/{about['id']}", {"alt": "media"}, None
    return f"/files/{about['id']}/export", {"mimeType": target[0]}, target[1]


def _described(about: dict[str, Any], extension: str | None, size: int) -> dict[str, Any]:
    """``name`` is what Drive calls the file; ``file_name`` is that as one name on a disk: a file in Drive can be called
    "../plan" or "A/B", and written under that name it would leave its folder."""
    name = about.get("name") or about["id"]
    on_disk = _NOT_IN_A_NAME.sub("_", name).strip(" .") or about["id"]
    out = {"file_id": about["id"], "name": name, "mime_type": about.get("mimeType") or "", "exported_extension": extension,
           "file_name": on_disk if not extension or on_disk.lower().endswith(extension) else on_disk + extension, "size_bytes": size}
    if about.get("shortcut_id"):
        out["shortcut_id"] = about["shortcut_id"]
    return out


def _not_a_page(response: httpx.Response, mime: str) -> None:
    """A page or a message where a file was asked for is the sign-in of the network in between, and not the file."""
    kind = response.headers.get("content-type", "").lower()
    if any(sign in kind and sign not in mime.lower() for sign in ("html", "json")):
        raise DriveError("what answered is a web page or a message and not the file: the network may ask for a sign-in of its own", error_kind="unavailable")


def _begins_as_a_page(content: bytes, mime: str) -> None:
    """The same for an answer that does not say what it is."""
    if "html" not in mime.lower() and content[:300].lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith((b"<!doctype html", b"<html")):
        raise DriveError("what answered is a web page and not the file: the network may ask for a sign-in of its own", error_kind="unavailable")


def _whole(about: dict[str, Any], extension: str | None, size: int, md5: str) -> None:
    """The bytes that arrived are those Google Drive holds. It says nothing of an export, which it makes anew each time."""
    if extension is not None:
        return
    said = about.get("md5Checksum")
    if (said and said != md5) or (not said and str(about.get("size") or "").isdecimal() and int(about["size"]) != size):
        raise DriveError("the file that arrived is not the one Google Drive holds: download it again", error_kind="unavailable")


async def read_file(token: str, file_id: str, folder_id: str | None = None) -> tuple[bytes, dict[str, Any]]:
    """(the file's bytes, what they are). Held in memory: use ``save_file`` for a large one. With ``folder_id`` only a file
    in that folder or below it; of a shortcut it is the file it leads to that has to lie there."""
    async with _client(token, 60) as client:
        about = await _file(client, check_id(file_id))
        if folder_id is not None:
            await _inside(client, about, check_id(folder_id, "folder_id"))
        path, params, extension = _source(about)
        response = await _get(client, path, params)
    mime = params.get("mimeType") or about["mimeType"]
    _not_a_page(response, mime)
    content = response.content
    _begins_as_a_page(content, mime)
    _whole(about, extension, len(content), hashlib.md5(content, usedforsecurity=False).hexdigest())
    return content, _described(about, extension, len(content))


async def save_file(token: str, file_id: str, path: str | os.PathLike[str]) -> dict[str, Any]:
    """The file on disk at ``path``, written piece by piece, with its size and sha256.

    The file stands at ``path`` only when it is whole: a broken download leaves nothing there and an older file as it was.
    """
    target = Path(path)
    part = target.with_name(f"{target.name}.{uuid.uuid4().hex[:12]}.part")  # its own: two downloads to one path never mix
    size, sha256, md5 = 0, hashlib.sha256(), hashlib.md5(usedforsecurity=False)
    async with _client(token, 120) as client:
        about = await _file(client, check_id(file_id))
        address, params, extension = _source(about)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            async with client.stream("GET", f"{API}{address}", params={**params, **_SHARED}) as response:
                if response.status_code != 200:
                    raise _refusal(response.status_code, await response.aread())
                mime = params.get("mimeType") or about["mimeType"]
                _not_a_page(response, mime)
                with open(part, "wb") as out:  # noqa: ASYNC230 - one piece at a time
                    async for piece in response.aiter_bytes(_PIECE):
                        if not size:
                            _begins_as_a_page(piece, mime)
                        out.write(piece)
                        sha256.update(piece)
                        md5.update(piece)
                        size += len(piece)
            _whole(about, extension, size, md5.hexdigest())
            os.replace(part, target)
        except httpx.HTTPError as exc:
            raise _unreachable(exc) from exc
        finally:
            part.unlink(missing_ok=True)
    return {**_described(about, extension, size), "path": str(target), "sha256": sha256.hexdigest()}
