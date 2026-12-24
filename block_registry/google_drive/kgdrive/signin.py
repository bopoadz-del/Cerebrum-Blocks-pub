"""A token to read Google Drive with: of a service account, from a refresh token, or one that was given.

Read from the environment: GOOGLE_SERVICE_ACCOUNT_JSON (the key itself, or the path of its file); or GOOGLE_REFRESH_TOKEN
with GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET; or GOOGLE_ACCESS_TOKEN, which ends after an hour. Needs httpx, and
cryptography for a service account.
"""

from __future__ import annotations

import base64
import json
import os
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import httpx

SCOPES = ("https://www.googleapis.com/auth/drive.readonly",)
AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"  # noqa: S105 - an address


def _account() -> tuple[dict[str, Any] | None, str]:
    """(the service account's key, or why the one that is set cannot be used)."""
    raw = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None, ""
    if not raw.startswith("{"):
        try:
            raw = Path(raw).read_text(encoding="utf-8")
        except (OSError, ValueError):
            return None, "it names a file that is not there or cannot be read"
    try:
        account = json.loads(raw)
    except ValueError:
        return None, "it is no JSON"
    if not isinstance(account, dict) or not account.get("client_email") or not account.get("private_key"):
        return None, "it holds no client_email and private_key"
    return account, ""


def load_service_account() -> dict[str, Any] | None:
    """The service account that is set up and can be used; None without one."""
    return _account()[0]


def fault() -> str:
    """Why the service account that is set cannot be used; "" when it can, or none is set."""
    return _account()[1]


def service_account_jwt(account: dict[str, Any]) -> str:
    """The signed statement (RS256) that Google exchanges for a token."""
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding

    def b64(blob: bytes) -> str:
        return base64.urlsafe_b64encode(blob).rstrip(b"=").decode()

    now = int(time.time())
    claims = {"iss": account["client_email"], "scope": " ".join(SCOPES), "aud": account.get("token_uri", TOKEN_URL), "iat": now, "exp": now + 3600}
    signed = f"{b64(json.dumps({'alg': 'RS256', 'typ': 'JWT'}).encode())}.{b64(json.dumps(claims).encode())}"
    key = serialization.load_pem_private_key(account["private_key"].encode(), password=None)
    return f"{signed}.{b64(key.sign(signed.encode(), padding.PKCS1v15(), hashes.SHA256()))}"


async def _asked(url: str, form: dict[str, str], what: str) -> str:
    async with httpx.AsyncClient(timeout=20) as client:
        response = await client.post(url, data=form)
    if response.status_code != 200:
        said = response.text
        for secret in sorted((form.get(name) or "" for name in ("refresh_token", "client_secret", "assertion")), key=len, reverse=True):
            said = said.replace(secret, "***") if secret else said  # before it is cut: a secret at the cut would show its first part
        raise RuntimeError(f"{what} failed ({response.status_code}): {said[:500]}")
    try:
        token = response.json()["access_token"]
    except (ValueError, KeyError, TypeError):
        token = None
    if not isinstance(token, str) or not token.strip():
        raise RuntimeError(f"{what} failed: what answered holds no token and may not be Google; the network may ask for a sign-in of its own")
    return token.strip()


def auth_mode() -> str:
    """Which sign-in is set up: service_account, user_token or unconfigured."""
    account, wrong = _account()
    if account:
        return "service_account"
    refresh = all(os.getenv(f"GOOGLE_{name}") for name in ("REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"))
    return "user_token" if not wrong and (refresh or os.getenv("GOOGLE_ACCESS_TOKEN")) else "unconfigured"


async def get_access_token() -> str:
    """The deployment's own token. RuntimeError with the reason when there is none.

    A service account that is set and cannot be used is an error: going on with another sign-in would show that one's files.
    """
    account, wrong = _account()
    if wrong:
        raise RuntimeError(f"GOOGLE_SERVICE_ACCOUNT_JSON is set and cannot be used: {wrong}")
    if account:
        return await _asked(account.get("token_uri", TOKEN_URL), {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": service_account_jwt(account)},
                            "Service-account token exchange")
    refresh, client_id, secret = (os.getenv(f"GOOGLE_{name}") for name in ("REFRESH_TOKEN", "CLIENT_ID", "CLIENT_SECRET"))
    if refresh and client_id and secret:
        return await _asked(TOKEN_URL, {"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id, "client_secret": secret}, "Token refresh")
    token = os.getenv("GOOGLE_ACCESS_TOKEN", "").strip()
    if not token:
        raise RuntimeError("No Google credentials: set GOOGLE_SERVICE_ACCOUNT_JSON, or GOOGLE_REFRESH_TOKEN + GOOGLE_CLIENT_ID + GOOGLE_CLIENT_SECRET, or GOOGLE_ACCESS_TOKEN.")
    return token


def oauth_url() -> str:
    """Where a person allows the reading; "" until GOOGLE_CLIENT_ID and GOOGLE_REDIRECT_URI are set: Google sends the
    answer only to an address of the product's own."""
    client_id, redirect = os.getenv("GOOGLE_CLIENT_ID", ""), os.getenv("GOOGLE_REDIRECT_URI", "")
    if not client_id or not redirect:
        return ""
    return f"{AUTH_URL}?" + urlencode({"client_id": client_id, "redirect_uri": redirect, "response_type": "code", "scope": " ".join(SCOPES),
                                       "access_type": "offline", "prompt": "consent"})
