"""Google Drive Block - real OAuth 2.0 + Drive API (service account or user token)

    block = GoogleDriveBlock()
    await block.process({"operation": "list", "folder_id": "root"})           # every page; "query" searches by name
    await block.process({"operation": "walk", "folder_id": "<id>"})           # the whole tree under a folder
    await block.process({"operation": "download", "file_id": "<id>"})         # base64; shortcuts and Google's own files too
    await block.save("<id>", "plans/a.pdf")                                   # a file of any size, straight to disk

Read only. The files themselves are read by app/core/google_drive_files.py.
"""

import base64
import json
import os
from typing import Any, Dict

from app.core import google_drive_files as drive
from app.core.universal_base import UniversalBlock

_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
_OAUTH_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
_OAUTH_TOKEN_URL = "https://oauth2.googleapis.com/token"


def _load_service_account() -> Dict | None:
    """Service-account credentials for unattended (service-to-service)
    Drive access. GOOGLE_SERVICE_ACCOUNT_JSON is either the JSON credential
    blob itself or a path to it. None when not configured."""
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None
    if not raw.startswith("{"):
        path = raw
        if not os.path.exists(path):
            return None
        raw = open(path, encoding="utf-8").read()
    try:
        sa = json.loads(raw)
    except (ValueError, TypeError) as exc:
        import logging

        logging.getLogger(__name__).warning(
            "GOOGLE_SERVICE_ACCOUNT_JSON is set but not parseable: %s", exc
        )
        return None
    if sa.get("client_email") and sa.get("private_key"):
        return sa
    return None


def _service_account_jwt(sa: Dict) -> str:
    """Mint a JWT bearer assertion signed with the SA private key (RS256)."""
    import base64
    import time

    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    def _b64(blob: bytes) -> str:
        return base64.urlsafe_b64encode(blob).rstrip(b"=").decode()

    header = _b64(json.dumps({"alg": "RS256", "typ": "JWT"}).encode())
    now = int(time.time())
    claims = _b64(
        json.dumps(
            {
                "iss": sa["client_email"],
                "scope": " ".join(_SCOPES),
                "aud": sa.get("token_uri", _OAUTH_TOKEN_URL),
                "iat": now,
                "exp": now + 3600,
            }
        ).encode()
    )
    signing_input = f"{header}.{claims}"
    key = serialization.load_pem_private_key(
        sa["private_key"].encode(), password=None
    )
    signature = key.sign(
        signing_input.encode(), padding.PKCS1v15(), hashes.SHA256()
    )
    return f"{signing_input}.{_b64(signature)}"


async def _service_account_token(sa: Dict) -> str:
    """Exchange the JWT assertion for an access token (jwt-bearer grant)."""
    import httpx

    assertion = _service_account_jwt(sa)
    async with httpx.AsyncClient(timeout=20) as client:
        resp = await client.post(
            sa.get("token_uri", _OAUTH_TOKEN_URL),
            data={
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": assertion,
            },
        )
        if resp.status_code == 200:
            return resp.json()["access_token"]
        raise RuntimeError(
            f"Service-account token exchange failed ({resp.status_code}): "
            f"{resp.text[:500]}"
        )


def _auth_mode() -> str:
    """Which credential path is active: service_account / user_token / none."""
    if _load_service_account():
        return "service_account"
    refresh = all(os.getenv(f"GOOGLE_{name}") for name in ("REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"))
    if refresh or os.getenv("GOOGLE_ACCESS_TOKEN"):
        return "user_token"
    return "unconfigured"


async def _get_access_token() -> str:
    """Refresh an access token, or fall back to GOOGLE_ACCESS_TOKEN.

    Mirrors onedrive._get_access_token so both drive blocks authenticate the
    same way. A long-lived GOOGLE_ACCESS_TOKEN expires in an hour, so a
    deployment that only ever sets that variable stops working silently after
    the first hour; the refresh grant is what makes it keep working.
    """
    import httpx

    service_account = _load_service_account()
    if service_account:
        # Unattended service-to-service access: no user OAuth, no browser.
        return await _service_account_token(service_account)

    refresh_token = os.getenv("GOOGLE_REFRESH_TOKEN")
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")

    if refresh_token and client_id and client_secret:
        async with httpx.AsyncClient(timeout=20) as client:
            resp = await client.post(
                _OAUTH_TOKEN_URL,
                data={
                    "grant_type": "refresh_token",
                    "refresh_token": refresh_token,
                    "client_id": client_id,
                    "client_secret": client_secret,
                },
                headers={"Content-Type": "application/x-www-form-urlencoded"},
            )
            if resp.status_code == 200:
                return resp.json()["access_token"]
            raise RuntimeError(
                f"Token refresh failed ({resp.status_code}): {resp.text[:500]}"
            )

    token = os.getenv("GOOGLE_ACCESS_TOKEN", "")
    if not token:
        raise RuntimeError(
            "No Google credentials: set GOOGLE_REFRESH_TOKEN + GOOGLE_CLIENT_ID "
            "+ GOOGLE_CLIENT_SECRET, or GOOGLE_ACCESS_TOKEN."
        )
    return token


def _reject_quote(value: str, field: str) -> Dict | None:
    """Drive Query Language delimits literals with single quotes.

    ``name contains '<query>'`` with an unescaped quote in <query> closes the
    literal and everything after it is parsed as query syntax -- so a search
    box becomes a way to enumerate files the caller was never shown, e.g.
    ``' or trashed=false or '``. Google offers no parameter binding here, and
    a lone backslash-escape is easy to get subtly wrong, so the block refuses
    the character outright. onedrive.py already does exactly this; google_drive
    did not, which is the whole of the bug.
    """
    if value and "'" in value:
        return {
            "status": "error",
            "error": f"{field} may not contain single quotes",
        }
    return None


def _oauth_url() -> str:
    client_id = os.getenv("GOOGLE_CLIENT_ID", "")
    if not client_id:
        return ""
    redirect = os.getenv("GOOGLE_REDIRECT_URI", "urn:ietf:wg:oauth:2.0:oob")
    scope = " ".join(_SCOPES)
    return (
        f"{_OAUTH_AUTH_URL}?client_id={client_id}"
        f"&redirect_uri={redirect}"
        f"&response_type=code"
        f"&scope={scope}"
        f"&access_type=offline"
    )


class GoogleDriveBlock(UniversalBlock):
    """Google Drive: list, read, download files via OAuth 2.0"""

    name = "google_drive"
    version = "2.0"
    description = "Reads Google Drive: list, search, walk a folder tree, download — set GOOGLE_SERVICE_ACCOUNT_JSON, or GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET + GOOGLE_REFRESH_TOKEN, or GOOGLE_ACCESS_TOKEN"
    layer = 4
    tags = ["integration", "storage", "cloud", "google"]
    requires = []

    ui_schema = {
        "input": {
            "type": "text",
            "accept": ["*/*"],
            "placeholder": "File ID, folder name, or search query...",
            "multiline": False,
        },
        "output": {
            "type": "list",
            "fields": [{"name": "files", "type": "array", "label": "Files"}],
        },
        "quick_actions": [
            {"icon": "️", "label": "Browse Drive", "prompt": "List files from Google Drive"},
            {"icon": "", "label": "Auth", "prompt": "Authenticate with Google Drive"},
        ],
    }

    async def save(self, file_id: str, path: Any, access_token: str = "") -> Dict:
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
        """(a token to ask with, where it is from): the caller's own, or the one the deployment is set up with."""
        if given:
            if not isinstance(given, str):
                raise drive.DriveError("access_token must be text")
            return given, "caller_token"
        try:
            return await _get_access_token(), _auth_mode()
        except Exception as exc:  # noqa: BLE001 - whatever fails here, the caller is not signed in
            raise drive.DriveError(f"Not authenticated: {exc}", error_kind="unavailable", auth_url=_oauth_url() or None) from exc

    @staticmethod
    def _row(f: Dict) -> Dict:
        mime = f.get("mimeType") or ""
        row = {
            "id": f.get("id"),
            "name": f.get("name"),
            "mime_type": mime,
            "is_folder": mime == drive.FOLDER,
            "type": mime.split("/")[-1],
            "size_bytes": int(f.get("size") or 0),
            "modified": (f.get("modifiedTime") or "")[:10],
            "url": f.get("webViewLink") or "",
        }
        if mime == drive.SHORTCUT:
            row["shortcut_to"] = (f.get("shortcutDetails") or {}).get("targetId")
        if "path" in f:
            row["path"] = f["path"]
        return row

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        if input_data is not None and not isinstance(input_data, (str, dict)):
            return {"status": "error", "error": f"The input must be text or a record, not {type(input_data).__name__}"}
        data = input_data if isinstance(input_data, dict) else {"text": input_data or ""}

        def setting(name: str, default: Any = None) -> Any:
            value = data.get(name)
            if value is None:
                value = params.get(name)
            return default if value is None else value

        operation = setting("operation", "list")
        text = data.get("query") or data.get("text") or ""
        if not isinstance(text, str) or (text and not text.strip()):
            return {"status": "error", "operation": operation, "error": "The search text or file id must be text, and not only spaces"}
        text = text.strip()

        # ── Auth status / URL ─────────────────────────────────────────────────
        if operation in ("auth", "status"):
            mode = _auth_mode()
            has_creds = bool(os.getenv("GOOGLE_CLIENT_ID"))
            url = _oauth_url()
            return {
                "status": "success",
                "operation": "auth",
                "authenticated": mode != "unconfigured",
                "credentials_configured": has_creds or mode == "service_account",
                "mode": mode,
                "auth_url": url or None,
                "instructions": (
                    "Signed in. Use operation=list to browse files."
                    if mode != "unconfigured" else
                    "Visit auth_url in a browser, approve, then set GOOGLE_ACCESS_TOKEN env var with the returned token."
                    if url else
                    "Set GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET as env vars to enable OAuth."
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
    async def _list(self, query: str, setting: Any) -> Dict:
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
    async def _walk(self, folder_id: Any, setting: Any) -> Dict:
        folder_id = drive.check_id(folder_id, "folder_id")
        depth = self._whole("max_depth", setting("max_depth", 8), 0)
        limit = self._whole("limit", setting("limit"), 1)
        token, mode = await self._token(setting("access_token"))
        out = await drive.walk_folder(token, folder_id, depth, limit)
        return {"status": "success", "operation": "walk", "mode": mode, "folder_id": folder_id,
                "files": [self._row(f) for f in out["files"]], "total": len(out["files"]),
                "complete": not out["problems"] and not out["has_more"], "problems": out["problems"], "has_more": out["has_more"]}

    # ── Download / read file ──────────────────────────────────────────────────
    async def _download(self, file_id: Any, setting: Any) -> Dict:
        if not file_id:
            return {"status": "error", "operation": "download", "error": "file_id required for download"}
        file_id = drive.check_id(file_id)
        token, _mode = await self._token(setting("access_token"))
        content, about = await drive.read_file(token, file_id)
        return {"status": "success", "operation": "download", **about, "content_base64": base64.b64encode(content).decode()}
