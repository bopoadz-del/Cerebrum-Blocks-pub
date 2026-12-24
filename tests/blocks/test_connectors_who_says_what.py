"""The two connectors as a product calls them: ``run(...)`` with the request's body in ``input`` and its own words beside it."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
CELL = {"row_key": "r1", "column": "Hours", "value": 5, "type": "number"}
PHONES = ["+111", "+222"]


def _adapter(name):
    spec = importlib.util.spec_from_file_location("adapter_" + name, ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


MESSAGE, SHEET = _adapter("connector_messaging"), _adapter("connector_sheet_write")


def _send(given, answer=None, **beside):
    sent = []
    out = MESSAGE(action="send", input=given, transport=lambda provider, request: sent.append(request) or (answer or {"message_id": "m-1"}),
                  consent=lambda to, asked: True, **{"destination_allowlist": PHONES, **beside})
    return out, sent


def _write(given, **beside):
    wrote = []
    out = SHEET(action="commit", input=given, transport=lambda provider, request: wrote.append(request) or {"ok": True},
                consent=lambda to, asked: True, **{"target_allowlist": ["S1", "S2"], **beside})
    return out, wrote


def _staged(target="S1", cell=CELL):
    data = SHEET(action="diff", input={"target": target, "updates": [cell]})["data"]
    return {k: data[k] for k in ("target", "stage_id", "staged_updates")}


@pytest.mark.parametrize("allowed", ["+111*", "*", ["*"], [" * "], list("+111*"), {"+111": True}, [111], [""], [None], ["re:["], 5, True])
def test_an_allowlist_that_is_not_a_list_of_texts_lets_nothing_out(allowed):
    """Written as text it was read letter by letter, and the star among them allowed everything."""
    out, sent = _send({"to": "+999", "body": "hi"}, destination_allowlist=allowed)
    assert out["status"] == "refused" and "destination_allowlist" in out["reason"] and sent == []
    out, wrote = _write(_staged("S9"), target_allowlist=allowed)
    assert out["status"] == "refused" and "target_allowlist" in out["reason"] and wrote == []
    assert MESSAGE(action="health", destination_allowlist=allowed)["status"] == "partial"


@pytest.mark.parametrize("allowed,to", [(["+11*"], "+111"), (("+111",), "+111"), (["re:.*"], "+999"), (["x", "re:\\+9+"], "+999")])
def test_a_real_one_still_does(allowed, to):
    assert _send({"to": to, "body": "hi"}, destination_allowlist=allowed)[0]["status"] == "ok"


@pytest.mark.parametrize("given,beside", [
    ({"to": "+222", "body": "hi"}, {"to": "+111"}),
    ({"to": "+111", "body": "pay here"}, {"body": "Your visit is at 9"}),
    ({"to": "+111", "body": "hi", "context_message_id": "m-9"}, {"context_message_id": "m-1"}),
    ({"to": "+111", "body": "hi"}, {"body": None}),
    ({"action": "receive", "to": "+111", "body": "hi"}, {}),
    ({"to": "+111", "body": "hi", "destination_allowlist": ["re:.*"]}, {}),
    ({"to": "+111", "body": "hi", "provider": "other"}, {}),
])
def test_what_the_product_says_is_not_the_requests_to_change(given, beside):
    out, sent = _send(given, **beside)
    assert out["status"] == "refused" and sent == [], out


def test_what_only_one_of_them_says_is_used():
    assert _send({"body": "hi"}, to="+111")[1] == [{"to": "+111", "body": "hi"}]
    assert _send({"to": "+222"}, body="Your visit is at 9")[1] == [{"to": "+222", "body": "Your visit is at 9"}]
    assert _send({"to": "+222", "body": "hi", "context_message_id": "m-7"}, to="+222")[1] == [{"to": "+222", "body": "hi", "context_message_id": "m-7"}]
    assert _send(["+222"], to="+222", body="hi")[0]["status"] == "refused"


@pytest.mark.parametrize("beside", [{"target": "S1"}, {"staged_updates": [{**CELL, "value": 6}]}, {"stage_id": "stage:other"}])
def test_nor_is_what_it_says_of_a_sheet(beside):
    out, wrote = _write(_staged("S2"), **beside)
    assert out["status"] == "refused" and wrote == [], out


def test_updates_beside_the_input_are_looked_at():
    out = SHEET(action="diff", input={"target": "S1"}, updates=[CELL])
    assert out["status"] == "ok" and out["data"]["changes"][0]["new"] == 5
    out = SHEET(action="diff", input={"target": "S1", "updates": [CELL]}, updates=[{**CELL, "value": 6}])
    assert out["status"] == "refused" and "updates" in out["reason"]


@pytest.mark.parametrize("answer", [
    {"sid": "SM1", "status": "failed", "error_code": 30007}, {"sid": "SM1", "status": "undelivered"}, {"message_id": "x", "ok": False},
    {"message_id": "x", "success": "no"}, {"message_id": "x", "error": {"code": 190}}, {"message_id": "x", "status": 401}, {"message_id": "x", "status": "500"},
    {"message_id": "x", "status": "held for review"}, {"message_id": True}, {"message_id": {"id": 1}}, {"ok": True}, "m-1",
])
def test_an_answer_that_does_not_confirm_the_sending_is_not_ok(answer):
    out, sent = _send({"to": "+111", "body": "hi"}, answer)
    assert len(sent) == 1 and out["status"] == "failed" and out["reason"]


@pytest.mark.parametrize("answer", [{"sid": "SM1", "status": "queued", "error_code": None}, {"message_id": 17, "ok": True}, {"message_id": "x", "status": 201}])
def test_one_that_does_is(answer):
    assert _send({"to": "+111", "body": "hi"}, answer)[0]["status"] == "ok"


@pytest.mark.parametrize("media,here,said", [
    ({"NumMedia": 3, "MediaUrl0": "https://a/0"}, 1, ("3", "1")), ({"NumMedia": "2"}, 0, ("2", "0")),
    ({"NumMedia": 2, "MediaUrl1": "https://a/1", "MediaUrl0": ""}, 1, ("2", "1")),
    ({"NumMedia": 1, "MediaUrl0": "https://a/0", "MediaUrl1": "https://a/1"}, 2, ("1", "2")), ({"MediaUrl0": "https://a/0"}, 1, ("1",)),
])
def test_a_message_that_is_not_all_here_says_so(media, here, said):
    out = MESSAGE(action="receive", input={"payload": {"MessageSid": "SM1", "From": "+111", **media}})
    assert out["status"] == "partial" and all(n in out["reason"] for n in said)
    assert len(out["data"]["turn"]["attachments"]) == here


def test_a_message_without_a_time_has_none():
    turn = {"MessageSid": "SM1", "From": "+111", "Body": "hi"}
    out = MESSAGE(action="receive", input={"payload": turn})
    assert out["status"] == "ok" and out["data"]["turn"]["timestamp"] is None and out["data"]["received_at"]
    out = MESSAGE(action="receive", input={"payload": {**turn, "timestamp": "2030-01-02T03:04:05Z"}})
    assert out["data"]["turn"]["timestamp"] == "2030-01-02T03:04:05Z"


@pytest.mark.parametrize("body", ["\u200b", "\u200b \u2060\ufeff", "\u00ad\u200d", "\u3164", "\u2800\n", "\ufe0f", "\u202e\u200f"])
def test_a_body_that_shows_nothing_is_not_sent(body):
    out, sent = _send({"to": "+111", "body": body})
    assert out["status"] == "failed" and sent == []


@pytest.mark.parametrize("body", ["\u200bhi", "\U0001f44d\ufe0f", "\u0645\u0631\u062d\u0628\u0627", "?", "7"])
def test_one_that_shows_something_goes_as_it_is(body):
    assert _send({"to": "+111", "body": body})[1] == [{"to": "+111", "body": body}]


@pytest.mark.parametrize("value,kind", [
    ("2030-02-31", "date"), ("2030-13-01", "date"), ("2030-00-10", "date"), ("2031-02-29", "date"), ("2030-01-02\n", "date"), ("\u0662\u0660\u0663\u0660-01-02", "date"),
    (float("nan"), "number"), (float("inf"), "number"), (float("-inf"), "number"), (10 ** 400, "number"),
])
def test_a_value_that_is_not_one_is_never_written(value, kind):
    cell = {**CELL, "value": value, "type": kind}
    assert SHEET(action="diff", input={"target": "S1", "updates": [cell]})["status"] == "failed"
    out, wrote = _write({"target": "S1", "stage_id": "stage:x", "staged_updates": [cell]})
    assert out["status"] == "failed" and wrote == []


@pytest.mark.parametrize("value,kind", [("2028-02-29", "date"), ("2030-12-31", "date"), (-0.5, "number"), (10 ** 20, "number")])
def test_one_that_is_is(value, kind):
    assert _write(_staged(cell={**CELL, "value": value, "type": kind}))[0]["status"] == "ok"
