"""OneDrive Block - real Microsoft Graph API, with the caller's own token or the deployment's sign-in

    block = OneDriveBlock()
    await block.process({"operation": "list", "access_token": "<theirs>"})     # that person's OneDrive
    await block.process({"operation": "list", "folder_id": "<id>"})           # the deployment's own; "query" searches
    await block.process({"operation": "download", "file_id": "<id>"})         # base64

Read only. A product with users of its own gives each person's access_token: without one every caller sees the one
OneDrive the deployment is signed in to.
"""

import base64
import os
import re
from typing import Any, Dict
from urllib.parse import quote

import httpx

from app.core.one_call import NotOneCall, one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import INPUT, UNAVAILABLE, BlockUnavailable, error_kind

_GRAPH_API = "https://graph.microsoft.com/v1.0"
_AUTH_BASE = "https://login.microsoftonline.com"
# Block only implements list+download — Files.Read is sufficient.
# Files.ReadWrite was previously requested but never used; keeping it
# would mean a leaked refresh token grants tenant-wide write access to
# the user's OneDrive.
_SCOPES = ["Files.Read"]


def _auth_url() -> str:
    client_id = os.getenv("ONEDRIVE_CLIENT_ID", "")
    tenant = os.getenv("ONEDRIVE_TENANT_ID", "common")
    redirect = os.getenv("ONEDRIVE_REDIRECT_URI", "http://localhost:8000/auth/onedrive/callback")
    if not client_id:
        return ""
    scope = "%20".join(_SCOPES + ["offline_access"])
    return (
        f"{_AUTH_BASE}/{tenant}/oauth2/v2.0/authorize"
        f"?client_id={client_id}"
        f"&response_type=code"
        f"&redirect_uri={redirect}"
        f"&scope={scope}"
        f"&response_mode=query"
    )


async def _get_access_token() -> str:
    """Refresh access token using ONEDRIVE_REFRESH_TOKEN or fall back to ONEDRIVE_ACCESS_TOKEN."""
    refresh_token = os.getenv("ONEDRIVE_REFRESH_TOKEN")
    client_id = os.getenv("ONEDRIVE_CLIENT_ID")
    client_secret = os.getenv("ONEDRIVE_CLIENT_SECRET")

    if refresh_token and client_id and client_secret:
        tenant = os.getenv("ONEDRIVE_TENANT_ID", "common")
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                f"{_AUTH_BASE}/{tenant}/oauth2/v2.0/token",
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                    "scope": " ".join(_SCOPES + ["offline_access"]),
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code == 200:
                try:
                    token = resp.json()["access_token"]
                except (ValueError, KeyError, TypeError):
                    token = None
                if not isinstance(token, str) or not token.strip():
                    raise BlockUnavailable("Token refresh gave no token: what answered is not Microsoft's sign-in")
                return token.strip()
            said = resp.text
            for secret in sorted((refresh_token, client_secret), key=len, reverse=True):
                said = said.replace(secret, "***")  # before it is cut: a secret at the cut would show its first part
            raise BlockUnavailable(f"Token refresh failed ({resp.status_code}): {said[:500]}")

    access_token = os.getenv("ONEDRIVE_ACCESS_TOKEN", "")
    if access_token:
        return access_token

    raise BlockUnavailable(
        "No OneDrive credentials configured. Set ONEDRIVE_CLIENT_ID + ONEDRIVE_CLIENT_SECRET + ONEDRIVE_REFRESH_TOKEN, "
        "or set ONEDRIVE_ACCESS_TOKEN directly."
    )


_ELSE = "what answered is not OneDrive: the network may ask for a sign-in of its own"
_MOST_ABOVE = 200  # folders asked for on the way up from a file


def _record(resp: Any) -> Dict[str, Any]:
    """The record OneDrive answered. A sign-in page, or a message of something in between, is none."""
    resp.raise_for_status()
    try:
        found = resp.json()
    except ValueError:
        found = None
    if not isinstance(found, dict):
        raise BlockUnavailable(_ELSE)
    return found


async def _item(client: Any, headers: Dict[str, str], item_id: str) -> Dict[str, Any]:
    """What OneDrive says of one file or folder."""
    about = _record(await client.get(f"{_GRAPH_API}/me/drive/items/{item_id}", headers=headers,
                                     params={"$select": "id,name,size,file,folder,parentReference"}))
    if not isinstance(about.get("id"), str):
        raise BlockUnavailable(_ELSE)
    return about


async def _inside(client: Any, headers: Dict[str, str], about: Dict[str, Any], folder_id: str) -> bool:
    """Whether a file lies in a folder or in one below it, by the folders above it, one after another."""
    folder_id = (await _item(client, headers, folder_id))["id"]  # "root" is another name of a folder with an id of its own
    for _ in range(_MOST_ABOVE):
        above = (about.get("parentReference") or {}).get("id")
        if above == folder_id:
            return True
        if not isinstance(above, str) or not above:
            return False
        about = await _item(client, headers, above)
    return False


def _not_the_file(resp: Any, about: Dict[str, Any]) -> str:
    """Why what arrived is not the file OneDrive holds; "" when it is. A page or a message where a file was asked for is the
    sign-in of something in between, unless it is as large as the file: a file can be a page too."""
    kind = resp.headers.get("content-type", "").lower()
    page = "html" in kind or "json" in kind or resp.content[:300].lstrip(b"\xef\xbb\xbf \t\r\n").lower().startswith((b"<!doctype html", b"<html"))
    size, came = about.get("size"), len(resp.content)
    if size == came and not isinstance(size, bool):
        return ""
    if page:
        return "what answered is a web page or a message and not the file: the network may ask for a sign-in of its own"
    if isinstance(size, int) and not isinstance(size, bool):
        return f"the file did not arrive whole: {came} bytes came and OneDrive holds {size}. Download it again"
    return ""


TAKES = ("operation", "query", "folder_id", "file_id", "limit", "access_token")
#: Names of one field: the Store puts a bare text under ``text``, and every other block calls its operation an action.
SAME = (("query", "text", "input", "url"), ("operation", "action"))


class OneDriveBlock(UniversalBlock):
    """OneDrive: list, read, download files via Microsoft Graph"""

    name = "onedrive"
    version = "2.0"
    description = "OneDrive file operations — set ONEDRIVE_CLIENT_ID + ONEDRIVE_CLIENT_SECRET + ONEDRIVE_REFRESH_TOKEN or ONEDRIVE_ACCESS_TOKEN, or give each caller's own access_token"
    layer = 4
    tags = ["integration", "storage", "cloud", "microsoft"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    ui_schema = {
        "input": {
            "type": "text",
            "accept": ["*/*"],
            "placeholder": "File path, ID, or search query...",
            "multiline": False,
        },
        "output": {
            "type": "list",
            "fields": [{"name": "files", "type": "array", "label": "Files"}],
        },
        "quick_actions": [
            {"icon": "☁️", "label": "Browse OneDrive", "prompt": "List files from OneDrive"},
            {"icon": "🔑", "label": "Auth", "prompt": "Authenticate with OneDrive"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        if input_data is not None and not isinstance(input_data, (str, dict)):
            return {"status": "error", "error": f"The input must be text or a record, not {type(input_data).__name__}"}
        # params is what the program says, the input may be what a request sent; where they differ it is refused
        try:
            data = one_call({"text": input_data} if isinstance(input_data, str) else input_data, params, TAKES, SAME)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        setting = data.get

        operation = setting("operation", "list")
        query = data.get("query") or ""
        if not isinstance(query, str):
            return {"status": "error", "error": f"The search text or file id must be text, not {type(query).__name__}"}
        if query and not query.strip():
            return {"status": "error", "error": "The search text or file id is only spaces"}
        query = query.strip()
        if operation == "download" and query and setting("file_id") not in (None, "", query):
            return {"status": "error", "operation": operation, "error": "the text and file_id name two different files; give one"}

        # ── Auth / status ─────────────────────────────────────────────────────
        if operation in ("auth", "status"):
            has_refresh = bool(os.getenv("ONEDRIVE_REFRESH_TOKEN"))
            has_access = bool(os.getenv("ONEDRIVE_ACCESS_TOKEN"))
            has_creds = bool(os.getenv("ONEDRIVE_CLIENT_ID"))
            url = _auth_url()
            return {
                "status": "success",
                "operation": "auth",
                "authenticated": has_access or has_refresh,
                "credentials_configured": has_creds or has_access,
                "auth_url": url or None,
                "instructions": (
                    "Visit auth_url in a browser, approve, then capture the code and exchange it for a refresh token. "
                    "Set ONEDRIVE_CLIENT_ID, ONEDRIVE_CLIENT_SECRET, and ONEDRIVE_REFRESH_TOKEN in environment variables."
                    if url and not (has_access or has_refresh) else
                    "Set ONEDRIVE_CLIENT_ID + ONEDRIVE_CLIENT_SECRET + ONEDRIVE_REFRESH_TOKEN in env vars to enable OAuth."
                    if not (has_creds or has_access) else
                    "Credentials are set. Use operation=list to browse files."
                ),
            }

        # ── List files ────────────────────────────────────────────────────────
        if operation == "list":
            limit, folder_id = setting("limit", 20), setting("folder_id", "")
            if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 1000:
                return {"status": "error", "error": "limit must be a whole number from 1 to 1000", "operation": "list"}
            if folder_id != "" and not self._is_id(folder_id):
                return {"status": "error", "error": "folder_id must be the id of a OneDrive folder", "operation": "list"}
            # Graph search query language uses single quotes as the
            # literal delimiter; without escaping, a quote in `query`
            # turns into clause injection. Reject embedded quotes.
            if "'" in query:
                return {"status": "error", "error": "Search query may not contain single quotes", "operation": "list"}
            try:
                access_token, mode = await self._token(setting("access_token"))
            except (RuntimeError, httpx.HTTPError) as e:
                return {
                    "status": "error",
                    "operation": "list",
                    "mode": "unconfigured",
                    "error": str(e), "error_kind": error_kind(e),
                    "auth_url": _auth_url() or None,
                    "instructions": "Set ONEDRIVE_CLIENT_ID, ONEDRIVE_CLIENT_SECRET, and ONEDRIVE_REFRESH_TOKEN environment variables to enable OneDrive access, or give the caller's own access_token.",
                    "files": [],
                }
            try:
                place = f"{_GRAPH_API}/me/drive/" + (f"items/{folder_id}" if folder_id else "root" if not query else "")
                endpoint = f"{place.rstrip('/')}/" + (f"search(q='{quote(query, safe=' ')}')" if query else "children")
                async with httpx.AsyncClient(timeout=20) as client:
                    resp = await client.get(
                        endpoint,
                        headers={"Authorization": f"Bearer {access_token}"},
                        params={
                            "$select": "id,name,size,lastModifiedDateTime,webUrl,file,folder",
                            "$top": limit,
                        },
                    )
                    found = _record(resp)
                rows = found.get("value")
                if not isinstance(rows, list) or not all(isinstance(i, dict) and isinstance(i.get("id"), str) for i in rows):
                    raise BlockUnavailable(_ELSE)  # OneDrive names the list also when it is empty

                items = [
                    {
                        "id": i.get("id"),
                        "name": i.get("name"),
                        "type": "folder" if "folder" in i else str((i.get("file") or {}).get("mimeType") or "file").split("/")[-1],
                        "size_bytes": i.get("size", 0),
                        "modified": (i.get("lastModifiedDateTime") or "")[:10],
                        "url": i.get("webUrl", ""),
                    }
                    for i in rows
                ]
                # One page is read. When OneDrive has more, the answer says so rather than passing it for all.
                return {"status": "success", "operation": "list", "mode": mode, "files": items, "total": len(items),
                        "has_more": bool(found.get("@odata.nextLink"))}
            except Exception as e:
                return {"status": "error", "error": str(e), "error_kind": self._kind(e), "operation": "list"}

        # ── Download file ─────────────────────────────────────────────────────
        if operation == "download":
            item_id = query or setting("file_id")
            if not item_id:
                return {"status": "error", "error": "file_id required for download"}
            if not self._is_id(item_id):
                return {"status": "error", "error": "file_id must be the id of a OneDrive file", "operation": "download"}
            folder_id = setting("folder_id")
            if folder_id is not None and not self._is_id(folder_id):
                return {"status": "error", "error": "folder_id must be the id of a OneDrive folder", "operation": "download"}
            try:
                access_token, mode = await self._token(setting("access_token"))
            except (RuntimeError, httpx.HTTPError) as e:
                return {"status": "error", "error": str(e), "error_kind": error_kind(e), "operation": "download"}
            try:
                headers = {"Authorization": f"Bearer {access_token}"}
                async with httpx.AsyncClient(timeout=30, follow_redirects=True) as client:
                    about = await _item(client, headers, item_id)
                    if "folder" in about:
                        return {"status": "error", "error": f"'{about.get('name') or item_id}' is a folder, not a file: list it and download its files",
                                "error_kind": INPUT, "operation": "download", "is_folder": True}
                    if folder_id is not None and not await _inside(client, headers, about, folder_id):
                        return {"status": "error", "error": "this file is not in the folder that was named, nor in one below it", "error_kind": INPUT, "operation": "download"}
                    resp = await client.get(f"{_GRAPH_API}/me/drive/items/{item_id}/content", headers=headers)
                    resp.raise_for_status()
                wrong = _not_the_file(resp, about)
                if wrong:
                    raise BlockUnavailable(wrong)
                return {
                    "status": "success",
                    "operation": "download",
                    "mode": mode,
                    "file_id": item_id,
                    "name": about.get("name"),
                    "size_bytes": len(resp.content),
                    "content_base64": base64.b64encode(resp.content).decode(),
                }
            except Exception as e:
                return {"status": "error", "error": str(e), "error_kind": self._kind(e), "operation": "download"}

        return {"status": "error", "error": f"Unknown operation: {operation}. Use: auth, list, download"}

    @staticmethod
    async def _token(given: Any) -> tuple[str, str]:
        """(a token to ask with, where it is from): the caller's own, or the one the deployment is set up with.

        A token that was handed over and is empty is a person who is not signed in. Falling back to the deployment's own
        sign-in then would show that person somebody else's files."""
        if given is not None:
            if not isinstance(given, str) or not re.fullmatch(r"[\x21-\x7e]+", given.strip()):
                raise BlockUnavailable("access_token is empty or is no token: sign in first")
            return given.strip(), "caller_token"
        return await _get_access_token(), "deployment_token"

    @staticmethod
    def _is_id(value: Any) -> bool:
        return isinstance(value, str) and bool(re.fullmatch(r"[A-Za-z0-9!_.\-]+", value)) and bool(value.strip("."))

    @staticmethod
    def _kind(exc: Exception) -> str:
        """What OneDrive answered: a sign-in it does not take and a fault of its own are no mistake in the request."""
        if isinstance(exc, httpx.HTTPStatusError):
            code = exc.response.status_code
            return UNAVAILABLE if code in (401, 429) or code >= 500 else INPUT
        return error_kind(exc)
