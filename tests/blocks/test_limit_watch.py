"""limit_watch: told once, and only by a figure that counts. The message goes over a real connection to a server in the test."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from app.blocks import limit_watch
from app.blocks.limit_watch import LimitWatchBlock

ROOT = Path(__file__).resolve().parents[2]
NOW = 1_800_000_000.0  # 2027-01-15T08:00:00+00:00
MINE = {"person_id": "p1", "subject": "cold room 2", "when": "above", "limit": 8, "unit": "°C", "max_age_seconds": 900, "channel": "webhook"}


@pytest.fixture(autouse=True)
def place(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for name in ("NOTIFY_WEBHOOK_URL", "NOTIFY_WEBHOOK_SECRET", "SMTP_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(limit_watch, "_now", lambda: NOW)
    return tmp_path


@pytest.fixture
def receiver(monkeypatch):
    """The product's own address. ``answers`` is what it gives back; ``got`` what came."""
    class Receiver:
        got, answer, waits, moved_to = [], 200, 0.0, None

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            Receiver.got.append(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))
            time.sleep(Receiver.waits)
            self.send_response(Receiver.answer)
            if Receiver.moved_to:
                self.send_header("Location", Receiver.moved_to)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *_):
            pass

    Receiver.got = []
    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("NOTIFY_WEBHOOK_URL", f"http://127.0.0.1:{server.server_port}/told")
    monkeypatch.setenv("NOTIFY_WEBHOOK_ALLOW_PRIVATE", "1")
    yield Receiver
    server.shutdown()
    server.server_close()


def run(**words):
    """Through the adapter: a new block for each call, as after a restart."""
    spec = importlib.util.spec_from_file_location("adapter_limit_watch", ROOT / "block_registry" / "limit_watch" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run(**words)


def refused(says, **words):
    with pytest.raises(RuntimeError, match=says):
        run(**words)


def add(**more):
    return run(action="add", input={**MINE, **more})["limit"]["limit_id"]


def reading(value, ago=0.0, **more):
    return {"subject": "cold room 2", "value": value, "unit": "°C", "at": NOW - ago, "source": "probe 4", **more}


def check(*rows, **more):
    return run(action="check", readings=list(rows), **more)


def only(told, name):
    """The one limit there is stands under this word and no other."""
    assert {k: len(told[k]) for k in ("told", "not_reached", "not_compared", "not_sent", "unsure") if told[k]} == {name: 1}, told
    return told[name][0]


def test_told_once_and_closed(receiver):
    limit = add(message="Please look at the door")
    only(check(reading(7.9)), "not_reached")
    assert receiver.got == []
    only(check(reading(8)), "told")  # at the limit is there
    got = receiver.got[0]
    assert got["message"] == "Please look at the door\ncold room 2: 8 °C, at or above the limit of 8 °C (2027-01-15T08:00:00+00:00, probe 4)"
    assert got["payload"]["reading"] == {"value": "8", "unit": "°C", "at": "2027-01-15T08:00:00+00:00", "source": "probe 4"}
    assert check(reading(12))["checked"] == 0 and len(receiver.got) == 1
    kept = run(action="list", person_id="p1", state="told")["limits"][0]
    assert kept["limit_id"] == limit and kept["message_id"] == got["id"] and kept["alarm_id"] == got["payload"]["alarm_id"]


@pytest.mark.parametrize("when,value,reached", [("above", "8.0", True), ("above", "7.999", False), ("below", 8, True), ("below", "8.001", False), ("below", -20, True)])
def test_above_and_below(receiver, when, value, reached):
    add(when=when)
    only(check(reading(value)), "told" if reached else "not_reached")


@pytest.mark.parametrize("rows,why", [
    ([], "no figure came"),
    ([reading(99, subject="Cold room 2")], "no figure came"),
    ([reading(None)], "without a value"),
    ([reading("")], "without a value"),
    ([reading("n/a")], "must be a number"),
    ([reading(True)], "must be a number"),
    ([reading(float("nan"))], "must be a number"),
    ([reading(99, ago=901)], "older than the 900 seconds"),
    ([reading(99, ago=-901)], "further ahead than the 900"),
    ([reading(99, at=None)], "without a time"),
    ([reading(99, at="2027-01-15T08:00:00")], "no time zone"),
    ([reading(99, at="yesterday")], "is none"),
    ([reading(99, unit="°F")], "nothing is converted"),
    ([reading(99, unit=None)], "without a unit"),
    ([reading(99), reading(3)], "rows 1, 2 give different figures"),
])
def test_a_figure_that_does_not_count_is_never_reached(receiver, rows, why):
    add()
    assert why in only(check(*rows), "not_compared")["why"]
    assert receiver.got == []


def test_the_newest_of_the_figures_counts_and_a_bad_row_stops_no_other(receiver):
    add()
    only(check(reading(99, ago=600), reading(3, ago=5), reading(float("inf"))), "not_reached")
    told = check(7, {"value": 3}, reading(99, at="2027-01-15T11:59:00+04:00"))
    only(told, "told")
    assert [r["row"] for r in told["readings_left_out"]] == [1, 2]


def test_closed_only_when_it_was_really_sent(receiver):
    add()
    receiver.answer = 400
    assert "HTTP 400" in only(check(reading(9)), "not_sent")["why"]
    assert run(action="list", person_id="p1")["limits"][0]["state"] == "waiting"
    receiver.answer = 200
    only(check(reading(9)), "told")
    first, second = receiver.got
    assert first["payload"]["alarm_id"] == second["payload"]["alarm_id"]


@pytest.mark.parametrize("code", [301, 302, 303, 307, 308])
def test_an_address_that_has_moved_told_nobody(receiver, code):
    """The old address answers with a redirect: the message reached nobody, so the limit waits until it does."""
    limit = add()
    receiver.answer, receiver.moved_to = code, "/moved"
    for tries in (1, 2):
        assert f"HTTP {code}" in only(check(reading(9)), "not_sent")["why"]
        assert len(receiver.got) == tries
    waits = run(action="list", person_id="p1")["limits"][0]
    assert waits["limit_id"] == limit and waits["state"] == "waiting" and "told_at" not in waits
    assert f"HTTP {code}" in waits["last_failure"]["why"]
    receiver.answer, receiver.moved_to = 200, None
    only(check(reading(9)), "told")
    assert len({got["payload"]["alarm_id"] for got in receiver.got}) == 1


def test_with_nowhere_to_send_it_waits_and_the_outbox_stays_empty():
    add()
    for _ in range(3):
        assert "nothing would leave" in only(check(reading(9)), "not_sent")["why"]
    from app.blocks.notification import NotificationBlock

    assert asyncio.run(NotificationBlock().execute({"action": "outbox"}))["result"]["count"] == 0


def test_a_stop_between_sending_and_closing_sends_no_second_time(receiver, monkeypatch):
    limit = add()

    class Stopped(BaseException):
        pass

    def stop(*_):
        raise Stopped

    with monkeypatch.context() as broken:  # the message is out, and the program ends before the limit is closed
        broken.setattr(LimitWatchBlock, "_close", stop)
        with pytest.raises(Stopped):
            check(reading(9))
    assert len(receiver.got) == 1
    for _ in range(2):
        assert "may be out" in only(check(reading(9)), "unsure")["why"]
    assert len(receiver.got) == 1
    refused("is sending", action="cancel", person_id="p1", limit_id=limit)
    refused("was_sent", action="settle", limit_id=limit)
    assert run(action="settle", limit_id=limit, was_sent=True)["limit"]["state"] == "told"
    assert check(reading(9))["checked"] == 0
    refused("is told", action="settle", limit_id=limit, was_sent=False)


def test_a_stop_before_it_was_sent_is_settled_and_then_sent(receiver, monkeypatch):
    from app.blocks.notification import NotificationBlock

    limit = add()
    real = NotificationBlock.execute

    async def stops(self, said, params=None):
        if said.get("action") == "health":
            return await real(self, said, params)
        raise KeyboardInterrupt

    with monkeypatch.context() as broken:
        broken.setattr(NotificationBlock, "execute", stops)
        with pytest.raises(KeyboardInterrupt):
            check(reading(9))
    only(check(reading(9)), "unsure")
    assert receiver.got == [] and run(action="settle", limit_id=limit, was_sent=False)["limit"]["state"] == "waiting"
    only(check(reading(9)), "told")
    assert len(receiver.got) == 1


@pytest.mark.parametrize("answer", [None, {}, {"status": "error", "result": {"error": "no word of it"}}, {"status": "success", "result": {"status": "success"}}])
def test_an_answer_that_does_not_say_whether_it_was_sent_is_unsure(monkeypatch, answer):
    class Silent:
        async def execute(self, said, params=None):
            return answer

    monkeypatch.setattr(LimitWatchBlock, "resolve_block", lambda self, name: Silent())
    add()
    only(check(reading(9)), "unsure")
    only(check(reading(9)), "unsure")


def test_without_the_notification_block_it_waits(monkeypatch):
    def nowhere(self, name):
        raise ImportError(name)

    monkeypatch.setattr(LimitWatchBlock, "resolve_block", nowhere)
    add()
    assert "not here" in only(check(reading(9)), "not_sent")["why"]


def test_checks_at_once_send_one_message(receiver):
    add()
    receiver.waits = 0.3
    with ThreadPoolExecutor(6) as many:
        told = list(many.map(lambda _: check(reading(9)), range(6)))
    assert len(receiver.got) == 1 and sum(len(t["told"]) for t in told) == 1
    assert run(action="list", person_id="p1")["limits"][0]["state"] == "told"


def test_two_people_and_two_customers(receiver):
    add()
    add(person_id="p2", limit=20)
    run(action="add", input=MINE, tenant_id="other")
    told = check(reading(9))
    assert [t["person_id"] for t in told["told"]] == ["p1"] and [t["person_id"] for t in told["not_reached"]] == ["p2"]
    theirs = run(action="list", person_id="p1", tenant_id="other")["limits"]
    assert len(theirs) == 1 and theirs[0]["state"] == "waiting" and len(receiver.got) == 1
    refused("no limit", action="cancel", person_id="p1", limit_id=theirs[0]["limit_id"])
    refused("no limit", action="cancel", person_id="p2", limit_id=theirs[0]["limit_id"], tenant_id="other")
    assert run(action="cancel", person_id="p1", limit_id=theirs[0]["limit_id"], tenant_id="other")["limit"]["state"] == "cancelled"
    assert check(reading(99), tenant_id="other")["checked"] == 0


def test_the_same_limit_twice_is_one(receiver):
    assert add() == add(limit="8.0") != add(limit=9)
    only(check(reading(8.5)) | {"not_reached": []}, "told")
    assert add() != add(limit=9)  # told, so it is a new one


def test_figures_are_the_programs_and_not_the_requests():
    add()
    refused("readings are the program's", input={"action": "check", "readings": [reading(99)]})
    refused("readings", input={"readings": [reading(99)]}, action="check", readings=[reading(1)])
    refused("readings are required", action="check")
    refused("readings are required", action="check", readings="9")


@pytest.mark.parametrize("field,wrong", [
    ("person_id", None), ("person_id", " "), ("subject", None), ("subject", ["x"]), ("when", None), ("when", "over"), ("limit", None), ("limit", "eight"),
    ("limit", True), ("limit", "1e999999"), ("unit", None), ("max_age_seconds", None), ("max_age_seconds", 0), ("channel", None), ("channel", "pigeon"),
    ("channel", "mcp"), ("channel", "email"), ("to", "not an address"), ("message", 5),
])
def test_a_limit_that_says_too_little_is_refused(field, wrong):
    refused("to is required" if wrong == "email" else field, action="add", input={**MINE, field: wrong})
    assert run(action="list", person_id="p1")["count"] == 0


def test_one_person_is_told():
    refused("one address", action="add", input={**MINE, "channel": "email", "to": "a@example.com,b@example.com"})
    refused("one address", action="add", input={**MINE, "channel": "email", "to": ["a@example.com"]})
    refused("slack", action="add", input={**MINE, "channel": "slack", "to": "#room"})


def test_the_products_age_holds_for_every_limit():
    block = LimitWatchBlock(config={"max_age_seconds": 60})
    asks = {k: v for k, v in MINE.items() if k != "max_age_seconds"} | {"action": "add"}
    assert asyncio.run(block.execute(asks))["result"]["limit"]["max_age_seconds"] == "60"
    assert "set by the product" in asyncio.run(block.execute({**asks, "max_age_seconds": 9999}))["result"]["error"]


def test_in_memory_it_says_so(monkeypatch):
    monkeypatch.delenv("DATA_DIR")
    block = LimitWatchBlock()
    assert "memory only" in asyncio.run(block.execute({**MINE, "action": "add"}))["result"]["limits_kept"]
    assert asyncio.run(block.execute({"action": "list", "person_id": "p1"}))["result"]["count"] == 1


def test_an_action_it_does_not_know():
    for action in (None, "watch", 5):
        refused("action must be one of", input={"action": action})
