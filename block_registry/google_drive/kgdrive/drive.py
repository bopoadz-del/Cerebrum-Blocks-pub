"""Google Drive, read only: list, search, walk a folder tree, download, save to disk.

    drive = DriveReader()
    await drive.process({"operation": "list", "folder_id": "root"})           # every page; "query" searches by name
    await drive.process({"operation": "walk", "folder_id": "<id>"})           # the whole tree under a folder
    await drive.process({"operation": "download", "file_id": "<id>"})         # base64; shortcuts and Google's own files too
    await drive.save("<id>", "plans/a.pdf")                                   # a file of any size, straight to disk
"""

from __future__ import annotations

import base64
import os
import re
from typing import Any

from . import files as drive
from . import signin
from .onecall import NotOneCall, one_call

TAKES = ("operation", "query", "folder_id", "file_id", "limit", "max_depth", "access_token")
#: Names of one field: a Store that is handed a bare text puts it under ``text``, and every other block calls its operation an action.
SAME = (("query", "text", "input", "url"), ("operation", "action"))


def _reject_quote(value: str, field: str) -> dict[str, Any] | None:
    """A single quote ends a text in Drive's query language, and Google offers no way to pass a text beside the query: what
    stands behind the quote would be read as a query of its own. So the sign is refused."""
    if value and "'" in value:
        return {"status": "error", "error": f"{field} may not contain single quotes"}
    return None


class DriveReader:
    async def save(self, file_id: str, path: Any, access_token: str | None = None) -> dict[str, Any]:
        """Download a file of any size straight to ``path``. Answers its size and sha256.

        For the product's own code only: ``process`` does not offer it, so no caller of the block can name a path to write.
        """
        if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
            return {"status": "error", "operation": "save", "error": "path is required: where the file is to stand"}
        try:
            drive.check_id(file_id)
            token, _mode = await self._token(access_token)
            return {"status": "success", "operation": "save", **await drive.save_file(token, file_id, path)}
        except drive.DriveError as exc:
            return {"status": "error", "operation": "save", "error": str(exc), **exc.fields}
        except OSError as exc:
            return {"status": "error", "operation": "save", "error": f"The file could not be written: {exc.strerror or exc}"}

    @staticmethod
    async def _token(given: Any) -> tuple[str, str]:
        """(a token to ask with, where it is from): the caller's own, or the one the deployment is set up with.

        A token that was handed over and is empty is a person who is not signed in. Falling back to the deployment's own
        sign-in then would show that person somebody else's files."""
        if given is not None:
            if not isinstance(given, str) or not re.fullmatch(r"[\x21-\x7e]+", given.strip()):
                raise drive.DriveError("access_token is empty or is no token: sign in first", error_kind="unavailable")
            return given.strip(), "caller_token"
        try:
            return await signin.get_access_token(), signin.auth_mode()
        except Exception as exc:  # noqa: BLE001 - whatever fails here, the caller is not signed in
            raise drive.DriveError(f"Not authenticated: {exc}", error_kind="unavailable", auth_url=signin.oauth_url() or None) from exc

    @staticmethod
    def _row(f: dict[str, Any]) -> dict[str, Any]:
        mime = f.get("mimeType") or ""
        row = {
            "id": f.get("id"),
            "name": f.get("name"),
            "mime_type": mime,
            "is_folder": mime == drive.FOLDER,
            "type": mime.split("/")[-1],
            "size_bytes": int(f["size"]) if str(f.get("size") or "").isdecimal() else None,  # Google's own files have none
            "modified": (f.get("modifiedTime") or "")[:10],
            "url": f.get("webViewLink") or "",
        }
        if mime == drive.SHORTCUT:
            row["shortcut_to"] = (f.get("shortcutDetails") or {}).get("targetId")
        if "path" in f:
            row["path"] = f["path"]
        return row

    async def process(self, input_data: Any, params: dict | None = None) -> dict[str, Any]:
        if input_data is not None and not isinstance(input_data, (str, dict)):
            return {"status": "error", "error": f"The input must be text or a record, not {type(input_data).__name__}"}
        # params is what the program says, the input may be what a request sent; where they differ it is refused
        try:
            data = one_call({"text": input_data} if isinstance(input_data, str) else input_data, params, TAKES, SAME)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        setting = data.get

        operation = setting("operation", "list")
        text = data.get("query") or ""
        if not isinstance(text, str) or (text and not text.strip()):
            return {"status": "error", "operation": operation, "error": "The search text or file id must be text, and not only spaces"}
        text = text.strip()
        # the text of a walk is its folder and the text of a download its file: named twice, both must be one
        named = {"walk": "folder_id", "download": "file_id"}.get(operation) if isinstance(operation, str) else None
        if named and text and setting(named) not in (None, "", text):
            return {"status": "error", "operation": operation, "error": f"the text and {named} name two different ones; give one"}

        # ── Auth status / URL ─────────────────────────────────────────────────
        if operation in ("auth", "status"):
            mode, url = signin.auth_mode(), signin.oauth_url()
            return {
                "status": "success",
                "operation": "auth",
                "authenticated": mode != "unconfigured",
                "credentials_configured": bool(os.getenv("GOOGLE_CLIENT_ID")) or mode == "service_account",
                "mode": mode,
                "auth_url": url or None,
                **({"problem": f"GOOGLE_SERVICE_ACCOUNT_JSON is set and cannot be used: {signin.fault()}"} if signin.fault() else {}),
                "instructions": (
                    "A sign-in is set up; it is used with the next list or download. Use operation=list to browse files."
                    if mode != "unconfigured" else
                    "Visit auth_url, approve, and exchange the code that arrives at GOOGLE_REDIRECT_URI for a refresh token; then set "
                    "GOOGLE_REFRESH_TOKEN beside GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET."
                    if url else
                    "Set GOOGLE_SERVICE_ACCOUNT_JSON; or GOOGLE_REFRESH_TOKEN with GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET. For the "
                    "page where a person approves, set GOOGLE_CLIENT_ID and GOOGLE_REDIRECT_URI."
                ),
            }

        try:
            if operation == "list":
                return await self._list(text, setting)
            if operation == "walk":
                return await self._walk(text or setting("folder_id", "root"), setting)
            if operation == "download":
                return await self._download(text or setting("file_id"), setting)
        except drive.DriveError as exc:
            return {"status": "error", "operation": operation, "error": str(exc), **exc.fields}
        return {"status": "error", "error": f"Unknown operation: {operation}. Use: auth, list, walk, download"}

    @staticmethod
    def _whole(name: str, value: Any, least: int) -> Any:
        if value is not None and (isinstance(value, bool) or not isinstance(value, int) or value < least):
            raise drive.DriveError(f"{name} must be a whole number of {least} or more")
        return value

    # ── List files ────────────────────────────────────────────────────────────
    async def _list(self, query: str, setting: Any) -> dict[str, Any]:
        # Validate before authenticating: a bad query is bad regardless of
        # who is asking, and checking after the token would make this
        # unreachable wherever the refresh grant raises first.
        folder_id = setting("folder_id", "")
        bad = _reject_quote(query, "Search query") or _reject_quote(folder_id if isinstance(folder_id, str) else "", "folder_id")
        if bad:
            return bad
        limit = self._whole("limit", setting("limit"), 1)
        # A search looks through the whole Drive, or directly in the folder when one is named; without either the top
        # level is listed, so the user sees their actual Drive and not the newest files at any depth.
        parts = [f"name contains '{drive.literal(query)}'"] if query else []
        if folder_id or not query:
            parts.append(f"'{drive.check_id(folder_id or 'root', 'folder_id')}' in parents")
        token, mode = await self._token(setting("access_token"))
        found, more = await drive.list_files(token, " and ".join([*parts, "trashed=false"]), limit)
        return {"status": "success", "operation": "list", "mode": mode, "files": [self._row(f) for f in found],
                "total": len(found), "has_more": more}

    # ── A folder and all below it ─────────────────────────────────────────────
    async def _walk(self, folder_id: Any, setting: Any) -> dict[str, Any]:
        folder_id = drive.check_id(folder_id, "folder_id")
        depth = self._whole("max_depth", setting("max_depth", 8), 0)
        limit = self._whole("limit", setting("limit"), 1)
        token, mode = await self._token(setting("access_token"))
        out = await drive.walk_folder(token, folder_id, depth, limit)
        return {"status": "success", "operation": "walk", "mode": mode, "folder_id": folder_id,
                "files": [self._row(f) for f in out["files"]], "total": len(out["files"]),
                "complete": not out["problems"] and not out["has_more"], "problems": out["problems"], "has_more": out["has_more"]}

    # ── Download / read file ──────────────────────────────────────────────────
    async def _download(self, file_id: Any, setting: Any) -> dict[str, Any]:
        if not file_id:
            return {"status": "error", "operation": "download", "error": "file_id required for download"}
        file_id, folder_id = drive.check_id(file_id), setting("folder_id")
        if folder_id is not None:  # a folder that was named keeps the download to itself, whoever named the file
            folder_id = drive.check_id(folder_id, "folder_id")
        token, _mode = await self._token(setting("access_token"))
        content, about = await drive.read_file(token, file_id, folder_id)
        return {"status": "success", "operation": "download", **about, "content_base64": base64.b64encode(content).decode()}
