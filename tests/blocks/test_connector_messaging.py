"""Tests for the connector_messaging block.

These exercise the block's public contract end to end (G8 round trip), the
egress deny path with its audit row (G2), fail-closed refusals (G3), the
spans[]/no_span and trace conventions (G1), and the no-invented-id rule. They
are written so that gutting ``process`` to a plausible success turns them RED
(the certify control-delete bar).
"""

import asyncio

import pytest

from app.blocks.connector_messaging import (
    ConnectorMessagingBlock,
    EGRESS_CLASS,
)


def _result(block, input_data, params):
    envelope = asyncio.run(block.execute(input_data, params))
    return envelope["result"]


# -- receive ---------------------------------------------------------------


def test_receive_parses_turn_and_defers_attachment():
    block = ConnectorMessagingBlock()
    res = _result(
        block,
        {
            "payload": {
                "MessageSid": "SM-1",
                "From": "+1000",
                "Body": "hello there",
                "NumMedia": "1",
                "MediaUrl0": "https://example/media/1",
                "MediaContentType0": "image/png",
            }
        },
        {"action": "receive"},
    )
    assert res["status"] == "ok"
    turn = res["data"]["turn"]
    assert turn["message_id"] == "SM-1"
    assert turn["sender"] == "+1000"
    assert turn["body"] == "hello there"
    # Attachment is a document-ingest reference only; this block does not parse.
    assert len(turn["attachments"]) == 1
    att = turn["attachments"][0]
    assert att["kind"] == "document_ingest_ref"
    assert att["ref"] == "https://example/media/1"
    assert att["parse"] == "deferred_to_document_block"
    # spans[] present, locating the message and the attachment.
    kinds = {s["kind"] for s in res["data"]["spans"]}
    assert kinds == {"message", "attachment"}


def test_receive_without_media_has_no_attachment_but_still_spans():
    block = ConnectorMessagingBlock()
    res = _result(
        block,
        {"payload": {"MessageSid": "SM-2", "From": "+1001", "Body": "no media"}},
        {"action": "receive"},
    )
    assert res["status"] == "ok"
    assert res["data"]["turn"]["attachments"] == []
    assert [s["kind"] for s in res["data"]["spans"]] == ["message"]


def test_receive_fails_closed_on_missing_message_id():
    block = ConnectorMessagingBlock()
    res = _result(block, {"payload": {"From": "+1002", "Body": "x"}}, {"action": "receive"})
    assert res["status"] == "failed"
    assert "message id" in res["reason"]


# -- send: egress gates ----------------------------------------------------


def test_send_denied_by_empty_allowlist_writes_audit_row():
    block = ConnectorMessagingBlock()  # default allowlist is empty => deny all
    res = _result(block, {"to": "+2000", "body": "hi"}, {"action": "send"})
    assert res["status"] == "refused"
    assert res["data"]["decision"] == "DENIED"
    audit = block.audit_records()
    assert len(audit) == 1
    assert audit[0]["decision"] == "DENIED"
    assert audit[0]["action"] == "send"
    # Raw destination is not stored; only a fingerprint.
    assert audit[0]["destination_fingerprint"].startswith("dest:")
    assert "+2000" not in str(audit[0])


def test_send_denied_when_destination_not_in_allowlist():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    res = _result(block, {"to": "+9999", "body": "hi"}, {"action": "send"})
    assert res["status"] == "refused"
    assert block.audit_records()[0]["reason"] == "destination not in allowlist"


def test_send_refused_without_consent_hook():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    res = _result(block, {"to": "+3000", "body": "hi"}, {"action": "send"})
    assert res["status"] == "refused"
    assert "consent" in res["reason"]


def test_send_refused_when_consent_denied():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    block.wire_consent_hook(lambda dest, payload: False)
    res = _result(block, {"to": "+3000", "body": "hi"}, {"action": "send"})
    assert res["status"] == "refused"


def test_send_fails_closed_without_transport():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    block.wire_consent_hook(lambda dest, payload: True)
    res = _result(block, {"to": "+3000", "body": "hi"}, {"action": "send"})
    assert res["status"] == "failed"
    assert "transport" in res["reason"]


def test_send_happy_path_uses_provider_message_id():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["re:\\+3[0-9]+"]})
    block.wire_consent_hook(lambda dest, payload: True)
    block.wire_transport(lambda provider, request: {"message_id": "PROV-42"})
    res = _result(block, {"to": "+3001", "body": "hi"}, {"action": "send"})
    assert res["status"] == "ok"
    assert res["data"]["message_id"] == "PROV-42"
    assert res["data"]["spans"][0]["locator"] == "message_id:PROV-42"


def test_send_refuses_to_invent_message_id():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    block.wire_consent_hook(lambda dest, payload: True)
    block.wire_transport(lambda provider, request: {"delivered": True})  # no id
    res = _result(block, {"to": "+3000", "body": "hi"}, {"action": "send"})
    assert res["status"] == "failed"
    assert "invent" in res["reason"]


# -- trace + provider + action gates ---------------------------------------


def test_trace_one_event_per_call_redacts_body_and_records_consent():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    block.wire_consent_hook(lambda dest, payload: True)
    block.wire_transport(lambda provider, request: {"message_id": "PROV-9"})
    _result(block, {"to": "+3000", "body": "secret text"}, {"action": "send"})
    events = block.trace_events()
    assert len(events) == 1
    event = events[0]
    assert event["call"] == "send"
    assert event["egress_class"] == EGRESS_CLASS
    assert event["consent_decision"] == "granted"
    # The body never appears verbatim in the trace.
    assert "secret text" not in str(event)


def test_unknown_provider_fails_closed():
    block = ConnectorMessagingBlock(config={"provider": "nonesuch"})
    res = _result(block, {"payload": {"MessageSid": "x"}}, {"action": "receive"})
    assert res["status"] == "failed"
    assert "unsupported provider" in res["reason"]


def test_unknown_action_is_rejected():
    block = ConnectorMessagingBlock()
    res = _result(block, {}, {"action": "frobnicate"})
    assert res["status"] == "failed"
    assert "unknown action" in res["reason"]


@pytest.mark.parametrize(
    "action,expected_egress",
    [("receive", False), ("send", True), ("health", False)],
)
def test_health_reports_wiring(action, expected_egress):
    # health never sends; it reports configuration truthfully.
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["+3000"]})
    res = _result(block, {}, {"action": "health"})
    assert res["status"] == "ok"
    assert res["data"]["provider"] == "whatsapp"
    assert res["data"]["transport_wired"] is False
    assert res["data"]["allowlist_size"] == 1


@pytest.mark.parametrize("given", [12345, "hello", ["send"], None])
def test_what_is_no_record_is_refused_and_never_crashes(given):
    res = _result(ConnectorMessagingBlock(), given, {})
    assert res["status"] == "failed"
    assert "unknown action" in res["reason"]


def _ready():
    block = ConnectorMessagingBlock(config={"destination_allowlist": ["re:.*"]})
    block.wire_consent_hook(lambda destination, payload: True)
    sent = []
    block.wire_transport(lambda provider, request: sent.append(request) or {"message_id": "m-1"})
    return block, sent


@pytest.mark.parametrize("given", [{"body": "   "}, {"body": "\n\t"}, {"body": ""}, {}, {"body": 5}, {"body": ["hi"]},
                                   {"to": "  ", "body": "hi"}, {"to": ["+1000"], "body": "hi"}, {"to": 1000, "body": "hi"}])
def test_a_blank_body_or_a_destination_that_is_no_text_is_not_sent(given):
    """A body of spaces was handed over and answered ok."""
    block, sent = _ready()
    res = _result(block, {"to": "+1000", **given}, {"action": "send"})
    assert res["status"] == "failed" and res["reason"] and sent == []


def test_a_body_with_text_goes_as_it_was_written():
    block, sent = _ready()
    assert _result(block, {"to": "+1000", "body": "  hi \n"}, {"action": "send"})["status"] == "ok"
    assert sent == [{"to": "+1000", "body": "  hi \n"}]


@pytest.mark.parametrize("field,value", [
    ("MessageSid", {"id": 1}), ("MessageSid", 5), ("From", ["+1000"]), ("From", True), ("Body", {"text": "hi"}), ("Body", 7), ("timestamp", [1]),
    ("NumMedia", float("inf")), ("NumMedia", "many"), ("NumMedia", -1), ("NumMedia", {"n": 1}), ("NumMedia", True), ("MediaUrl0", ["https://x"]), ("MediaContentType0", 5),
])
def test_an_inbound_field_of_the_wrong_type_is_named_and_never_crashes(field, value):
    good = {"MessageSid": "SM-1", "From": "+1000", "Body": "hi", "NumMedia": "1", "MediaUrl0": "https://example/media/1", "MediaContentType0": "image/png"}
    res = _result(ConnectorMessagingBlock(), {"payload": {**good, field: value}}, {"action": "receive"})
    assert res["status"] == "failed" and field in res["reason"] and "turn" not in res["data"]


def test_a_stated_number_of_attachments_does_not_keep_the_block_busy():
    res = _result(ConnectorMessagingBlock(), {"payload": {"MessageSid": "SM-1", "From": "+1000", "NumMedia": 10 ** 12, "MediaUrl0": "https://example/1"}}, {"action": "receive"})
    assert res["status"] == "partial" and len(res["data"]["turn"]["attachments"]) == 1


@pytest.mark.parametrize("fields,name,held", [
    ({"Latitude": "51.5", "Longitude": "-0.12", "Label": "North gate"}, "place", {"latitude": "51.5", "longitude": "-0.12", "name": "North gate"}),
    ({"Latitude": 1.5, "Longitude": 0, "Address": "1 Quay"}, "place", {"latitude": "1.5", "longitude": "0", "address": "1 Quay"}),
    ({"ButtonText": "Yes", "ButtonPayload": "ok-7"}, "choice", {"text": "Yes", "id": "ok-7"}),
    ({"ListTitle": "Tomorrow", "ListId": "r2"}, "choice", {"text": "Tomorrow", "id": "r2"}),
    ({"ReferralSourceUrl": "https://ad.test/1", "Body": "Hi", "To": "+1", "AccountSid": "A"}, "not_read", ["ReferralSourceUrl"]),
])
def test_a_place_and_a_pressed_button_come_with_the_message(fields, name, held):
    """A message with only a place or a button came in as an empty one, and ok."""
    res = _result(ConnectorMessagingBlock(), {"payload": {"MessageSid": "SM-1", "From": "+1000", "NumMedia": "0", **fields}}, {"action": "receive"})
    assert res["status"] == "ok" and res["data"]["turn"][name] == held


@pytest.mark.parametrize("fields", [{}, {"Body": " "}, {"InteractiveData": "{}"}])
def test_a_message_of_which_nothing_is_read_says_so(fields):
    res = _result(ConnectorMessagingBlock(), {"payload": {"MessageSid": "SM-1", "From": "+1000", **fields}}, {"action": "receive"})
    assert res["status"] == "partial" and "nothing that this block reads" in res["reason"] and res["data"]["turn"].get("not_read", []) == [k for k in fields if k != "Body"]


@pytest.mark.parametrize("attachments", [["https://x.test/a.pdf"], [{"ref": "r"}]])
@pytest.mark.parametrize("beside", [True, False])
def test_attachments_in_a_send_are_refused_and_not_left_out(attachments, beside):
    call = {"action": "send", "to": "+1000", "body": "see the plan"}
    res = _result(ConnectorMessagingBlock(), call if beside else {**call, "attachments": attachments}, {"attachments": attachments} if beside else {})
    assert res["status"] == "refused" and "attachments" in res["reason"]
