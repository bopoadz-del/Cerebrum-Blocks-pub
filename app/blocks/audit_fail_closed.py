"""Fail-Closed Audit Middleware + Principal Auth â€” ported from
<private-repo> ``api/audit_middleware.py`` + ``api/auth.py``.

Ported exactly:
- Principal resolution from a verified bearer token only
  (hmac.compare_digest against configured operator/reviewer tokens).
  Client-supplied x-actor / x-role headers are NEVER read.
- The pure-ASGI AuditMiddleware: the public paths are the product's, exact
  (config ``public_paths`` or AUDIT_PUBLIC_PATHS, comma-separated), and none
  is public unless the product names it; a read of one bypasses audit, and a
  POST/PUT/PATCH/DELETE is recorded wherever it goes. Authenticated mutating
  responses are HELD until the audit row is
  persisted; a persist failure on an otherwise-2xx mutating response is
  surfaced as 503 instead of a silent success (fail_closed).
- persist_audit_event: the ledger is kept in a file under DATA_DIR
  (app.core.kept), in memory only where the program names no place. The
  persist callable is injectable, sync or async; it raises rather than
  returning.
- Unconfigured tokens refuse authentication (donor's
  AuthTokensNotConfigured contract); missing / unknown bearer tokens
  refuse with the donor's 401/403 semantics.
"""
from __future__ import annotations

import hmac
import inspect
import json
import os
import time
from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, List, Optional

from app.core.kept import kept
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "audit_fail_closed", "status": status, "result": result, "error": error, "detail": detail}


ANONYMOUS_ACTOR = "anonymous"
ANONYMOUS_ROLE = "unknown"


@dataclass(frozen=True)
class Principal:
    actor: str
    role: str


ANONYMOUS = Principal(actor=ANONYMOUS_ACTOR, role=ANONYMOUS_ROLE)


def _token_eq(provided: str, expected: str) -> bool:
    if not expected:
        return False
    return hmac.compare_digest(provided.encode("utf-8"), expected.encode("utf-8"))


def principal_from_token(token: Optional[str], operator_token: str, reviewer_token: str) -> Optional[Principal]:
    """Resolve a bearer token to a Principal. None if missing, unknown, or tokens unset."""
    if not operator_token or not reviewer_token or not token:
        return None
    token = token.strip()
    if _token_eq(token, operator_token.strip()):
        return Principal("operator", "operator")
    if _token_eq(token, reviewer_token.strip()):
        return Principal("reviewer", "reviewer")
    return None


def principal_from_authorization(authorization: Optional[str], operator_token: str, reviewer_token: str) -> Principal:
    """Same resolution as HTTPBearer auth. Never reads x-actor / x-role headers."""
    if not authorization:
        return ANONYMOUS
    scheme, sep, token = authorization.partition(" ")
    if not sep or scheme.lower() != "bearer":
        return ANONYMOUS
    return principal_from_token(token.strip(), operator_token, reviewer_token) or ANONYMOUS


MUTATING_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
AUDIT_FAIL_DETAIL = "audit persistence failed"


def public_paths(given: Any) -> FrozenSet[str]:
    """The product's public paths, exact: a list, or one text of paths split by commas."""
    if isinstance(given, str):
        given = given.split(",")
    return frozenset(str(path).strip() for path in (given or ()) if str(path).strip())


def skips_audit(method: str, path: str, public: Iterable[str]) -> bool:
    """Only a read of a path the product named public goes unrecorded; a change is recorded wherever it goes."""
    return method.upper() not in MUTATING_METHODS and path in frozenset(public)


def _header_map(scope: Dict[str, Any]) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for key, value in scope.get("headers") or []:
        name = key.decode("latin-1").lower()
        if name not in out:
            out[name] = value.decode("latin-1")
    return out


class AuditMiddleware:
    def __init__(self, app, *, persist: Callable[..., None], resolve: Callable[[Optional[str]], Principal], public: Iterable[str] = ()):
        self.app = app
        self._persist = persist
        self._resolve = resolve
        self._public = public_paths(list(public))

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""
        method = scope.get("method") or ""
        if skips_audit(method, path, self._public):
            await self.app(scope, receive, send)
            return

        headers = _header_map(scope)
        principal = self._resolve(headers.get("authorization"))
        actor = principal.actor
        role = principal.role
        authenticated = role != ANONYMOUS_ROLE
        hold = authenticated and method.upper() in MUTATING_METHODS

        status_code = 500
        start_message: Optional[Dict[str, Any]] = None
        body_messages: List[Dict[str, Any]] = []

        async def send_wrapper(message: Dict[str, Any]) -> None:
            nonlocal status_code, start_message
            if message["type"] == "http.response.start":
                status_code = int(message["status"])
                if hold:
                    start_message = message
                    return
            elif hold and message["type"] == "http.response.body":
                body_messages.append(message)
                return
            await send(message)

        await self.app(scope, receive, send_wrapper)

        persist_ok = True
        try:
            written = self._persist(
                actor=actor,
                role=role,
                method=method,
                path=path,
                status_code=status_code,
            )
            if inspect.isawaitable(written):
                await written
        except Exception as exc:  # noqa: BLE001 - the donor logs and fails closed
            persist_ok = False
            self._persist_error = str(exc)

        if not hold:
            return

        fail_closed = persist_ok is False and 200 <= status_code < 400
        if fail_closed:
            body = json.dumps({"detail": AUDIT_FAIL_DETAIL}).encode("utf-8")
            await send(
                {
                    "type": "http.response.start",
                    "status": 503,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode("ascii")),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return

        if start_message is not None:
            await send(start_message)
            for message in body_messages:
                await send(message)
            if not body_messages:
                await send({"type": "http.response.body", "body": b""})


class AuditFailClosedBlock(UniversalBlock):
    """Fail-closed audit middleware + principal auth ported from <private-repo>."""

    name = "audit_fail_closed"
    version = "1.0.0"
    description = (
        "Fail-closed ASGI audit middleware + principal auth ported from "
        "<private-repo> api/audit_middleware.py + api/auth.py (real): "
        "actor attribution comes only from a verified bearer token "
        "(hmac.compare_digest), never from client x-actor/x-role headers; "
        "authenticated mutating responses are held until the audit row "
        "persists and a persist failure surfaces 503 instead of a silent "
        "2xx. The ledger is kept under DATA_DIR. 'record' writes the actor it "
        "is given: the product says it beside the input. The two tokens are "
        "the product's (config, or AUDIT_OPERATOR_TOKEN and "
        "AUDIT_REVIEWER_TOKEN); without them authentication is refused. No path "
        "is public unless the product names it, exactly (public_paths, or "
        "AUDIT_PUBLIC_PATHS); only a read of one goes unrecorded, and a "
        "POST/PUT/PATCH/DELETE is recorded wherever it goes."
    )
    keeps = ("_ledger",)
    one_call = True
    layer = 1
    tags = ["security", "audit", "asgi", "middleware", "fail-closed", "hotelops"]
    requires = []

    default_config = {"operator_token": "", "reviewer_token": "", "public_paths": []}

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "principal", "authorization": "Bearer op-token"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block=hal_block, config=config)
        self._ledger: List[Dict[str, Any]] = []

    def _operator_token(self) -> str:
        return str(self.config.get("operator_token") or os.getenv("AUDIT_OPERATOR_TOKEN") or "")

    def _reviewer_token(self) -> str:
        return str(self.config.get("reviewer_token") or os.getenv("AUDIT_REVIEWER_TOKEN") or "")

    def _public_paths(self) -> FrozenSet[str]:
        return public_paths(self.config.get("public_paths") or os.getenv("AUDIT_PUBLIC_PATHS") or ())

    def tokens_configured(self) -> bool:
        return bool(self._operator_token().strip()) and bool(self._reviewer_token().strip())

    def _resolve(self, authorization: Optional[str]) -> Principal:
        return principal_from_authorization(authorization, self._operator_token(), self._reviewer_token())

    def _persist(self, *, actor: str, role: str, method: str, path: str, status_code: int, detail: str = "") -> None:
        row = {
            "id": len(self._ledger) + 1,
            "ts": time.time(),
            "actor": actor,
            "role": role,
            "method": method,
            "path": path,
            "status_code": status_code,
            "detail": detail,
        }
        self._ledger.append(row)

    async def _persist_kept(self, **row) -> None:
        async with kept(self):
            self._persist(**row)

    def make_middleware(self, app, *, persist: Optional[Callable[..., None]] = None, resolve: Optional[Callable[[Optional[str]], Principal]] = None):
        return AuditMiddleware(
            app,
            persist=persist or self._persist_kept,
            resolve=resolve or self._resolve,
            public=self._public_paths(),
        )

    @only_what_is_said(beside=True)
    async def process(self, input_data, params=None):
        payload = {**(params or {}), **input_data}
        action = str(payload.get("action", "principal")).lower()
        try:
            if action == "principal":
                principal = self._resolve(payload.get("authorization"))
                return _envelope("ok", {"actor": principal.actor, "role": principal.role})
            if action == "require_principal":
                if not self.tokens_configured():
                    return _envelope("refused", error="auth_tokens_not_configured", detail={"message": "auth tokens are not configured"})
                authorization = payload.get("authorization")
                if not authorization:
                    return _envelope("refused", error="missing_bearer_token", detail={"message": "missing bearer token"})
                principal = self._resolve(authorization)
                if principal.role == ANONYMOUS_ROLE:
                    return _envelope("refused", error="unknown_token", detail={"message": "unknown token"})
                return _envelope("ok", {"actor": principal.actor, "role": principal.role})
            if action == "require_operator":
                principal = self._resolve(payload.get("authorization"))
                if principal.role != "operator":
                    return _envelope("refused", error="operator_role_required", detail={"message": "operator role required"})
                return _envelope("ok", {"actor": principal.actor, "role": principal.role})
            if action == "record":
                missing = [name for name in ("path", "status_code") if payload.get(name) is None]
                if missing:
                    return _envelope("refused", error=f"an audit row needs {', '.join(missing)}", detail={"action": action})
                self._persist(
                    actor=str(payload.get("actor") or ANONYMOUS_ACTOR),
                    role=str(payload.get("role") or ANONYMOUS_ROLE),
                    method=str(payload.get("method") or ""),
                    path=str(payload.get("path") or ""),
                    status_code=int(payload.get("status_code") or 0),
                    detail=str(payload.get("detail") or ""),
                )
                return _envelope("ok", {"recorded": len(self._ledger)})
            if action == "ledger":
                return _envelope("ok", {"rows": list(self._ledger)})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["principal", "require_principal", "require_operator", "record", "ledger"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            if action == "record":
                return _envelope("failed", error=str(exc), detail={"action": action})
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        """The block's own envelope."""
        answer = (await super().execute(input_data, params))["result"]
        if "block_id" not in answer:
            return _envelope("error", error=answer["error"])
        note, said = answer.get("kept"), answer["result"]
        if note and isinstance(said, dict) and "recorded" in said:  # a row was written, and only to memory
            answer["result"] = {**said, "kept": note}
        return answer
