"""The WhatsApp block as a product uses it: a copy of its folder, real SQLite, and a stand-in for the service's answers.

It replaces the tests of the block that answered share tickers with scores; none of what they held is left.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import importlib.util
import json
import shutil
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[2]
NOON = 1_800_000_000  # 2027-01-15T08:00:00Z
GIVEN = {"phone_number_id": "109", "access_token": "tok-1", "app_secret": "sec-1", "verify_token": "word-1", "api_version": "v24.0"}


@pytest.fixture(scope="module")
def block(tmp_path_factory):
    here = tmp_path_factory.mktemp("product") / "vendor" / "blocks" / "whatsapp_webhook"
    shutil.copytree(ROOT / "block_registry" / "whatsapp_webhook", here, ignore=shutil.ignore_patterns("__pycache__"))
    spec = importlib.util.spec_from_file_location("whatsapp_block", here / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    import kwhatsapp

    assert Path(kwhatsapp.__file__).is_relative_to(here), "the code that runs is the block's own"
    return module


class Service:
    """Answers what it is told to, and keeps what it was asked."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []
        self.client = httpx.Client(transport=httpx.MockTransport(self._answer))

    def _answer(self, request):
        self.asked.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return answer


def _took(message_id="wamid.OUT1"):
    return httpx.Response(200, json={"messages": [{"id": message_id}]})


@pytest.fixture
def number(block, tmp_path):
    opened = []

    def make(*answers, at=NOON, file="wa.db", **changed):
        service = Service(*answers)
        whatsapp = block.WhatsApp(tmp_path / file, block.Settings(**{**GIVEN, **changed}), service.client, clock=lambda: make.now)
        make.now = at
        opened.append(whatsapp)
        return whatsapp, service

    yield make
    for whatsapp in opened:
        whatsapp.close()


def _message(message_id, sender="61400000001", at=NOON - 60, **kind):
    return {"from": sender, "id": message_id, "timestamp": str(at), **(kind or {"type": "text", "text": {"body": "Hello"}})}


def _delivery(messages=(), statuses=(), number="109", secret="sec-1", **more):
    value = {"messaging_product": "whatsapp", "metadata": {"phone_number_id": number}, "messages": list(messages), "statuses": list(statuses),
             "contacts": [{"wa_id": "61400000001", "profile": {"name": "Ana"}}], **more}
    body = json.dumps({"object": "whatsapp_business_account", "entry": [{"id": "1", "changes": [{"field": "messages", "value": value}]}]}).encode()
    return {"X-Hub-Signature-256": "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()}, body


# ---------- the set-up ----------
@pytest.mark.parametrize("challenge", ["1158201444", "77"])
def test_the_set_up_check_is_answered_with_its_challenge(number, challenge):
    whatsapp, _ = number()
    assert whatsapp.handshake({"hub.mode": "subscribe", "hub.verify_token": "word-1", "hub.challenge": challenge}) == challenge


@pytest.mark.parametrize("query", [{}, {"hub.mode": "subscribe", "hub.verify_token": "other", "hub.challenge": "1"},
                                   {"hub.mode": "unsubscribe", "hub.verify_token": "word-1", "hub.challenge": "1"},
                                   {"hub.mode": "subscribe", "hub.verify_token": "word-1"}, None, 5])
def test_another_set_up_check_is_refused(block, number, query):
    with pytest.raises(block.Refused):
        number()[0].handshake(query)


# ---------- what comes in ----------
def test_a_delivery_is_taken_apart_into_plain_records(number):
    whatsapp, _ = number()
    out = whatsapp.receive(*_delivery([
        _message("m1"),
        _message("m2", "4915100000002", type="image", image={"id": "9001", "mime_type": "image/jpeg", "caption": "The roof"}, context={"id": "wamid.OLD"}),
        _message("m3", type="document", document={"id": "9002", "mime_type": "application/pdf", "filename": "offer.pdf"}),
        _message("m4", type="interactive", interactive={"type": "list_reply", "list_reply": {"id": "slot-3", "title": "Tuesday"}}),
        _message("m5", type="button", button={"text": "Yes", "payload": "confirm-41"}),
        _message("m6", type="location", location={"latitude": 1.5, "longitude": 2.5}),
    ], [{"id": "wamid.A", "status": "delivered", "timestamp": str(NOON), "recipient_id": "61400000001"},
        {"id": "wamid.B", "status": "failed", "timestamp": str(NOON), "recipient_id": "61400000001",
         "errors": [{"code": 131026, "title": "Undeliverable", "error_data": {"details": "The number is not on WhatsApp"}}]}]))
    one, two, three, four, five, six = out.messages
    assert (one.message_id, one.sender, one.sender_name, one.kind, one.text) == ("m1", "+61400000001", "Ana", "text", "Hello")
    assert one.at == "2027-01-15T07:59:00+00:00"
    assert (two.sender, two.sender_name, two.text, two.reply_to) == ("+4915100000002", "", "The roof", "wamid.OLD")
    assert (two.media.ref, two.media.mime_type) == ("9001", "image/jpeg") and three.media.name == "offer.pdf"
    assert (four.text, four.choice) == ("Tuesday", "slot-3") and (five.text, five.choice) == ("Yes", "confirm-41")
    assert six.other == {"location": {"latitude": 1.5, "longitude": 2.5}}
    assert [(s.message_id, s.status, s.to) for s in out.statuses] == [("wamid.A", "delivered", "+61400000001"), ("wamid.B", "failed", "+61400000001")]
    assert out.statuses[1].errors == ["131026: The number is not on WhatsApp"] and out.unread == []


def test_one_record_that_cannot_be_read_does_not_hold_back_the_others(number):
    out = number()[0].receive(*_delivery([_message("m1"), {"id": "m2", "type": "text"}, "what", _message("m3", at="soon"), _message("m4")]))
    assert [m.message_id for m in out.messages] == ["m1", "m4"]
    assert [u["record"] for u in out.unread][1] == "what" and len(out.unread) == 3 and all(u["reason"] for u in out.unread)


def test_a_delivery_for_another_number_is_not_ours(number):
    out = number()[0].receive(*_delivery([_message("m1")], number="555"))
    assert out.messages == [] and out.for_other_numbers == 1


@pytest.mark.parametrize("wrong", [
    lambda h, b: (h, b + b" "), lambda h, b: ({}, b), lambda h, b: ({"X-Hub-Signature-256": h["X-Hub-Signature-256"][7:]}, b),
    lambda h, b: _delivery([_message("m1")], secret="sec-2"),
])
def test_a_delivery_that_is_not_signed_by_the_service_is_refused_and_not_kept(block, number, wrong):
    whatsapp, _ = number()
    good = _delivery([_message("m1")])
    with pytest.raises(block.NotAuthentic):
        whatsapp.receive(*wrong(*good))
    assert len(whatsapp.receive(*good).messages) == 1


@pytest.mark.parametrize("body", [b"", b"   ", b"5", b"[]", b"{}", b'{"entry": [{"changes": [{"field": "messages", "value": 5}]}]}', b"\xff\xfe"])
def test_a_signed_body_that_is_no_delivery_is_refused(block, number, body):
    signed = {"x-hub-signature-256": "sha256=" + hmac.new(b"sec-1", body, hashlib.sha256).hexdigest()}
    with pytest.raises(block.Refused, match="malformed"):
        number()[0].receive(signed, body)


@pytest.mark.parametrize("given", [({}, "text"), (None, b"x"), ({}, None), ({}, 5)])
def test_what_is_no_request_is_refused(block, number, given):
    with pytest.raises(block.Refused):
        number()[0].receive(*given)


def test_the_same_delivery_counts_once_also_after_a_restart(number):
    delivery = _delivery([_message("m1"), _message("m2")], [{"id": "wamid.A", "status": "read", "timestamp": str(NOON), "recipient_id": "61400000001"}])
    whatsapp, _ = number()
    first = whatsapp.receive(*delivery)
    again = whatsapp.receive(*delivery)
    assert (len(first.messages), len(first.statuses), first.repeated) == (2, 1, 0)
    assert (again.messages, again.statuses, again.repeated) == ([], [], 3)
    whatsapp.close()
    later, _ = number(at=NOON + 3600)
    mixed = later.receive(*_delivery([_message("m2"), _message("m3")]))
    assert [m.message_id for m in mixed.messages] == ["m3"] and mixed.repeated == 1
    other, _ = number(phone_number_id="110")
    assert len(other.receive(*_delivery([_message("m1")], number="110")).messages) == 1, "each number has its own"


def test_what_the_product_could_not_save_comes_again(number):
    whatsapp, _ = number()
    delivery, saved = _delivery([_message("m1"), _message("m2")]), []

    def fails(news):
        saved.append(news.messages[0].message_id)
        raise OSError("disk full")

    with pytest.raises(OSError):
        whatsapp.receive(*delivery, then=fails)
    assert whatsapp.window("+61400000001")["open"] is False
    assert [m.message_id for m in whatsapp.receive(*delivery, then=lambda news: saved.extend(news.messages)).messages] == ["m1", "m2"]
    whatsapp.receive(*delivery, then=lambda news: saved.append("called again"))
    assert len(saved) == 3


def test_an_async_function_is_not_silently_left_out(block, number):
    async def save(news):
        return news

    whatsapp, _ = number()
    with pytest.raises(block.Refused, match="plain function"):
        whatsapp.receive(*_delivery([_message("m1")]), then=save)
    assert len(whatsapp.receive(*_delivery([_message("m1")])).messages) == 1


def test_the_statuses_of_a_sent_message_are_kept_in_order(number):
    whatsapp, _ = number()
    for status, at in (("read", 30), ("sent", 10), ("delivered", 20), ("delivered", 20)):
        whatsapp.receive(*_delivery(statuses=[{"id": "wamid.A", "status": status, "timestamp": str(NOON + at), "recipient_id": "61400000001"}]))
    assert [s["status"] for s in whatsapp.message_status("wamid.A")] == ["sent", "delivered", "read"]
    assert whatsapp.message_status("wamid.B") == []


# ---------- what is sent ----------
@pytest.mark.parametrize("to,text,sent_to", [("+61 400 000 001", "Your order is ready", "+61400000001"), ("004915100000002", "Bis morgen", "+4915100000002")])
def test_a_text_goes_out_within_24_hours(number, to, text, sent_to):
    whatsapp, service = number(_took())
    whatsapp.receive(*_delivery([_message("m1", sent_to[1:])]))
    assert whatsapp.send_text(to, text, reply_to="m1") == "wamid.OUT1"
    request = service.asked[0]
    assert str(request.url) == "https://graph.facebook.com/v24.0/109/messages" and request.headers["authorization"] == "Bearer tok-1"
    assert json.loads(request.content) == {"messaging_product": "whatsapp", "recipient_type": "individual", "to": sent_to, "type": "text",
                                           "text": {"preview_url": False, "body": text}, "context": {"message_id": "m1"}}


def test_the_24_hour_window_closes_and_the_refusal_names_it(block, number):
    whatsapp, service = number(_took())
    with pytest.raises(block.Refused, match="24-hour window.*no message from them is known"):
        whatsapp.send_text("+61400000001", "Hi")
    whatsapp.receive(*_delivery([_message("m1", at=NOON)]))
    assert whatsapp.window("+61400000001") == {"open": True, "last_message_at": "2027-01-15T08:00:00+00:00", "closes_at": "2027-01-16T08:00:00+00:00"}
    number.now = NOON + 24 * 3600 - 1
    whatsapp.send_text("+61400000001", "Hi")
    number.now = NOON + 24 * 3600
    with pytest.raises(block.Refused, match="24-hour window.*2027-01-15T08:00:00"):
        whatsapp.send_text("+61400000001", "Hi")
    assert len(service.asked) == 1


def test_the_service_too_can_say_the_window_is_closed(block, number):
    whatsapp, _ = number(httpx.Response(400, json={"error": {"code": 131047, "message": "Re-engagement message"}}))
    whatsapp.receive(*_delivery([_message("m1")]))
    with pytest.raises(block.Refused, match="24-hour window"):
        whatsapp.send_text("+61400000001", "Hi")


@pytest.mark.parametrize("values,parameters", [
    (["No. 41", "12.50 EUR"], [{"type": "text", "text": "No. 41"}, {"type": "text", "text": "12.50 EUR"}]),
    ({"day": "Tuesday"}, [{"type": "text", "parameter_name": "day", "text": "Tuesday"}]),
])
def test_a_template_goes_out_at_any_time(number, values, parameters):
    whatsapp, service = number(_took("wamid.T"))
    header = {"type": "header", "parameters": [{"type": "image", "image": {"id": "77"}}]}
    assert whatsapp.send_template("+61400000001", "order_ready", "en_US", values, extra=[header]) == "wamid.T"
    assert json.loads(service.asked[0].content)["template"] == {
        "name": "order_ready", "language": {"code": "en_US"}, "components": [header, {"type": "body", "parameters": parameters}]}


@pytest.mark.parametrize("ask", [
    lambda w: w.send_text("+61400000001", "   "), lambda w: w.send_text("+61400000001", None), lambda w: w.send_text("+61400000001", 5),
    lambda w: w.send_text("+61400000001", "x" * 4097), lambda w: w.send_text("0400000001", "Hi"), lambda w: w.send_text("12", "Hi"),
    lambda w: w.send_text("", "Hi"), lambda w: w.send_text(61400000001, "Hi"), lambda w: w.send_text("+1234567890123456", "Hi"),
    lambda w: w.send_template("+61400000001", "Order Ready", "en"), lambda w: w.send_template("+61400000001", "", "en"),
    lambda w: w.send_template("+61400000001", "a", "english"), lambda w: w.send_template("+61400000001", "a", "en", "text"),
    lambda w: w.send_template("+61400000001", "a", "en", [12.5]), lambda w: w.send_template("+61400000001", "a", "en", ["  "]),
    lambda w: w.send_template("+61400000001", "a", "en", 5), lambda w: w.send_template("+61400000001", "a", "en", [], extra=[{}]),
    lambda w: w.window("   "), lambda w: w.message_status(""), lambda w: w.media("../me"), lambda w: w.media("9001", 0),
])
def test_what_cannot_be_sent_is_refused_with_a_reason_and_nothing_goes_out(block, number, ask):
    whatsapp, service = number()
    whatsapp.receive(*_delivery([_message("m1")]))
    with pytest.raises(block.Refused) as why:
        ask(whatsapp)
    assert str(why.value) and why.value.sent is False and service.asked == []


@pytest.mark.parametrize("answer,error,sent", [
    (httpx.Response(401, json={"error": {"code": 190, "message": "Bad token tok-1"}}), "NotSent", False),
    (httpx.Response(429, json={"error": {"code": 130429, "message": "Rate limit"}}), "NotSent", False),
    (httpx.ConnectError("no route"), "NotSent", False), (httpx.Response(302, headers={"location": "https://x.invalid"}), "NotSent", False),
    (httpx.ReadTimeout("slow"), "OutcomeUnknown", None), (httpx.Response(503, text="busy"), "OutcomeUnknown", None),
    (httpx.Response(200, json={}), "OutcomeUnknown", None), (httpx.Response(200, text="<html>"), "OutcomeUnknown", None),
])
def test_a_failure_says_whether_the_message_went_out_and_is_never_sent_twice(block, number, answer, error, sent):
    whatsapp, service = number(answer)
    with pytest.raises(getattr(block, error)) as why:
        whatsapp.send_template("+61400000001", "hello", "en")
    assert why.value.sent is sent and len(service.asked) == 1 and "tok-1" not in str(why.value)


def test_an_attachment_is_fetched_by_its_reference(block, number):
    whatsapp, service = number(httpx.Response(200, json={"url": "https://media.invalid/9001", "mime_type": "image/jpeg", "file_size": 3}),
                               httpx.Response(200, content=b"\xff\xd8\xff"),
                               httpx.Response(200, json={"url": "https://media.invalid/9002", "file_size": 900}),
                               httpx.Response(200, json={"url": "http://media.invalid/9003"}))
    assert whatsapp.media("9001") == (b"\xff\xd8\xff", "image/jpeg")
    assert [str(r.url) for r in service.asked] == ["https://graph.facebook.com/v24.0/9001", "https://media.invalid/9001"]
    with pytest.raises(block.Refused, match="900 bytes"):
        whatsapp.media("9002", limit=100)
    with pytest.raises(block.Refused, match="https"):
        whatsapp.media("9003")
    assert len(service.asked) == 4


@pytest.mark.parametrize("empty,ask", [("access_token", lambda w: w.send_text("+61400000001", "Hi")), ("app_secret", lambda w: w.receive({}, b"{}")),
                                       ("verify_token", lambda w: w.handshake({})), ("api_version", lambda w: w.send_template("+61400000001", "a", "en"))])
def test_a_setting_that_is_missing_is_named(block, number, empty, ask):
    whatsapp, service = number(**{empty: ""})
    with pytest.raises(block.NotSetUp, match=f"WHATSAPP_{empty.upper()}"):
        ask(whatsapp)
    assert service.asked == []


# ---------- by name: run() and the Store's class ----------
@pytest.fixture
def environment(monkeypatch, tmp_path):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for name in (*GIVEN, "base_url", "file"):
        monkeypatch.delenv(f"WHATSAPP_{name.upper()}", raising=False)
    return lambda: [monkeypatch.setenv(f"WHATSAPP_{k.upper()}", v) for k, v in GIVEN.items()]


@pytest.mark.parametrize("given", [{}, {"input": 5}, {"input": "   "}, {"input": []}, {"action": "score"}, {"action": 5}, {"action": "window", "city": "x"}])
def test_a_call_with_nothing_or_something_else_is_refused(block, environment, given):
    environment()
    out = block.run(**given)
    assert out["status"] == "refused" and out["reason"]


def test_run_keeps_what_came_between_two_calls(block, environment):
    assert block.run(action="window", to="+61400000001")["reason"].endswith("WHATSAPP_PHONE_NUMBER_ID not given")
    assert block.run(action="status")["can_send"] is False
    environment()
    headers, body = _delivery([_message("m1", at=1_700_000_000)])
    first = block.run(action="receive", headers=headers, body=body.decode())
    assert first["status"] == "ok" and first["messages"][0]["text"] == "Hello"
    assert block.run(input={"action": "receive", "headers": headers, "body": body.decode()})["repeated"] == 1
    assert block.run(action="window", to="+61400000001")["last_message_at"] == "2023-11-14T22:13:20+00:00"


def test_the_stores_class_runs_the_same_code_and_holds_no_word_about_shares(environment):
    from app.blocks import get_block

    environment()
    service = Service(_took(), httpx.Response(200, json={"url": "https://media.invalid/1", "mime_type": "audio/ogg"}), httpx.Response(200, content=b"ogg"))
    made = get_block("whatsapp_webhook")(client=service.client)

    def ask(**given):
        return asyncio.run(made.execute(given))

    out = ask(action="send_template", to="+61400000001", name="hello", language="en")
    assert (out["block_id"], out["status"], out["result"]) == ("whatsapp_webhook", "ok", {"message_id": "wamid.OUT1"})
    assert ask(action="media", ref="1")["result"]["content_base64"] == base64.b64encode(b"ogg").decode()
    refused = ask(action="send_text", to="+61400000001", text="AAPL")
    assert refused["status"] == "refused" and "24-hour window" in refused["error"] and refused["result"] is None
    for given in ({}, {"text": "   "}, None, 12345, {"action": "parse_intent", "body": "AAPL"}):
        assert asyncio.run(made.process(given, {}))["status"] == "refused"
    made._whatsapp.close()
