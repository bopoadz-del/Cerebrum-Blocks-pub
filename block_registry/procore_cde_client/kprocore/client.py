"""Reads the documents and the questions (RFIs) of a Procore project. It writes nothing and downloads nothing.

    client = ProcoreReader("https://api.procore.com", token)
    client.list_documents("44")["documents"]           # every page of them
    client.list_mail("44")["mail"]

Set up by PROCORE_BASE_URL, PROCORE_TOKEN and PROCORE_COMPANY_ID, or given to the class. Procore asks for the company's id
with each call, in the header Procore-Company-Id; without the setting none is sent, and what Procore says to that is told. The token goes over https only and to that one
address: an answer that sends it on elsewhere is refused. Without both nothing is asked. The addresses are those of
Procore's REST API, /rest/v1.0/projects/{id}/documents and /rfis; no real account has been read with them here.
Standard library only.
"""

from __future__ import annotations

import json
import logging
import os
import re
from collections.abc import Callable
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .onecall import NotOneCall, one_call

logger = logging.getLogger("kprocore")
#: The kind of a failure that is not the caller's: no account, a service that is down.
UNAVAILABLE = "unavailable"
#: What each action needs beside its name.
NEEDS = {
    "list_documents": ("project_id",), "get_document": ("project_id", "document_id"), "list_mail": ("project_id",),
    "download_document": ("project_id", "document_id"), "post_mail": ("project_id",), "post_rfi": ("project_id",),
}
#: Rows asked for at once. A service may give fewer, so only an empty page is the last one.
PER_PAGE = 100
_MOST_PAGES = 1000
#: Pages in a row that may bring nothing new before the reading ends. A page can repeat the one before it while the next one
#: holds new rows: rows move when a document is added while the list is read.
_NOTHING_NEW = 3


class _NoOtherAddress(HTTPRedirectHandler):
    """The library would send the token on to wherever the answer points."""

    def redirect_request(self, req: Request, fp: Any, code: int, msg: str, headers: Any, newurl: str) -> None:
        raise HTTPError(req.full_url, code, "the address sends its callers elsewhere", headers, fp)


def urlopen(request: Request, timeout: float) -> Any:
    return build_opener(_NoOtherAddress).open(request, timeout=timeout)


def _refused(message: str, **more: Any) -> dict[str, Any]:
    return {"status": "error", "error": message, **more}


def bad_id(name: str, value: Any) -> dict[str, Any] | None:
    """A refusal when the id is missing or no id. It stands in the address, so it holds no other sign."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return _refused(f"{name} is required")
    if isinstance(value, bool) or not isinstance(value, (str, int)) or not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]*", str(value)):
        return _refused(f"{name} must be an id of letters and digits, not {value!r}")
    return None


def _has_id(row: Any) -> bool:
    return isinstance(row, dict) and row.get("id") is not None and str(row["id"]).strip() != ""


def _rest(row: dict[str, Any], *read: str) -> dict[str, Any]:
    """``other``: what Procore said of a row beside the fields that are read, such as that it was deleted; nothing when it
    said no more."""
    other = {k: v for k, v in row.items() if k not in read and v is not None}
    return {"other": other} if other else {}


def _document(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": str(row["id"]),
        "title": row.get("name") or row.get("title") or "",
        "filename": row.get("filename") or row.get("name") or "",
        # 0 is a revision, the first one of many offices
        "revision": "" if row.get("revision") is None else str(row["revision"]),
        # the list holds folders too: Procore's own word for what this is, when it says one
        **({"kind": str(row["document_type"])} if row.get("document_type") else {}),
        **_rest(row, "id", "name", "title", "filename", "revision", "document_type"),
    }


def _mail(row: dict[str, Any]) -> dict[str, Any]:
    return {"id": str(row["id"]), "subject": row.get("subject") or "", "mail_type": row.get("mail_type") or "RFI", "status": row.get("status") or "",
            **_rest(row, "id", "subject", "mail_type", "status")}


class ProcoreReader:
    """``http_get(url, token) -> (status, body)`` can stand in for the network."""

    def __init__(self, base_url: Any = None, token: Any = None, http_get: Callable[[str, str], tuple[int, Any]] | None = None,
                 company_id: Any = None) -> None:
        given = base_url if base_url is not None else os.environ.get("PROCORE_BASE_URL", "")
        self.base_url = given.strip().rstrip("/") if isinstance(given, str) else ""
        secret = token if token is not None else os.environ.get("PROCORE_TOKEN", "")
        self.token = secret.strip() if isinstance(secret, str) else ""  # one read from a file ends in a new line
        self.http_get = http_get
        company = company_id if company_id is not None else os.environ.get("PROCORE_COMPANY_ID", "")
        self.company_id = "" if isinstance(company, bool) or not isinstance(company, (str, int)) else str(company).strip()

    def setup_fault(self) -> dict[str, Any] | None:
        """Why nothing can be asked; None when it can. The token is never in it."""
        if not self.base_url or not self.token:
            return _refused("procore not configured", error_kind=UNAVAILABLE)
        try:
            address = urlsplit(self.base_url)
            fine = address.scheme == "https" and bool(address.hostname) and not address.username and not address.query and not address.fragment
        except ValueError:
            fine = False
        if not fine:
            return _refused("the Procore address must start with https:// and name a server, such as https://api.procore.com: the token is sent to it", error_kind=UNAVAILABLE)
        if not re.fullmatch(r"[\x21-\x7e]+", self.token):
            return _refused("the Procore token holds a sign that no token has", error_kind=UNAVAILABLE)
        if self.company_id and bad_id("company_id", self.company_id):
            return _refused("PROCORE_COMPANY_ID must be the company's id in Procore, of letters and digits", error_kind=UNAVAILABLE)
        return None

    def _request(self, path: str) -> tuple[int, Any]:
        url = self.base_url + path
        if self.http_get is not None:
            return self.http_get(url, self.token)
        request = Request(url, method="GET", headers={
            "Authorization": "Bearer " + self.token, "Accept": "application/json", **({"Procore-Company-Id": self.company_id} if self.company_id else {})})  # noqa: S310 - https only
        try:
            with urlopen(request, timeout=30) as response:
                status, raw = int(response.status), response.read()
        except HTTPError as exc:
            logger.warning("procore refused %s with %s", path, exc.code)
            return int(exc.code), {"error": type(exc).__name__, "said": self._said(exc)}
        except Exception as exc:  # noqa: BLE001 - whatever fails here, the service was not reached
            logger.warning("procore was not reached for %s: %s", path, type(exc).__name__)
            return 0, {"error": type(exc).__name__}
        try:
            return status, json.loads(raw.decode("utf-8"))
        except ValueError:
            return status, None

    def _said(self, answer: HTTPError) -> str:
        """Procore's own words for a refusal, without the token, which is taken out before they are cut."""
        try:
            body = json.loads(answer.read(20_000).decode("utf-8"))
        except (OSError, ValueError, AttributeError):
            return ""
        words = next((body[k] for k in ("message", "error", "errors", "reason") if body.get(k)), "") if isinstance(body, dict) else ""
        words = words if isinstance(words, str) else json.dumps(words, ensure_ascii=False)
        return " ".join(words.replace(self.token, "***").split())[:300]

    def _guard(self, **ids: Any) -> dict[str, Any] | None:
        """Bad ids first: they are wrong whether or not the account is set up."""
        return next((bad for name, value in ids.items() if (bad := bad_id(name, value))), None) or self.setup_fault()

    def _failed(self, action: str, status: int, what: str = "", body: Any = None) -> dict[str, Any]:
        means = what or {
            0: "Procore could not be reached", 401: "the token was refused or has ended", 403: "this account may not read it",
            404: "there is no such project or document, or this account may not see it", 429: "too many requests, try again later",
        }.get(status, "the address sends its callers elsewhere, and the token is not sent on" if 300 <= status < 400 else
              "what answered is no answer of Procore's" if status == 200 else "Procore did not answer as it should")
        kind = {} if status in (403, 404, 422) else {"error_kind": UNAVAILABLE}
        said = body.get("said") if status != 200 and isinstance(body, dict) else ""
        if isinstance(said, str) and said:
            means += f". Procore says: {said}"
        if status == 400 and not self.company_id:
            means += ". Procore asks for the company's id with each call: set PROCORE_COMPANY_ID"
        return _refused(f"procore {action} failed: {means}", http_status=status, **kind)

    def _every_page(self, action: str, path: str) -> tuple[list[dict[str, Any]], list[str], dict[str, Any] | None]:
        """(the rows of every page, what was left out of them, the refusal when one page fails)."""
        rows: list[dict[str, Any]] = []
        without, seen, repeated, still = 0, set(), [], 0
        problems: list[str] = []
        for page in range(1, _MOST_PAGES + 1):
            status, body = self._request(f"{path}?page={page}&per_page={PER_PAGE}")
            found = body.get("data") if isinstance(body, dict) else body
            if status != 200 or not isinstance(found, list) or not all(isinstance(row, dict) for row in found):
                refusal = self._failed(action, status, body=body)
                return [], [], {**refusal, "error": f"{refusal['error']} (page {page}; nothing is given of a list that is not whole)"} if page > 1 else refusal
            fresh = [row for row in found if _has_id(row) and str(row["id"]) not in seen]
            if page > 1 and not found:
                break
            if page > 1 and not fresh:
                repeated.append(page)
                still += 1
                if still < _NOTHING_NEW:
                    continue
                # A service that gives the same page whatever page is asked for has given all of a list that is shorter than a page.
                if len(found) >= PER_PAGE or {str(row.get("id")) for row in found if _has_id(row)} != seen:
                    problems.append(f"pages {repeated[-still]} to {page} brought nothing new and no page was empty, so the reading ended there: there may be more")
                repeated = repeated[:-still]
                break
            still = 0
            without += sum(not _has_id(row) for row in found)
            seen.update(str(row["id"]) for row in fresh)
            rows += fresh
            if not found:
                break
        else:
            return [], [], self._failed(action, 200, f"the list did not end after {_MOST_PAGES} pages")
        if without and not rows:
            return [], [], self._failed(action, 200, "no row it answered has an id")
        if repeated:
            problems.append(f"page {', '.join(map(str, repeated))} only repeated rows that were given already: one may have moved between the pages and be missing, so read the list again")
        return rows, [*problems, *([f"{without} row(s) without an id were left out"] if without else [])], None

    def _list(self, action: str, project_id: Any, tail: str, name: str, shape: Callable[[dict[str, Any]], dict[str, Any]]) -> dict[str, Any]:
        denied = self._guard(project_id=project_id)
        if denied:
            return denied
        path = f"/rest/v1.0/projects/{project_id}/{tail}"
        rows, problems, refusal = self._every_page(action, path)
        return refusal or {"status": "ok", name: [shape(row) for row in rows], "total": len(rows), "problems": problems, "path": path}

    def list_documents(self, project_id: Any) -> dict[str, Any]:
        return self._list("list_documents", project_id, "documents", "documents", _document)

    def list_mail(self, project_id: Any) -> dict[str, Any]:
        return self._list("list_mail", project_id, "rfis", "mail", _mail)

    def get_document(self, project_id: Any, document_id: Any) -> dict[str, Any]:
        denied = self._guard(project_id=project_id, document_id=document_id)
        if denied:
            return denied
        path = f"/rest/v1.0/projects/{project_id}/documents/{document_id}"
        status, body = self._request(path)
        if status != 200 or not _has_id(body):
            return self._failed("get_document", status, "the document it answered has no id" if status == 200 and isinstance(body, dict) else "", body)
        return {"status": "ok", "document": {**_document(body), "path": path}}

    def download_document(self, project_id: Any, document_id: Any) -> dict[str, Any]:
        return self._guard(project_id=project_id, document_id=document_id) or _refused(
            "procore download not implemented", project_id=project_id, document_id=document_id)

    def post_mail(self, project_id: Any, draft: Any = None) -> dict[str, Any]:
        return _refused("read-only; post not implemented", project_id=project_id)

    def ask(self, inside: Any, beside: Any = None) -> dict[str, Any]:
        """One call by the name of its ``action``. ``inside`` is the input, which may be what a request sent; ``beside`` is what
        the product says. Where the two differ the call is refused, and so is a field its action does not take."""
        try:
            data = one_call(inside, beside)
        except NotOneCall as exc:
            return _refused(str(exc))
        action = data.pop("action", None)
        if not isinstance(action, str) or action not in NEEDS:
            return _refused(f"{'action is required' if not action else f'Unknown action: {action}'}. Use: {', '.join(NEEDS)}")
        given = {name: data.get(name) for name in NEEDS[action]}
        bad = next((refusal for name, value in given.items() if (refusal := bad_id(name, value))), None)
        strange = sorted(str(k)[:60] for k in data if k not in NEEDS[action])
        if not bad and strange and not action.startswith("post_"):  # those refuse whatever they are given
            return _refused(f"{action} does not take {', '.join(strange)}; it takes {', '.join(NEEDS[action])}")
        return bad or getattr(self, "post_mail" if action == "post_rfi" else action)(**{k: str(v) for k, v in given.items()})
