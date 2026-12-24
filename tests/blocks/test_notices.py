"""notification: a notice for a person is recorded, goes by the channels the person chose, and is never called sent when it was not."""

from __future__ import annotations

import asyncio

import pytest

from app.blocks.notification import NotificationBlock, notification_hub

A = {"tenant_id": "yard"}


@pytest.fixture(autouse=True)
def nothing_is_set_up(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    for name in ("NOTIFY_WEBHOOK_URL", "SMTP_URL", "NOTIFY_SMTP_TO"):
        monkeypatch.delenv(name, raising=False)


class Line:
    """In place of the outside world: what each channel answers, and what was handed to it."""

    def __init__(self, monkeypatch):
        self.sent, self.answers = [], {}

        def on(channel):
            async def send(block, data):
                self.sent.append((channel, data))
                answer = self.answers.get(channel, True)
                if isinstance(answer, Exception):
                    raise answer
                return {"status": "success", "channel": channel, "sent": True, "message_id": f"m{len(self.sent)}"} if answer is True else dict(answer)
            return send

        for method, channel in (("_send_email", "email"), ("_send_webhook", "webhook"), ("_send_slack", "slack"), ("_send_smtp_url", "smtp"), ("_send_whatsapp", "whatsapp")):
            monkeypatch.setattr(NotificationBlock, method, on(channel))


@pytest.fixture
def line(monkeypatch):
    return Line(monkeypatch)


def run(action, block=None, params=None, **given):
    """A new block each time, as after a restart."""
    return asyncio.run((block or NotificationBlock()).execute({**A, **given}, {"action": action, **(params or {})}))["result"]


def choose(person, preferences=None, **addresses):
    out = run("set_preferences", person_id=person, **({"preferences": preferences} if preferences is not None else {}), **({"addresses": addresses} if addresses else {}))
    assert out["status"] == "success", out
    return out


def notify(person="p1", kind="price_alert", **more):
    return run("notify", person_id=person, kind=kind, message="it is at 200", **more)


def states(notice):
    return {channel: d["state"] for channel, d in notice["deliveries"].items()}


# -- what a person chose -----------------------------------------------------


def test_nothing_is_switched_on_by_itself(line):
    """The source answered every person with the same list of choices, and forgot what was sent to it."""
    out = notify()
    assert out["status"] == "success" and out["sent"] is False and line.sent == []
    assert out["notices"][0]["state"] == "recorded" and "no channel is switched on" in out["note"]
    assert "chose no channel" in run("preferences", person_id="p1")["note"]


def test_a_notice_goes_by_the_channels_of_its_kind(line):
    choose("p1", {"email": {"price_alert": True, "news": False}, "webhook": {"news": True}}, email="p1@example.com", webhook="https://p1.example/hook")
    out = notify(subject="Price")
    assert out["sent"] is True and [(c, d["to"], d["message"], d["subject"], d["event"]) for c, d in line.sent] == [("email", "p1@example.com", "it is at 200", "Price", "price_alert")]
    assert line.sent[0][1]["payload"] == {"notice_id": out["notices"][0]["notice_id"]}
    notify(kind="news")
    assert [(c, d.get("url")) for c, d in line.sent[1:]] == [("webhook", "https://p1.example/hook")]


def test_every_kind_but_one_and_a_choice_taken_away(line):
    choose("p1", {"email": True}, email="p1@example.com")
    assert choose("p1", {"email": {"news": False}})["preferences"] == {"email": {"*": True, "news": False}}
    assert notify()["sent"] is True and notify(kind="news")["notices"][0]["state"] == "recorded"
    assert choose("p1", {"email": {"news": None}})["preferences"] == {"email": {"*": True}}
    assert choose("p1", {"email": False})["preferences"] == {"email": {"*": False}}
    assert run("set_preferences", person_id="p1", addresses={"email": None})["addresses"] == {}


@pytest.mark.parametrize("given,word", [
    ({}, "preferences or addresses"), ({"preferences": {"pigeon": True}}, "by channel"), ({"preferences": {"mcp": True}}, "by channel"), ({"preferences": {"email": "yes"}}, "true or false"),
    ({"preferences": {"email": {"news": 1}}}, "true or false"), ({"addresses": {"email": "a@example.com,b@example.com"}}, "one address"), ({"addresses": {"email": "a@example.com\nBcc: b@example.com"}}, "one address"),
    ({"addresses": {"webhook": "p1.example"}}, "web address"), ({"addresses": {"slack": "x"}}, "product's one address"), ({"person_id": None, "preferences": {"email": True}}, "person_id is required")])
def test_a_choice_that_is_none_is_refused_and_changes_nothing(given, word):
    out = run("set_preferences", **{"person_id": "p1", **given})
    assert out["status"] == "error" and word in out["error"]
    assert run("preferences", person_id="p1")["preferences"] == {}


# -- not sent is not sent ----------------------------------------------------


def test_what_was_not_taken_stays_open_until_it_is_out(line):
    choose("p1", {"email": True, "slack": True}, email="p1@example.com")
    line.answers["email"] = {"status": "error", "sent": False, "error": "server is down"}
    out = notify()
    notice = out["notices"][0]
    assert (out["status"], out["sent"], notice["state"], states(notice)) == ("partial", False, "open", {"email": "failed", "slack": "sent"})
    assert notice["deliveries"]["email"]["why"] == "server is down" and "sent_at" not in notice["deliveries"]["email"]
    assert run("notices", person_id="p1", only="open")["count"] == 1

    again = run("send_open")
    assert again["still_open"] == 1 and again["notices"][0]["deliveries"]["email"]["attempts"] == 2
    line.answers["email"] = True
    done = run("send_open")
    assert (done["status"], done["still_open"], states(done["notices"][0])) == ("success", 0, {"email": "sent", "slack": "sent"})
    assert "why" not in done["notices"][0]["deliveries"]["email"]
    assert run("send_open")["count"] == 0 and [c for c, _ in line.sent].count("slack") == 1  # what was out is not sent again


@pytest.mark.parametrize("channel,word", [("email", "no address"), ("whatsapp", "no address"), ("smtp", "no address"), ("webhook", "NOTIFY_WEBHOOK_URL not set")])
def test_with_nowhere_to_send_it_stays_open_and_the_outbox_stays_empty(line, channel, word):
    choose("p1", {channel: True})
    out = notify()
    assert out["notices"][0]["state"] == "open" and word in out["notices"][0]["deliveries"][channel]["why"] and line.sent == []
    assert run("outbox")["count"] == 0
    if channel != "webhook":
        return
    choose("p1", webhook="https://p1.example/hook")
    assert run("send_open")["still_open"] == 0


def test_one_that_may_be_out_is_not_sent_twice_until_somebody_looked(line):
    choose("p1", {"email": True}, email="p1@example.com")
    line.answers["email"] = RuntimeError("the program stopped")
    notice = notify()["notices"][0]
    assert states(notice) == {"email": "sending"} and notice["state"] == "open"
    line.answers["email"] = True
    out = run("send_open")
    assert out["status"] == "partial" and [u["notice_id"] for u in out["unsure"]] == [notice["notice_id"]] and len(line.sent) == 1
    asked = {"notice_id": notice["notice_id"], "channel": "email"}
    assert "was_sent is required" in run("settle", **asked)["error"]
    assert states(run("settle", **asked, was_sent=False)["notices"][0]) == {"email": "failed"}
    assert run("send_open")["still_open"] == 0 and len(line.sent) == 2
    assert "only one that may be out" in run("settle", **asked, was_sent=True)["error"]


def test_a_channel_switched_off_meanwhile_is_not_used(line):
    choose("p1", {"email": True}, email="p1@example.com")
    line.answers["email"] = {"sent": False, "error": "down"}
    notify()
    choose("p1", {"email": False})
    line.answers["email"] = True
    out = run("send_open")
    assert states(out["notices"][0]) == {"email": "switched_off"} and out["notices"][0]["state"] == "recorded" and len(line.sent) == 1


def test_two_callers_at_once_send_it_once(line):
    choose("p1", {"email": True}, email="p1@example.com")
    line.answers["email"] = {"sent": False, "error": "down"}
    notify()
    line.answers["email"] = True

    async def both():
        await asyncio.gather(*(NotificationBlock().execute(dict(A), {"action": "send_open"}) for _ in range(5)))

    asyncio.run(both())
    assert len(line.sent) == 2


# -- for whom ----------------------------------------------------------------


def test_everyone_who_switched_the_kind_on_and_nobody_else(line):
    for person in ("p1", "p2", "p3"):
        choose(person, {"email": {"market_move": person != "p2"}}, email=f"{person}@example.com")
    asyncio.run(NotificationBlock().execute({"tenant_id": "road", "person_id": "x", "preferences": {"email": True}, "addresses": {"email": "x@example.com"}}, {"action": "set_preferences"}))
    out = run("notify", everyone=True, kind="market_move", message="m")
    assert [d["to"] for _, d in line.sent] == ["p1@example.com", "p3@example.com"] and out["count"] == 2
    assert "nobody switched" in run("notify", everyone=True, kind="other", message="m")["note"]


def test_the_program_may_name_the_channel_and_the_address(line):
    out = notify(channels=["email"], to="desk@example.com")
    assert out["sent"] is True and line.sent[0][1]["to"] == "desk@example.com"
    for wrong, word in (({"channels": ["mcp"]}, "channels must be"), ({"to": "a@example.com"}, "one channel"), ({"channels": ["email", "slack"], "to": "a@example.com"}, "one channel")):
        assert word in notify(**wrong)["error"]
    held = run("notify", params={"channels": ["email"]}, person_id="p1", kind="k", message="m", channels=["slack"])
    assert "channels" in held["error"] and len(line.sent) == 1


@pytest.mark.parametrize("given,word", [
    ({"kind": "k", "message": "m"}, "for whom"), ({"kind": "k", "message": "m", "person_id": "p", "everyone": True}, "for whom"), ({"person_id": "p", "message": "m"}, "kind is required"),
    ({"person_id": "p", "kind": "k"}, "message is required"), ({"person_id": "p", "kind": "k", "message": "  "}, "message is required"), ({"person_ids": [], "kind": "k", "message": "m"}, "person_ids"),
    ({"person_id": "p", "kind": "k", "message": "m", "payload": {"a": float("nan")}}, "plain values")])
def test_what_is_missing_is_asked_for_by_name(given, word):
    out = run("notify", **given)
    assert out["status"] == "error" and word in out["error"], out


# -- the list ----------------------------------------------------------------


def test_the_list_what_was_read_and_whose_it_is(line):
    first, second = (notify(kind=k)["notices"][0]["notice_id"] for k in ("a", "b"))
    notify("p2")
    out = run("notices", person_id="p1")
    assert [n["notice_id"] for n in out["notices"]] == [second, first] and (out["count"], out["unread"]) == (2, 2)
    read = run("mark_read", person_id="p1", notice_id=first)["read"][first]
    assert run("mark_read", person_id="p1", notice_ids=[first, "none"])["read"][first] == read  # the first time stays
    assert [n["notice_id"] for n in run("notices", person_id="p1", only="unread")["notices"]] == [second]
    assert "no notice" in run("mark_read", person_id="p2", notice_id=first)["error"]
    assert run("mark_read", person_id="p1", all=True)["count"] == 2 and run("notices", person_id="p1", only="unread")["count"] == 0
    assert run("notices", everyone=True)["count"] == 3 and "person_id is required" in run("notices")["error"]


def test_customers_are_apart(line):
    notice = notify()["notices"][0]["notice_id"]
    for action, more in (("mark_read", {"person_id": "p1", "notice_id": notice}), ("send_open", {"notice_id": notice}), ("settle", {"notice_id": notice, "channel": "email", "was_sent": True})):
        assert run(action, **{**more, "tenant_id": "road"})["status"] == "error", action
    assert run("notices", tenant_id="road", person_id="p1")["count"] == 0


def test_what_went_out_is_counted_by_day_and_channel(line):
    choose("p1", {"email": True, "slack": True}, email="p1@example.com")
    notify()
    line.answers["slack"] = {"sent": False, "error": "down"}
    notify()
    out = run("usage")
    assert out["sent_by_channel"] == {"email": 2, "slack": 1} and list(out["days"].values()) == [{"email": 2, "slack": 1}]
    assert run("usage", end="2020-01-01")["count"] == 0 and "start must be a date" in run("usage", start="May")["error"]


def test_old_notices_that_are_done_make_room_and_an_open_one_never_does(line, monkeypatch):
    monkeypatch.setattr(NotificationBlock, "NOTICE_LIMIT", 2)
    choose("p1", {"webhook": {"open": True}})
    kept = notify(kind="open")["notices"][0]["notice_id"]
    first = notify(kind="a")["notices"][0]["notice_id"]
    out = notify(kind="b")
    left = [n["notice_id"] for n in run("notices", person_id="p1")["notices"]]
    assert out["oldest_dropped"] == 1 and kept in left and first not in left


def test_the_program_hears_of_a_notice_whose_it_is_and_not_what_it_says(line):
    """The source told every page that was open of every alert."""
    heard = []
    notification_hub.subscribe("notice.raised", heard.append)
    try:
        notify()
    finally:
        notification_hub.unsubscribe("notice.raised", heard.append)
    assert [(e.payload["tenant_id"], e.payload["person_id"]) for e in heard] == [("yard", "p1")] and "200" not in str(heard)


# -- whatsapp ----------------------------------------------------------------


def _with_messaging(transport):
    from app.blocks.connector_messaging import ConnectorMessagingBlock

    messaging = ConnectorMessagingBlock(config={"destination_allowlist": ["+15550100"]})
    messaging.wire_consent_hook(lambda destination, payload: True)
    if transport:
        messaging.wire_transport(transport)
    block = NotificationBlock()
    block.wire("connector_messaging", messaging)
    return block


def test_whatsapp_goes_through_the_block_that_holds_consent_and_provider():
    given = {"channel": "whatsapp", "to": "+15550100", "message": "hi"}
    sent = []
    out = run("send", _with_messaging(lambda provider, request: sent.append(request) or {"sid": "SM1"}), **given)
    assert (out["status"], out["sent"], out["message_id"]) == ("success", True, "SM1") and len(sent) == 1
    for block, more in ((_with_messaging(None), {}), (_with_messaging(lambda p, r: {"sid": "SM2", "status": "failed"}), {}), (_with_messaging(lambda p, r: {}), {}),
                        (_with_messaging(lambda p, r: {"sid": "SM3"}), {"to": "+15550199"})):
        out = run("send", block, **{**given, **more})
        assert out["sent"] is False and out["status"] == "error" and out["error"].startswith("whatsapp: "), out
    assert "one number" in run("send", channel="whatsapp", message="hi")["error"]
