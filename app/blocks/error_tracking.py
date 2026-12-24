"""Error tracking: what a program answers when something failed, and the record of it.

``capture_exception`` takes an error with its request and gives the program its answer to the caller: a known error (bad input,
a record that is there already, a record that is not there, a sign-in that is wrong or over) with its HTTP status, a code and
plain words; any other as status 500 and "Internal server error", with nothing of its inside. The error itself, with its
traceback, the request's id, time, method, route and user, goes into the record. The same error is one issue, with its count and
the first and last time it was seen.

Secrets are taken out before anything is kept: fields that are named like one, at any depth, and in texts what stands after such
a name, behind "Bearer", in a web address before the @ or in its query. That is a sieve, not a proof: a secret that stands in a
text without any such sign is not known as one.

An alert is due when one issue comes ``alert_threshold`` times in a minute; the product sets the number, and without it none is
due. It goes through the block ``notification`` to the product's ``alert_channel`` and ``alert_to``. It is called sent only when
notification says so, and a failed one is tried again with the next event of the issue; one that was sent is not repeated within
the minute.

Records are kept in a file under DATA_DIR (or ``store_path``), apart per ``tenant_id``.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import sys
import traceback
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Tuple

from app.core.http_errors import error_kind
from app.core.kept import kept
from app.core.one_call import NotOneCall
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock

logger = logging.getLogger(__name__)
Record = Dict[str, Any]
#: What a caller is told of an error that is known: HTTP status, code, words.
VALIDATION = (400, "VALIDATION_ERROR", "Validation error")
INVALID_DATA = (400, "VALIDATION_ERROR", "Invalid data")
DUPLICATE = (409, "DUPLICATE_ERROR", "Duplicate entry")
FOREIGN_KEY = (400, "FOREIGN_KEY_ERROR", "Foreign key constraint failed")
NOT_FOUND = (404, "NOT_FOUND", "Record not found")
INVALID_TOKEN = (401, "INVALID_TOKEN", "Invalid token")
TOKEN_EXPIRED = (401, "TOKEN_EXPIRED", "Token expired")
UNAUTHORIZED = (401, "UNAUTHORIZED", "Unauthorized")
DATABASE = (500, "DATABASE_ERROR", "Database error")
UNKNOWN = (500, "INTERNAL_ERROR", "Internal server error")
#: By the error's own code: a mapper's, a database's SQLSTATE, SQLite's.
BY_CODE = {
    "P2002": DUPLICATE, "23505": DUPLICATE, "SQLITE_CONSTRAINT_UNIQUE": DUPLICATE, "SQLITE_CONSTRAINT_PRIMARYKEY": DUPLICATE,
    "P2003": FOREIGN_KEY, "23503": FOREIGN_KEY, "SQLITE_CONSTRAINT_FOREIGNKEY": FOREIGN_KEY, "P2025": NOT_FOUND,
}
#: By the name of its type, or of a type it is a kind of. The first that fits counts.
BY_TYPE = {
    "ZodError": VALIDATION, "ValidationError": VALIDATION, "RequestValidationError": VALIDATION,
    "PrismaClientValidationError": INVALID_DATA, "NoResultFound": NOT_FOUND, "ObjectDoesNotExist": NOT_FOUND,
    "TokenExpiredError": TOKEN_EXPIRED, "ExpiredSignatureError": TOKEN_EXPIRED,
    "JsonWebTokenError": INVALID_TOKEN, "InvalidTokenError": INVALID_TOKEN, "UnauthorizedError": UNAUTHORIZED,
    "PrismaClientKnownRequestError": DATABASE, "DatabaseError": DATABASE, "DBAPIError": DATABASE,
}
LEVELS = ("debug", "info", "warning", "error")
PERIODS = {"1h": 1, "24h": 24, "7d": 168}
MOST_EVENTS = 10_000
MOST_TEXT = 20_000
LEFT_OUT = "(left out)"
IN_MEMORY = "in memory only: gone when this program ends or the block is made anew; name a file with store_path or DATA_DIR"

_WORD = (r"(?:pass(?:word|wd|phrase|code)?|pwd|secret|token|api[-_ ]?key|private[-_ ]?key|access[-_ ]?key|credential|auth|authorization|cookie|"
         r"credit[-_ ]?card|card[-_ ]?number|cvv|cvc|session[-_ ]?id|signature)s?")
_SECRET_NAME = re.compile(rf"(?:^|[^a-z]){_WORD}(?:$|[^a-z])", re.IGNORECASE)
_ENDS_AS_SECRET = re.compile(rf"(?:^|[^a-z]){_WORD}\d*$", re.IGNORECASE)
_IN_TEXT = (
    (re.compile(r"(?im)\b((?:proxy-)?authorization|(?:set-)?cookie)([\"']?\s*[:=]\s*).+$"), rf"\1\2{LEFT_OUT}"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{8,}"), rf"\1 {LEFT_OUT}"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{5,}\.[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]*)?"), LEFT_OUT),
    (re.compile(r"(\w+://)[^/\s@'\"]+@"), rf"\1{LEFT_OUT}@"),
    (re.compile(r"(\binput_value=).*?(?=, input_type=|\]|$)", re.MULTILINE), rf"\1{LEFT_OUT}"),  # a validator repeats what was sent
    (re.compile(r"\b(?:sk|pk|rk|ak|ghp|gho|xox[abp])[-_][A-Za-z0-9_-]{12,}"), LEFT_OUT),
)
#: A name with its = or :, and the value that stands there.
_NAMED = re.compile(r"((?:\b(?:api|private|access|credit|card) )?[\w-]+)\\*[\"']?\s*[=:]\s*", re.IGNORECASE)
_VALUE = re.compile(r"\\+([\"']).*?\\+\1|\"(?:\\.|[^\"\\])*\"|'(?:\\.|[^'\\])*'|[^\s,;&}\])\"']+")


def _apart(name: Any) -> str:
    """``userPassword`` and ``X-Auth-Token`` in their words."""
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])", " ", str(name)).replace("-", " ").replace("_", " ")


def _named_like_a_secret(name: Any) -> bool:
    return bool(_SECRET_NAME.search(_apart(name)))


def _named_values_left_out(text: str) -> str:
    out, at = [], 0
    for found in _NAMED.finditer(text):
        value = _VALUE.match(text, found.end()) if found.start() >= at and _ENDS_AS_SECRET.search(_apart(found[1])) else None
        if value and not text.startswith(LEFT_OUT, found.end()):
            out.append(text[at:found.end()] + LEFT_OUT)
            at = value.end()
    return "".join(out) + text[at:]


def without_secrets(value: Any, depth: int = 0) -> Any:
    """Plain values for the record, less every secret that shows itself as one."""
    if depth > 12:
        return "(deeper than is kept)"
    if isinstance(value, dict):
        return {str(k): LEFT_OUT if _named_like_a_secret(k) and v is not None and not isinstance(v, bool) else without_secrets(v, depth + 1)
                for k, v in value.items()}
    if isinstance(value, (list, tuple, set, frozenset)):
        return [without_secrets(v, depth + 1) for v in value]
    if value is None or isinstance(value, (bool, int, float)):
        return value
    text = value if isinstance(value, str) else str(value)
    for pattern, instead in _IN_TEXT:
        text = pattern.sub(instead, text)
    text = _named_values_left_out(text)
    return text if len(text) <= MOST_TEXT else f"{text[:MOST_TEXT]} (cut; it had {len(text)} characters)"


def _route(value: Any) -> Optional[str]:
    """The path of the request. Its query is not kept: that is where keys are sent."""
    return None if value is None else without_secrets(str(value).split("?", 1)[0])


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _code_of(error: BaseException) -> Optional[str]:
    """The error's own code, its driver's where a mapper stands around it."""
    around = (error, getattr(error, "orig", None), error.__cause__)
    codes = (getattr(one, name, None) for name in ("sqlstate", "pgcode", "sqlite_errorname", "code") for one in around)
    return next((code for code in codes if isinstance(code, str) and code), None)


def _details_of(error: BaseException) -> List[Record]:
    """Which fields were wrong, of a validator that lists them. The value that was sent is not repeated."""
    try:
        listed = getattr(error, "errors", None)
        listed = listed() if callable(listed) else listed
    except Exception as exc:  # noqa: BLE001 - an error that cannot tell its fields is still answered and recorded
        logger.warning("the fields of a %s cannot be listed: %s", type(error).__name__, type(exc).__name__)
        listed = None
    rows = [each for each in listed if isinstance(each, dict)] if isinstance(listed, (list, tuple)) else []
    return [{"path": ".".join(str(p) for p in each.get("loc", each.get("path", ()))), "message": str(each.get("msg", each.get("message", "")))} for each in rows]


class _Seen:
    """The records. Their file is held only while they are read or written, never while an alert is on its way."""

    name = "error_tracking"
    keeps = ("events", "issues")

    def __init__(self, config: Any):
        self.config = config
        self.events: List[Record] = []
        self.issues: Dict[str, Record] = {}


class ErrorTrackingBlock(UniversalBlock):
    """The answer to an error, its record, and the same error counted as one issue."""

    name = "error_tracking"
    version = "2.0.0"
    description = (
        "Answers an error as a program should: a known one (validation, duplicate, foreign key, not found, token, sign-in) with its HTTP status, code and words, "
        "any other as 500 without its inside. Records it with request id, time, method, route, user and traceback, with fields and texts that show themselves "
        "as secrets left out (one without such a sign is not recognised), and counts the same error as one issue with first and last time. Says when alert_threshold errors of one issue came within a "
        "minute (no threshold, no alert) and tells the product's alert_channel through the notification block. Kept in a file under DATA_DIR, apart per "
        f"tenant_id: the last {MOST_EVENTS:,} events, and only those of the last retention_days where the product sets it; the count of an issue stays."
    )
    requires = ["notification"]
    layer = 1  # Security/Observability
    tags = ["observability", "debugging", "devops", "error_tracking"]
    author = "Cerebrum Team"

    default_config: Dict[str, Any] = {
        "alert_threshold": None,
        "retention_days": None,
        "alert_channel": None,
        "alert_to": None,
        # Errors of the product's own: {"OutOfStock": {"status": 409, "code": "OUT_OF_STOCK", "error": "Out of stock"}}, by type or by code.
        "known_errors": None,
        # Process-global: opt in to capture uncaught exceptions via sys.excepthook.
        "install_excepthook": False,
    }
    call_config_keys = ("alert_threshold", "retention_days", "alert_channel", "alert_to", "known_errors")
    one_call = True
    ACTIONS = ("capture_exception", "capture_message", "get_issue", "get_issues", "resolve_issue", "get_stats")

    ui_schema = {
        "input": {"type": "json", "multiline": True, "placeholder": (
            '{"action": "capture_exception", "exception": "disk is full", "exc_type": "OSError", "request_id": "r-1", "method": "POST", "route": "/orders", "user_id": "u-7"}')},
        "output": {"type": "json", "fields": []},
        "quick_actions": [],
        "input_fields": [
            {"name": "exception", "type": "string", "label": "The error itself (in the program) or its text", "required_for": ["capture_exception"]},
            {"name": "exc_type", "type": "string", "label": "The name of its type, where only its text is given", "actions": ["capture_exception"]},
            {"name": "exc_code", "type": "string", "label": "Its own code, as a database's 23505", "actions": ["capture_exception"]},
            {"name": "traceback", "type": "string", "label": "Where it came from; goes in the record, never in the answer to the caller", "actions": ["capture_exception"]},
            {"name": "details", "type": "array", "label": "Of a validation error: rows of path and message", "actions": ["capture_exception"]},
            {"name": "fields", "type": "array", "label": "Of a duplicate: the names of the fields that are there already, for the answer", "actions": ["capture_exception"]},
            {"name": "message", "type": "string", "label": "A line for the log that is no error of the program", "required_for": ["capture_message"]},
            {"name": "level", "type": "string", "label": "How the line is marked; info where nothing is said", "options": list(LEVELS), "actions": ["capture_message"]},
            {"name": "request_id", "type": "string", "label": "The request it happened in"},
            {"name": "method", "type": "string", "label": "The method of the request"},
            {"name": "route", "type": "string", "label": "Its path; what stands behind a question mark is not kept"},
            {"name": "user_id", "type": "string", "label": "Who asked; for resolve_issue, who settled it"},
            {"name": "tenant_id", "type": "string", "label": "The customer; records of one are never shown to another"},
            {"name": "context", "type": "json", "label": "More for the record; secrets are left out"},
            {"name": "issue_id", "type": "string", "label": "Which issue", "required_for": ["get_issue", "resolve_issue"]},
            {"name": "status", "type": "string", "label": "Only issues that are open, or resolved", "options": ["open", "resolved", "all"], "actions": ["get_issues"]},
            {"name": "search", "type": "string", "label": "Only issues with this text in their title", "actions": ["get_issues"]},
            {"name": "limit", "type": "number", "label": "How many issues are shown, the last seen first; 20 where nothing is said", "actions": ["get_issues"]},
            {"name": "period", "type": "string", "label": "How far back is counted; 24h where nothing is said", "options": list(PERIODS), "actions": ["get_stats"]},
            {"name": "alert_threshold", "type": "number", "label": "Errors of one issue in a minute that make an alert due; without it none is"},
            {"name": "retention_days", "type": "number", "label": "Events older than this are taken out; without it only the number of events is limited"},
            {"name": "alert_channel", "type": "string", "label": "The notification channel an alert goes by; the product's to say"},
            {"name": "alert_to", "type": "string", "label": "The address an alert goes to; the product's to say"},
            {"name": "known_errors", "type": "json", "label": "The product's own errors, by type or code: status, code and error, the words for the caller"},
        ],
    }

    def __init__(self, hal_block: Any = None, config: Optional[Dict[str, Any]] = None):
        super().__init__(hal_block, config)
        self._seen = _Seen(self.config)
        self.excepthook_installed = False

    @property
    def events(self) -> List[Record]:
        return self._seen.events

    @property
    def issues(self) -> Dict[str, Record]:
        return self._seen.issues

    def _one_call(self, input_data: Any, params: Any) -> Tuple[Any, Any]:
        """The settings are the product's: a request does not say when somebody is told, whom, and what is thrown away."""
        if isinstance(input_data, dict):
            for name in self.default_config:
                if input_data.get(name) is not None and not (isinstance(params, dict) and params.get(name) is not None):
                    raise NotOneCall(f"{name} is the product's to say, beside the input or in its settings")
        return super()._one_call(input_data, params)

    async def _legacy_initialize(self) -> bool:
        """Put the hook for uncaught errors in, where the product asks for it."""
        if self.config.get("install_excepthook"):
            self._install_excepthook()
        self.initialized = True
        return True

    @only_what_is_said
    async def process(self, input_data: Any, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        said = input_data
        action = said.get("action")
        does = {"capture_exception": self._capture_exception, "capture_message": self._capture_message, "get_issue": self._get_issue,
                "get_issues": self._get_issues, "resolve_issue": self._resolve_issue, "get_stats": self._get_stats}.get(action)
        if does is None:
            return {"status": "error", "error": f"Unknown action: {str(action)[:40]}", "available": list(self.ACTIONS)}
        try:
            return await does({**said, "tenant_id": str(said.get("tenant_id") or "").strip()})
        except ValueError as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc), "action": action}

    # -- the answer to an error ----------------------------------------------

    def _known(self, names: List[str], code: Optional[str]) -> Tuple[int, str, str]:
        """What a caller is told, by the product's own list first, then by the error's code, then by its type."""
        listed = self.config.get("known_errors") or {}
        if not isinstance(listed, dict):
            raise ValueError("known_errors must be an object: by type or code of the error its status, code and error")
        for key in (code, *names):
            own = listed.get(key) if key else None
            if own is not None:
                status = own.get("status") if isinstance(own, dict) else None
                if isinstance(status, bool) or not isinstance(status, int) or not 400 <= status <= 599 or not own.get("error"):
                    raise ValueError(f"known_errors: {key} needs status, a number from 400 to 599, and error, the words for the caller")
                return status, str(own.get("code") or key), str(own["error"])
        if code in BY_CODE:
            return BY_CODE[code]
        return next((BY_TYPE[name] for name in names if name in BY_TYPE), UNKNOWN)

    async def _capture_exception(self, said: Dict[str, Any]) -> Dict[str, Any]:
        error = said.get("exception")
        code, details, trace = said.get("exc_code"), said.get("details"), said.get("traceback")
        if isinstance(error, BaseException):
            names = [cls.__name__ for cls in type(error).__mro__ if cls not in (BaseException, Exception, object)] or [type(error).__name__]
            code = code or _code_of(error)
            details = details or _details_of(error)
            trace = trace or "".join(traceback.format_exception(type(error), error, error.__traceback__))
        elif error is None and not said.get("exc_type"):
            raise ValueError("exception required: the error itself or its text")
        else:
            names = [str(said.get("exc_type") or "Unknown")]
        text = "" if error is None else str(error)
        code = None if code is None else str(code)
        status, told_code, words = self._known(names, code)
        answer: Record = {"error": words, "code": told_code}
        if (status, told_code, words) == DUPLICATE and said.get("fields"):
            answer["message"] = f"A record with this {', '.join(map(str, said['fields'])) if isinstance(said['fields'], list) else said['fields']} already exists"
        if status == 400 and told_code == "VALIDATION_ERROR" and isinstance(details, list) and details:
            answer["details"] = [{"path": str(d.get("path", "")), "message": without_secrets(str(d.get("message", "")))} for d in details if isinstance(d, dict)]
        if said.get("request_id") is not None:
            answer["request_id"] = str(said["request_id"])[:200]

        event = {
            **self._event(said, "exception"), "status_code": status,
            "exception": {"type": names[0], "message": without_secrets(text), **({"code": code} if code else {}), "traceback": without_secrets(trace)},
        }
        fingerprint = self._fingerprint(said["tenant_id"], names[0], event["exception"]["message"], event["exception"]["traceback"])
        event["issue_id"] = f"issue_{fingerprint[:16]}"
        async with kept(self._seen) as in_a_file:
            is_new = event["issue_id"] not in self.issues
            issue = self.issues.setdefault(event["issue_id"], {
                "issue_id": event["issue_id"], "tenant_id": said["tenant_id"], "title": f"{names[0]}: {event['exception']['message'][:80]}",
                "type": names[0], "status_code": status, "first_seen": event["timestamp"], "event_count": 0, "status": "open",
            })
            issue["event_count"] += 1
            issue["last_seen"] = event["timestamp"]
            came_back = issue["status"] == "resolved"
            if came_back:
                issue.update(status="open", came_back_at=event["timestamp"])
            self._keep(event)
            due = self._is_due(issue)
            tell = due and max(issue.get("alerting", ""), issue.get("alerted_at", "")) <= (_now() - timedelta(minutes=1)).isoformat()
            if tell:
                issue["alerting"] = event["timestamp"]
        sent, why = False, "it was told within the last minute, or is being told"
        if tell:
            sent, why = await self._tell(event["issue_id"], issue)
        return {
            "status": "success", "http_status": status, "answer": answer, "event_id": event["event_id"], "issue_id": event["issue_id"], "new_issue": is_new,
            **({"came_back": True} if came_back else {}), "alert_due": due, "alert_sent": sent,
            **({"note": f"an alert is due and was not sent now: {why}"} if due and not sent else {}),
            "kept": "in a file" if in_a_file else IN_MEMORY,
        }

    # -- the record ----------------------------------------------------------

    @staticmethod
    def _event(said: Dict[str, Any], kind: str) -> Record:
        user = said.get("user_id") if said.get("user_id") is not None else said.get("user")
        if isinstance(user, dict):  # who it was, not all that is known of the person
            user = user.get("id")
        found = {"request_id": said.get("request_id"), "method": said.get("method"), "user_id": user}
        return {
            "event_id": uuid.uuid4().hex, "tenant_id": said["tenant_id"], "timestamp": _now().isoformat(), "type": kind,
            **{name: str(value)[:200] for name, value in found.items() if value is not None},
            **({"route": _route(said["route"])} if said.get("route") is not None else {}),
            **({"context": without_secrets(said["context"])} if said.get("context") else {}),
        }

    def _keep(self, event: Record) -> None:
        self.events.append(event)
        days = self.config.get("retention_days")
        if days is not None:
            if isinstance(days, bool) or not isinstance(days, (int, float)) or not 0 < days < 100_000:
                raise ValueError("retention_days must be a number of days above 0")
            oldest = (_now() - timedelta(days=days)).isoformat()
            self.events[:] = [e for e in self.events if e["timestamp"] >= oldest]
        if len(self.events) > MOST_EVENTS:
            del self.events[: len(self.events) - MOST_EVENTS]

    @staticmethod
    def _fingerprint(tenant: str, exc_type: str, message: str, trace: Optional[str]) -> str:
        """The same error is the same type, words without their numbers, and line of code."""
        words = re.sub(r"\b(?=[0-9-]*[a-f])(?=[a-f-]*\d)[0-9a-f][0-9a-f-]{7,}\b", "<id>", message, flags=re.IGNORECASE)
        words = re.sub(r"\d+", "<num>", words)
        lines = [line.strip() for line in (trace or "").splitlines()]
        places = [re.sub(r"line \d+", "line", line) for line in lines if line.startswith("File ")]
        return hashlib.sha256("\n".join((tenant, exc_type, words, places[-1] if places else "")).encode()).hexdigest()

    async def _capture_message(self, said: Dict[str, Any]) -> Dict[str, Any]:
        message, level = said.get("message"), said.get("level", "info")
        if message is None:
            raise ValueError("message required")
        if level not in LEVELS:
            raise ValueError(f"level must be one of {', '.join(LEVELS)}")
        event = {**self._event(said, "message"), "level": level, "message": without_secrets(str(message))}
        async with kept(self._seen) as in_a_file:
            self._keep(event)
        return {"status": "success", "event_id": event["event_id"], "captured": True, "kept": "in a file" if in_a_file else IN_MEMORY}

    # -- the issues ----------------------------------------------------------

    def _one(self, said: Dict[str, Any]) -> Record:
        """The issue of the call. One of another customer is answered as one that is not there."""
        found = self.issues.get(str(said.get("issue_id")))
        if found is None or found.get("tenant_id", "") != said["tenant_id"]:
            raise ValueError("Issue not found" if said.get("issue_id") else "issue_id required")
        return found

    @staticmethod
    def _shown(issue: Record) -> Record:
        return {k: v for k, v in issue.items() if k not in ("tenant_id", "alerting")}

    async def _get_issue(self, said: Dict[str, Any]) -> Dict[str, Any]:
        async with kept(self._seen):
            issue = self._one(said)
            events = [e for e in self.events if e.get("issue_id") == issue["issue_id"]]
        return {"status": "success", "issue": {**self._shown(issue), "recent_events": events[-10:], "events_still_kept": len(events)}}

    async def _resolve_issue(self, said: Dict[str, Any]) -> Dict[str, Any]:
        async with kept(self._seen):
            issue = self._one(said)
            issue.update(status="resolved", resolved_at=_now().isoformat(), resolved_by=None if said.get("user_id") is None else str(said["user_id"])[:200])
        return {"status": "success", "resolved": True, "issue_id": issue["issue_id"], **({} if issue["resolved_by"] else {"note": "nobody was named as the one who settled it"})}

    async def _get_issues(self, said: Dict[str, Any]) -> Dict[str, Any]:
        wanted, limit = said.get("status"), said.get("limit", 20)
        if wanted not in (None, "all", "open", "resolved"):
            raise ValueError("status must be open, resolved or all")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
            raise ValueError("limit must be a whole number, 1 or more")
        async with kept(self._seen):
            mine = [i for i in self.issues.values() if i.get("tenant_id", "") == said["tenant_id"]]
        found = [i for i in mine if wanted in (None, "all", i["status"]) and str(said.get("search") or "").lower() in i["title"].lower()]
        found.sort(key=lambda i: i["last_seen"], reverse=True)
        return {"status": "success", "issues": [self._shown(i) for i in found[:limit]], "count": len(found[:limit]), "matching": len(found), "total": len(mine),
                "open": sum(i["status"] == "open" for i in mine), "resolved": sum(i["status"] == "resolved" for i in mine)}

    async def _get_stats(self, said: Dict[str, Any]) -> Dict[str, Any]:
        period = said.get("period", "24h")
        if period not in PERIODS:
            raise ValueError(f"Unknown period: {str(period)[:40]}; known: {', '.join(PERIODS)}")
        since = (_now() - timedelta(hours=PERIODS[period])).isoformat()
        async with kept(self._seen):
            events = [e for e in self.events if e.get("tenant_id", "") == said["tenant_id"] and e["timestamp"] > since]
        by_type: Dict[str, int] = {}
        for event in events:
            if event["type"] == "exception":
                by_type[event["exception"]["type"]] = by_type.get(event["exception"]["type"], 0) + 1
        return {"status": "success", "period": period, "total_events": len(events), "unique_issues": len({e["issue_id"] for e in events if e.get("issue_id")}),
                "by_type": dict(sorted(by_type.items(), key=lambda each: -each[1])), "note": f"counted over the events still kept, at most {MOST_EVENTS:,}"}

    # -- the alert -----------------------------------------------------------

    def _is_due(self, issue: Record) -> bool:
        threshold = self.config.get("alert_threshold")
        if threshold is None:
            return False
        if isinstance(threshold, bool) or not isinstance(threshold, int) or threshold < 1:
            raise ValueError("alert_threshold must be a whole number of errors a minute, 1 or more")
        since = (_now() - timedelta(minutes=1)).isoformat()
        return sum(e.get("issue_id") == issue["issue_id"] and e["timestamp"] > since for e in self.events) >= threshold

    async def _tell(self, issue_id: str, issue: Record) -> Tuple[bool, str]:
        """Through notification, while nothing is held; what became of it is written afterwards."""
        channel, to = self.config.get("alert_channel"), self.config.get("alert_to")
        sent, why = False, ""
        try:
            block = getattr(self, "notification_block", None) or (self.resolve_block("notification") if channel else None)
            if not channel:
                why = "the product set no alert_channel, so nobody can be told"
            elif block is None:
                why = "the block notification is not here to send it"
            else:
                told = await block.execute({
                    "channel": channel, **({"to": to} if to else {}), "event": "error_alert", "source": self.name,
                    "subject": f"Error: {issue['title']}", "message": f"{issue['title']}\nSeen {issue['event_count']} times, first {issue['first_seen']}, last {issue['last_seen']}.",
                    "payload": self._shown(issue),
                }, {"action": "send"})
                result = told.get("result") if isinstance(told, dict) and isinstance(told.get("result"), dict) else {}
                sent = result.get("sent") is True
                why = str(result.get("error") or result.get("note") or "notification did not say that it was sent")[:500]
        except Exception as exc:  # noqa: BLE001 - an alert that fails must not lose the record or the answer
            why = without_secrets(f"{type(exc).__name__}: {exc}")
        async with kept(self._seen):
            there = self.issues.get(issue_id)
            if there is not None:
                there.pop("alerting", None)
                there.update({"alerted_at": _now().isoformat()} if sent else {"alert_failed": {"at": _now().isoformat(), "why": why}})
                if sent:
                    there.pop("alert_failed", None)
        return sent, why

    # -- errors nobody caught ------------------------------------------------

    def _install_excepthook(self) -> None:
        """Capture uncaught exceptions as events, then hand them on unchanged
        to the previous hook (the interpreter still reports and exits)."""
        previous = sys.excepthook

        def hook(exc_type, exc, tb):
            try:
                coro = self.execute({
                    "action": "capture_exception",
                    "exception": str(exc),
                    "exc_type": exc_type.__name__,
                    "traceback": "".join(traceback.format_exception(exc_type, exc, tb)),
                    "context": {"uncaught": True},
                })
                try:
                    loop = asyncio.get_running_loop()
                except RuntimeError:
                    asyncio.run(coro)
                else:
                    loop.create_task(coro)
            finally:
                previous(exc_type, exc, tb)

        self._previous_excepthook = previous
        sys.excepthook = hook
        self.excepthook_installed = True

    def health(self) -> Dict[str, Any]:
        return {
            "name": self.name, "version": self.version, "excepthook_installed": self.excepthook_installed, "tracked_issues": len(self.issues),
            "open_issues": sum(i["status"] == "open" for i in self.issues.values()), "recent_events": len(self.events),
        }
