"""error_tracking: what a caller is told of an error, what the record keeps, and one issue for the same error."""

from __future__ import annotations

import asyncio
import json
import secrets
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest

import app.blocks.error_tracking as module
from app.blocks.error_tracking import ErrorTrackingBlock

INSIDE = "relation orders at 10.0.0.7 is broken"


@pytest.fixture(autouse=True)
def folder(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


def run(given, params=None, block=None, **config):
    envelope = asyncio.run((block or ErrorTrackingBlock(config=config)).execute(given, params or {}))
    return envelope["result"]


def capture(error, block=None, params=None, **more):
    return run({"action": "capture_exception", "exception": error, **more}, params, block)


def the_event(out, **more):
    return run({"action": "get_issue", "issue_id": out["issue_id"], **more})["issue"]["recent_events"][-1]


def named(name, **fields):
    error = type(name, (Exception,), {})(INSIDE)
    for field, value in fields.items():
        setattr(error, field, value)
    return error


# -- the answer --------------------------------------------------------------


@pytest.mark.parametrize("error,status,answer", [
    (named("TokenExpiredError"), 401, {"error": "Token expired", "code": "TOKEN_EXPIRED"}),
    (named("ExpiredSignatureError"), 401, {"error": "Token expired", "code": "TOKEN_EXPIRED"}),
    (named("JsonWebTokenError"), 401, {"error": "Invalid token", "code": "INVALID_TOKEN"}),
    (named("UnauthorizedError"), 401, {"error": "Unauthorized", "code": "UNAUTHORIZED"}),
    (named("PrismaClientKnownRequestError", code="P2002"), 409, {"error": "Duplicate entry", "code": "DUPLICATE_ERROR"}),
    (named("PrismaClientKnownRequestError", code="P2003"), 400, {"error": "Foreign key constraint failed", "code": "FOREIGN_KEY_ERROR"}),
    (named("PrismaClientKnownRequestError", code="P2025"), 404, {"error": "Record not found", "code": "NOT_FOUND"}),
    (named("PrismaClientKnownRequestError", code="P2024"), 500, {"error": "Database error", "code": "DATABASE_ERROR"}),
    (named("PrismaClientValidationError"), 400, {"error": "Invalid data", "code": "VALIDATION_ERROR"}),
    (named("UniqueViolation", sqlstate="23505"), 409, {"error": "Duplicate entry", "code": "DUPLICATE_ERROR"}),
    (named("IntegrityError", code="gkpj", orig=named("UniqueViolation", pgcode="23505")), 409, {"error": "Duplicate entry", "code": "DUPLICATE_ERROR"}),
    (RuntimeError(INSIDE), 500, {"error": "Internal server error", "code": "INTERNAL_ERROR"}),
    (KeyError("orders"), 500, {"error": "Internal server error", "code": "INTERNAL_ERROR"}),
])
def test_a_known_error_has_its_status_and_code_and_another_shows_nothing(error, status, answer):
    out = capture(error)
    assert (out["http_status"], out["answer"]) == (status, answer)
    assert "10.0.0.7" not in json.dumps(out) and "Traceback" not in json.dumps(out)
    assert the_event(out)["exception"]["type"] == type(error).__name__  # the record has it


def test_a_real_database_error_is_known_by_its_own_code():
    db = sqlite3.connect(":memory:")
    db.execute("create table a (name text unique, size int not null)")
    db.execute("insert into a values ('x', 1)")
    for sql, status in (("insert into a values ('x', 2)", 409), ("insert into a values ('y', null)", 500), ("select * from b", 500)):
        with pytest.raises(sqlite3.Error) as raised:
            db.execute(sql)
        assert capture(raised.value)["http_status"] == status, sql
    db.close()


def test_a_validation_error_names_the_fields_and_not_what_was_sent():
    from pydantic import BaseModel, ValidationError

    class Order(BaseModel):
        size: int
        password: int

    sent = secrets.token_hex(8) + "x"
    with pytest.raises(ValidationError) as raised:
        Order(size="many", password=sent)
    out = capture(raised.value, request_id="r-1")
    assert out["http_status"] == 400 and out["answer"]["code"] == "VALIDATION_ERROR" and out["answer"]["request_id"] == "r-1"
    assert [d["path"] for d in out["answer"]["details"]] == ["size", "password"]
    assert sent not in json.dumps(out) + json.dumps(the_event(out))


def test_an_error_that_comes_as_text():
    out = capture(INSIDE, exc_type="Error", exc_code="23505", fields=["email"])
    assert out["answer"] == {"error": "Duplicate entry", "code": "DUPLICATE_ERROR", "message": "A record with this email already exists"}
    out = capture("bad", exc_type="ZodError", details=[{"path": "a.b", "message": "Required", "received": "x"}])
    assert out["answer"]["details"] == [{"path": "a.b", "message": "Required"}]
    assert capture(None, exc_type="OSError")["http_status"] == 500


def test_the_products_own_errors_are_the_products_to_say():
    own = {"OutOfStock": {"status": 409, "code": "OUT_OF_STOCK", "error": "Out of stock"}}
    given = {"action": "capture_exception", "exception": named("OutOfStock")}
    assert run(given, known_errors=own)["answer"] == {"error": "Out of stock", "code": "OUT_OF_STOCK"}
    assert run(given, {"known_errors": own})["http_status"] == 409
    refused = run({**given, "known_errors": own})
    assert refused["status"] == "error" and "product's to say" in refused["error"]
    assert "status" in run(given, known_errors={"OutOfStock": {"status": 200, "error": "fine"}})["error"]
    assert "must be an object" in run(given, known_errors=["OutOfStock"])["error"]


# -- the record --------------------------------------------------------------


def test_the_record_says_which_request_when_where_and_who():
    out = capture(RuntimeError("no"), request_id="r-9", method="POST", route="/orders/7?api_key=abc&page=2", user_id="u-1", context={"cart": 3})
    event = the_event(out)
    assert {k: event[k] for k in ("request_id", "method", "route", "user_id", "status_code", "context")} == {
        "request_id": "r-9", "method": "POST", "route": "/orders/7", "user_id": "u-1", "status_code": 500, "context": {"cart": 3}}
    assert datetime.fromisoformat(event["timestamp"]).tzinfo is not None and out["kept"] == "in a file"
    whole = the_event(capture(RuntimeError("no"), user={"id": "u-2", "email": "p@example.com"}))
    assert whole["user_id"] == "u-2" and "p@example.com" not in json.dumps(whole)


def test_the_traceback_of_the_error_itself_is_kept_also_away_from_its_except():
    def breaks():
        raise ValueError("here")

    try:
        breaks()
    except ValueError as exc:
        caught = exc
    assert "in breaks" in the_event(capture(caught))["exception"]["traceback"]


KEY = secrets.token_hex(12)


@pytest.mark.parametrize("context", [
    {"password": KEY}, {"deep": {"er": [{"apiKey": KEY}]}}, {"X-Auth-Token": KEY}, {"user_password": KEY}, {"creditCard": KEY}, {"headers": {"Authorization": f"Bearer {KEY}"}},
    {"note": f"password={KEY}"}, {"note": f'sent {{"api_key": "{KEY}"}}'}, {"note": f"Authorization: Token {KEY}"}, {"note": f"with Bearer {KEY} it"}, {"db": f"postgres://app:{KEY}@db/x"},
    {"url": f"https://a.example/x?access_token={KEY}&b=1"}, {"note": f"Cookie: a=1; sid={KEY}"}, {"note": f"client secret: '{KEY}'"}, {"list": (f"token={KEY}",)}])
def test_a_secret_is_in_no_place_of_the_record(context, folder):
    capture(RuntimeError(f"failed with {json.dumps(context)}"), context=context, traceback=f"line\n{context}")
    if KEY not in context.values():  # alone in a text, without any sign, it is not known as a secret: the card says so
        capture(RuntimeError(str(next(iter(context.values())))))
    run({"action": "capture_message", "message": f"seen {context}", "context": context})
    kept = b"".join(p.read_bytes() for p in folder.rglob("*") if p.is_file())
    assert KEY.encode() not in kept and b"(left out)" in kept


def test_what_is_no_secret_stays():
    context = {"status_code": 500, "passed": 3, "author": "Ana", "tokenizer": "bpe", "url": "https://a.example/x?page=2"}
    text = "TokenExpiredError: jwt expired; compass: north; retry=3"
    event = the_event(capture(RuntimeError(text), context=context))
    assert event["context"] == context and event["exception"]["message"] == text


def test_a_line_for_the_log():
    assert run({"action": "capture_message", "message": "started", "level": "warning"})["captured"] is True
    assert "level must be" in run({"action": "capture_message", "message": "x", "level": "loud"})["error"]
    assert run({"action": "get_stats", "period": "1h"})["total_events"] == 1


# -- one issue for the same error --------------------------------------------


def test_the_same_error_is_one_issue_with_its_count_and_times():
    first, second = capture("order 7 of 3f2a9c1be0 is gone", exc_type="LookupError"), capture("order 81 of 77e1b2c3d4 is gone", exc_type="LookupError")
    other = capture("order 7 of 3f2a9c1be0 is gone", exc_type="ValueError")
    assert first["issue_id"] == second["issue_id"] != other["issue_id"] and (first["new_issue"], second["new_issue"]) == (True, False)
    issue = run({"action": "get_issue", "issue_id": first["issue_id"]})["issue"]
    assert issue["event_count"] == 2 and issue["first_seen"] < issue["last_seen"] and [len(issue["recent_events"]), issue["events_still_kept"]] == [2, 2]


def test_the_same_words_from_two_places_are_two_issues():
    trace = 'Traceback:\n  File "a.py", line {}, in {}\n    x()\n    ~^^\nValueError: no'
    ids = [capture("no", exc_type="ValueError", traceback=trace.format(line, place))["issue_id"] for line, place in ((3, "one"), (9, "one"), (3, "two"))]
    assert ids[0] == ids[1] != ids[2]


def test_a_settled_issue_that_comes_again_is_open_again():
    out = capture("x")
    assert run({"action": "resolve_issue", "issue_id": out["issue_id"], "user_id": "u-1"})["resolved"] is True
    listed = run({"action": "get_issues", "status": "resolved"})
    assert [i["resolved_by"] for i in listed["issues"]] == ["u-1"] and (listed["open"], listed["resolved"]) == (0, 1)
    assert capture("x")["came_back"] is True
    assert run({"action": "get_issues", "status": "open"})["matching"] == 1


def test_customers_never_see_each_others_errors():
    a, b = capture("x", tenant_id="a"), capture("x", tenant_id="b")
    assert a["issue_id"] != b["issue_id"]
    assert "not found" in run({"action": "get_issue", "issue_id": a["issue_id"], "tenant_id": "b"})["error"]
    assert "not found" in run({"action": "resolve_issue", "issue_id": a["issue_id"]})["error"]
    assert run({"action": "get_issues", "tenant_id": "b"})["total"] == 1 and run({"action": "get_stats"})["total_events"] == 0


def test_events_older_than_the_product_keeps_go_and_the_count_stays(monkeypatch):
    out = capture("x")
    later = datetime.now(timezone.utc) + timedelta(days=8)
    monkeypatch.setattr(module, "_now", lambda: later)
    assert run({"action": "get_stats", "period": "7d"})["total_events"] == 0
    capture("x", params={"retention_days": 7})
    issue = run({"action": "get_issue", "issue_id": out["issue_id"]})["issue"]
    assert (issue["event_count"], issue["events_still_kept"]) == (2, 1)


def test_two_at_once_are_both_counted():
    async def both():
        blocks = [ErrorTrackingBlock() for _ in range(8)]
        return await asyncio.gather(*(b.execute({"action": "capture_exception", "exception": "x"}, {}) for b in blocks))

    out = asyncio.run(both())
    assert run({"action": "get_issue", "issue_id": out[0]["result"]["issue_id"]})["issue"]["event_count"] == 8


@pytest.mark.parametrize("given,word", [
    ({}, "Unknown action"), ({"action": "add_breadcrumb"}, "Unknown action"), ({"action": "capture_exception"}, "exception required"), ({"action": "capture_message", "message": " "}, "message required"),
    ({"action": "get_issues", "limit": 0}, "limit"), ({"action": "get_issues", "status": "shut"}, "status must be"), ({"action": "get_stats", "period": "1y"}, "known: 1h"),
    ({"action": "get_issue"}, "issue_id required"), ({"action": "capture_exception", "exception": "x", "alert_threshold": 1}, "product's to say")])
def test_what_is_wrong_is_refused(given, word):
    out = run(given)
    assert word in out["error"], out


# -- the alert ---------------------------------------------------------------


class Told:
    """Stands where the notification block stands."""

    def __init__(self, *answers):
        self.answers, self.messages = list(answers), []

    async def execute(self, message, params):
        self.messages.append((message, params))
        return {"status": "success", "result": self.answers.pop(0)}


def alerting(told, **config):
    block = ErrorTrackingBlock(config={"alert_threshold": 2, "alert_channel": "email", "alert_to": "ops@example.com", **config})
    block.wire("notification", told)
    return block


def test_an_alert_is_sent_once_when_the_product_says_how_many_and_where():
    told = Told({"sent": True})
    block = alerting(told)
    outs = [capture("disk full", block) for _ in range(4)]
    assert [(o["alert_due"], o["alert_sent"]) for o in outs] == [(False, False), (True, True), (True, False), (True, False)]
    (message, params), = told.messages
    assert (message["channel"], message["to"], params) == ("email", "ops@example.com", {"action": "send"}) and "Seen 2 times" in message["message"]
    assert "within the last minute" in outs[2]["note"]


def test_an_alert_that_was_not_taken_is_not_called_sent_and_is_tried_again():
    told = Told({"sent": False, "error": "no server"}, {"status": "outbox", "sent": False, "note": "nothing left the process"}, {"sent": True})
    block = alerting(told)
    outs = [capture("disk full", block) for _ in range(4)]
    assert [o["alert_sent"] for o in outs] == [False, False, False, True]
    assert "no server" in outs[1]["note"] and "nothing left" in outs[2]["note"]
    assert "alert_failed" not in run({"action": "get_issue", "issue_id": outs[0]["issue_id"]}, block=block)["issue"]


def test_without_a_threshold_none_is_due_and_without_a_channel_nobody_is_told():
    assert not any(capture("x")["alert_due"] for _ in range(12))
    out = capture("x", params={"alert_threshold": 1})
    assert (out["alert_due"], out["alert_sent"]) == (True, False) and "no alert_channel" in out["note"]


def test_the_real_notification_block_is_reached_and_its_word_is_taken(monkeypatch):
    monkeypatch.delenv("NOTIFY_WEBHOOK_URL", raising=False)
    out = capture("x", params={"alert_threshold": 1, "alert_channel": "webhook"})
    assert out["alert_sent"] is False and "nothing left the process" in out["note"]
