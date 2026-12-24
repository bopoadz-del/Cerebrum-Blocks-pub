"""Tests for the memory_thread block.

Exercise thread-scoped write/read/list, provenance + retention labelling, taint
propagation across loads (G5), figure citability (a figure is uncitable without
a span-reference citation), the spans/no_span convention, and fail-closed
validation. Gutting ``process`` to a plausible success turns these RED.
"""

import asyncio

import pytest

from app.blocks.memory_thread import MemoryThreadBlock


def _result(block, input_data, params):
    return asyncio.run(block.execute(input_data, params))["result"]


def _write(block, thread_id="t1", content="x", category="user_input", retention="session", **extra):
    payload = {
        "thread_id": thread_id,
        "content": content,
        "provenance_category": category,
        "retention_rule": retention,
    }
    payload.update(extra)
    return _result(block, payload, {"action": "write"})


# -- write + provenance/retention ------------------------------------------


def test_write_stores_item_with_labels():
    block = MemoryThreadBlock()
    res = _write(block, category="user_input", retention="session")
    assert res["status"] == "ok"
    item = res["data"]["item"]
    assert item["provenance_category"] == "user_input"
    assert item["retention_rule"] == "session"
    assert item["tainted"] is False
    assert res["data"]["spans"][0]["kind"] == "memory_item"


@pytest.mark.parametrize("category", ["bogus", None])
def test_write_rejects_unknown_provenance(category):
    block = MemoryThreadBlock()
    res = _write(block, category=category)
    assert res["status"] == "failed"
    assert "provenance_category" in res["reason"]


@pytest.mark.parametrize("retention", ["forever", None])
def test_write_rejects_unknown_retention(retention):
    block = MemoryThreadBlock()
    res = _write(block, retention=retention)
    assert res["status"] == "failed"
    assert "retention_rule" in res["reason"]


def test_write_needs_thread_and_content():
    block = MemoryThreadBlock()
    assert _result(block, {"content": "x", "provenance_category": "user_input", "retention_rule": "session"}, {"action": "write"})["status"] == "failed"
    assert _result(block, {"thread_id": "t1", "provenance_category": "user_input", "retention_rule": "session"}, {"action": "write"})["status"] == "failed"


# -- taint propagation (G5) ------------------------------------------------


def test_protected_item_is_tainted():
    block = MemoryThreadBlock()
    res = _write(block, category="protected", retention="durable")
    assert res["data"]["item"]["tainted"] is True


def test_taint_propagates_from_protected_source():
    block = MemoryThreadBlock()
    prot = _write(block, category="protected", retention="durable")["data"]["item"]["item_id"]
    derived = _write(block, category="derived", derived_from=[prot])["data"]["item"]
    assert derived["tainted"] is True
    assert "derived from" in derived["taint_reason"]


def test_taint_persists_across_a_later_read():
    block = MemoryThreadBlock()
    prot = _write(block, category="protected", retention="durable")["data"]["item"]["item_id"]
    derived_id = _write(block, category="derived", derived_from=[prot])["data"]["item"]["item_id"]
    # A later turn reads the derived item; the taint label is still set.
    later = _result(block, {"thread_id": "t1", "item_id": derived_id}, {"action": "read"})
    assert later["data"]["items"][0]["tainted"] is True


def test_derived_from_across_threads_is_refused():
    block = MemoryThreadBlock()
    prot = _write(block, thread_id="t1", category="protected", retention="durable")["data"]["item"]["item_id"]
    res = _write(block, thread_id="t2", category="derived", derived_from=[prot])
    assert res["status"] == "failed"
    assert "another thread" in res["reason"]


def test_derived_from_unknown_item_is_refused():
    block = MemoryThreadBlock()
    res = _write(block, category="derived", derived_from=["mem-999"])
    assert res["status"] == "failed"
    assert "unknown item" in res["reason"]


# -- figure citability -----------------------------------------------------


def test_figure_without_citation_is_uncitable():
    block = MemoryThreadBlock()
    res = _write(block, category="derived", is_figure=True)
    assert res["data"]["item"]["is_figure"] is True
    assert res["data"]["item"]["uncitable"] is True


def test_figure_with_span_reference_is_citable():
    block = MemoryThreadBlock()
    res = _write(block, category="retrieved", retention="durable", is_figure=True, citation="doc:A#p3-span12")
    assert res["data"]["item"]["uncitable"] is False
    assert res["data"]["item"]["citation"] == "doc:A#p3-span12"


def test_blank_citation_does_not_make_a_figure_citable():
    block = MemoryThreadBlock()
    res = _write(block, category="derived", is_figure=True, citation="   ")
    assert res["data"]["item"]["uncitable"] is True
    assert res["data"]["item"]["citation"] is None


def test_read_partitions_citable_and_uncitable_figures():
    block = MemoryThreadBlock()
    bad = _write(block, category="derived", is_figure=True)["data"]["item"]["item_id"]
    good = _write(block, category="retrieved", retention="durable", is_figure=True, citation="doc:B#span1")["data"]["item"]["item_id"]
    res = _result(block, {"thread_id": "t1"}, {"action": "read"})
    assert res["data"]["citable_figures"] == [good]
    assert res["data"]["uncitable_figures"] == [bad]


# -- list + health + unknown action ----------------------------------------


def test_list_counts_tainted():
    block = MemoryThreadBlock()
    _write(block, category="user_input")
    _write(block, category="protected", retention="durable")
    res = _result(block, {"thread_id": "t1"}, {"action": "list"})
    assert res["status"] == "ok"
    assert res["data"]["count"] == 2
    assert res["data"]["tainted_count"] == 1


def test_list_and_read_need_thread_id():
    block = MemoryThreadBlock()
    assert _result(block, {}, {"action": "list"})["status"] == "failed"
    assert _result(block, {}, {"action": "read"})["status"] == "failed"


def test_unknown_action_fails_closed():
    block = MemoryThreadBlock()
    res = _result(block, {}, {"action": "frobnicate"})
    assert res["status"] == "failed"
    assert "unknown action" in res["reason"]


# -- kept in a file ---------------------------------------------------------


def _say(block, action, **fields):
    return asyncio.run(block.execute(fields, {"action": action}))["result"]


def _item(content, thread="t1", rule="durable", **more):
    return {"thread_id": thread, "content": content, "provenance_category": "user_input", "retention_rule": rule, **more}


def test_memory_survives_a_restart_with_its_labels(tmp_path):
    path = str(tmp_path / "deep" / "memory.db")
    first = MemoryThreadBlock(config={"store_path": path})
    said = _say(first, "write", **_item({"name": "Zoë", "rooms": [1, 2]}, tainted=True))
    assert said["data"]["durable"] is True
    first.close()

    second = MemoryThreadBlock(config={"store_path": path})
    item = _say(second, "read", thread_id="t1")["data"]["items"][0]
    assert item["content"] == {"name": "Zoë", "rooms": [1, 2]} and item["tainted"] is True
    assert _say(second, "write", **_item("next", derived_from=[item["item_id"]]))["data"]["item"]["tainted"] is True


def test_in_memory_it_says_it_is_not_durable():
    assert _say(MemoryThreadBlock(), "write", **_item("hello"))["data"]["durable"] is False


def test_nothing_is_not_remembered():
    block = MemoryThreadBlock()
    for empty in (None, "", "   ", [], {}, object(), float("nan")):
        assert _say(block, "write", **_item(empty))["status"] == "failed", empty
    assert block.items() == []
    assert _say(block, "write", **_item(0))["status"] == "ok"


def test_forget_deletes_one_thread_or_one_rule_and_no_other():
    block = MemoryThreadBlock()
    for thread, rule in (("t1", "session"), ("t1", "durable"), ("t2", "session")):
        _say(block, "write", **_item("x", thread, rule))
    assert _say(block, "forget", thread_id="t1", retention_rule="session")["data"]["forgotten"] == 1
    assert _say(block, "list", thread_id="t1")["data"]["count"] == 1
    assert _say(block, "forget", thread_id="t1")["data"]["forgotten"] == 1
    assert _say(block, "list", thread_id="t2")["data"]["count"] == 1
    assert _say(block, "forget")["status"] == "failed"
    assert _say(block, "forget", thread_id="t2", retention_rule="all")["status"] == "failed"


def test_the_adapter_finds_on_the_next_call_what_it_stored(tmp_path, monkeypatch):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("adapter_memory_thread", Path(__file__).resolve().parents[2] / "block_registry" / "memory_thread" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert module.run(action="write", input=_item("hello"))["status"] == "ok"
    assert module.run(action="read", input={"thread_id": "t1"})["data"]["items"][0]["content"] == "hello"


# -- what a model proposes waits for the person ------------------------------


def _adapter(monkeypatch, folder):
    import importlib.util
    from pathlib import Path

    monkeypatch.setenv("DATA_DIR", str(folder))
    spec = importlib.util.spec_from_file_location("adapter_memory_thread", Path(__file__).resolve().parents[2] / "block_registry" / "memory_thread" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


@pytest.fixture
def say(tmp_path, monkeypatch):
    """Through the adapter: a new block for each call. ``model`` is what the model wrote, the rest is the program's."""
    run = _adapter(monkeypatch, tmp_path)

    def call(action, model=None, **program):
        return run(action=action, input=model or {}, **program)

    return call


def _wish(content, key=None, **more):
    return {"thread_id": "t1", "content": content, "provenance_category": "user_input", "retention_rule": "durable", **({"key": key} if key else {}), **more}


def test_a_proposal_is_no_memory_until_the_person_confirms_it(say):
    asked = say("propose", _wish("prefers tea", "drink"), person_id="p1")["data"]
    proposal = asked["proposal"]["proposal_id"]
    assert asked["remembered"] is False and asked["proposal"]["expires_at"] is None
    assert say("read", thread_id="t1")["data"]["items"] == []
    assert say("health")["data"]["proposals_pending"] == 1
    assert say("propose", _wish("prefers tea", "drink"), person_id="p1")["data"]["already_waiting"] is True
    assert [p["content"] for p in say("pending", thread_id="t1", person_id="p1")["data"]["proposals"]] == ["prefers tea"]
    said = say("confirm", person_id="p1", proposal_id=proposal)["data"]
    assert said["item"]["confirmed_by"] == "p1" and said["item"]["version"] == 1 and "replaces" not in said
    assert [i["content"] for i in say("read", thread_id="t1")["data"]["items"]] == ["prefers tea"]
    again = say("confirm", person_id="p1", proposal_id=proposal)
    assert again["status"] == "failed" and "is confirmed" in again["reason"]
    assert say("pending", thread_id="t1", person_id="p1")["data"]["count"] == 0


def test_the_model_does_not_confirm_its_own_wish(say, tmp_path, monkeypatch):
    run = _adapter(monkeypatch, tmp_path)
    proposal = say("propose", _wish("x"), person_id="p1")["data"]["proposal"]["proposal_id"]
    with pytest.raises(RuntimeError, match="action is not said there"):
        run(input={"action": "confirm", "person_id": "p1", "proposal_id": proposal}, person_id="p1")
    with pytest.raises(RuntimeError, match="person_id is not said there"):
        run(input={"person_id": "p1", "proposal_id": proposal}, action="confirm")
    with pytest.raises(RuntimeError, match="action is said beside the input and differently"):
        run(input={"action": "confirm", "proposal_id": proposal}, action="propose", person_id="p1")
    with pytest.raises(RuntimeError, match="person_id"):
        run(input={"person_id": "p2", "proposal_id": proposal}, action="confirm", person_id="p1")
    assert say("read", thread_id="t1")["data"]["items"] == []


def test_nobody_else_confirms_or_sees_it(say):
    proposal = say("propose", _wish("x"), person_id="p1")["data"]["proposal"]["proposal_id"]
    for action in ("confirm", "reject"):
        told = say(action, person_id="administrator", proposal_id=proposal)
        assert told["status"] == "failed" and "no proposal" in told["reason"] and "p1" not in told["reason"]
    assert "no proposal" in say("confirm", person_id="p1", proposal_id=proposal, thread_id="t2")["reason"]
    assert say("pending", thread_id="t1", person_id="administrator")["data"]["proposals"] == []
    for none in ("prop-99", "mem-1", "prop-", "1", "prop-1 OR 1=1"):
        assert "no proposal" in say("confirm", person_id="p1", proposal_id=none)["reason"]
    assert say("confirm", person_id="p1", proposal_id=proposal)["status"] == "ok"


def test_rejected_or_out_of_time_it_is_not_remembered_and_its_content_goes(say, tmp_path, monkeypatch):
    import sqlite3

    from app.blocks import memory_thread

    at = {"now": 1000.0}
    monkeypatch.setattr(memory_thread, "_now", lambda: at["now"])
    one = say("propose", _wish("one"), person_id="p1")["data"]["proposal"]["proposal_id"]
    two = say("propose", _wish("two"), person_id="p1", expires_in_seconds=60)["data"]["proposal"]
    assert two["expires_at"] == "1970-01-01T00:17:40+00:00"  # 1060 seconds: 17 minutes 40
    assert say("reject", person_id="p1", proposal_id=one, reason="not so")["data"] ["state"] == "rejected"
    at["now"] = 1060.0
    late = say("confirm", person_id="p1", proposal_id=two["proposal_id"])
    assert late["status"] == "failed" and "is expired" in late["reason"]
    assert say("read", thread_id="t1")["data"]["items"] == []
    with sqlite3.connect(tmp_path / "memory_thread.db") as db:
        assert db.execute("SELECT state, item, reason FROM memory_thread_proposals ORDER BY number").fetchall() == [("rejected", None, "not so"), ("expired", None, None)]
    for wrong in (0, -1, "soon", True):
        assert "expires_in_seconds" in say("propose", _wish("z"), person_id="p1", expires_in_seconds=wrong)["reason"]


def test_the_earlier_value_stays_as_history(say):
    for city in ("Oslo", "Lima"):
        proposal = say("propose", _wish(city, "city"), person_id="p1")["data"]["proposal"]
        said = say("confirm", person_id="p1", proposal_id=proposal["proposal_id"])["data"]
    assert proposal["replaces"]["content"] == "Oslo" and said["replaces"]["content"] == "Oslo" and said["item"]["version"] == 2
    say("write", _wish("other", "drink"))
    now = say("read", thread_id="t1")["data"]
    assert [i["content"] for i in now["items"]] == ["Lima", "other"] and now["replaced_not_shown"] == 1
    past = say("read", thread_id="t1", history=True)["data"]["items"]
    assert [(i["content"], i["version"], i["replaced_by"]) for i in past] == [("Oslo", 1, "mem-2"), ("Lima", 2, None), ("other", 1, None)]
    assert say("list", thread_id="t1")["data"]["count"] == 2
    assert say("write", _wish("Rome", "city"))["data"]["item"]["version"] == 3
    say("propose", _wish("w"), person_id="p1")
    assert say("forget", thread_id="t1")["data"] ["forgotten"] == 4
    assert say("health")["data"]["proposals_pending"] == 0


def test_secrets_are_left_out_at_every_depth_and_named(say):
    content = {"site": "north", "logins": [{"user": "u", "accessToken": "a"}, {"API_KEY": "b"}], "secretary": "Ms Li", "tokens_used": 5}
    told = say("propose", _wish(content), person_id="p1")["data"]
    assert told["left_out"] == ["logins[0].accessToken", "logins[1].API_KEY"]
    assert told["proposal"]["content"] == {"site": "north", "logins": [{"user": "u"}, {}], "secretary": "Ms Li", "tokens_used": 5}
    assert "only secrets" in say("propose", _wish({"password": "x"}), person_id="p1")["reason"]


def test_only_the_keys_the_product_declares(say, tmp_path, monkeypatch):
    assert say("propose", _wish("a", "city"), person_id="p1", allowed_keys=["city"])["status"] == "ok"
    assert "'debts' is not among" in say("propose", _wish("a", "debts"), person_id="p1", allowed_keys=["city"])["reason"]
    assert "a key is needed" in say("propose", _wish("a"), person_id="p1", allowed_keys=["city"])["reason"]
    with pytest.raises(RuntimeError, match="allowed_keys is the program's"):
        _adapter(monkeypatch, tmp_path)(action="propose", person_id="p1", input=_wish("a", "debts", allowed_keys=["debts"]))
    with pytest.raises(RuntimeError, match="allowed_keys"):
        _adapter(monkeypatch, tmp_path)(action="propose", person_id="p1", allowed_keys=["city"], input=_wish("a", "debts", allowed_keys=["debts"]))


def test_a_confirmed_item_keeps_its_taint_and_its_missing_citation(say):
    source = say("write", _wish("s", provenance_category="protected"))["data"]["item"]["item_id"]
    proposal = say("propose", _wish("costs 400", derived_from=[source]), person_id="p1")["data"]["proposal"]
    assert proposal["tainted"] is True and proposal["uncitable"] is True
    item = say("confirm", person_id="p1", proposal_id=proposal["proposal_id"])["data"]["item"]
    assert item["tainted"] is True and "derived from" in item["taint_reason"] and item["uncitable"] is True


def test_of_many_confirming_at_once_one_does(say):
    from concurrent.futures import ThreadPoolExecutor

    proposal = say("propose", _wish("x", "k"), person_id="p1")["data"]["proposal"]["proposal_id"]
    with ThreadPoolExecutor(8) as many:
        told = list(many.map(lambda _: say("confirm", person_id="p1", proposal_id=proposal)["status"], range(8)))
    assert sorted(told) == ["failed"] * 7 + ["ok"]
    assert say("list", thread_id="t1", history=True)["data"]["count"] == 1


def test_a_file_from_before_there_were_keys_is_read_and_written_on(tmp_path):
    import sqlite3

    path = tmp_path / "old.db"
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE memory_thread_items (number INTEGER PRIMARY KEY AUTOINCREMENT, thread_id TEXT NOT NULL, content TEXT NOT NULL, "
                   "provenance_category TEXT NOT NULL, retention_rule TEXT NOT NULL, tainted INTEGER NOT NULL, taint_reason TEXT, "
                   "is_figure INTEGER NOT NULL, citation TEXT, uncitable INTEGER NOT NULL, created_at TEXT NOT NULL)")
        db.execute("INSERT INTO memory_thread_items VALUES (7, 't1', '\"old\"', 'user_input', 'durable', 0, NULL, 0, NULL, 0, '2026-01-01T00:00:00+00:00')")
    for _ in range(2):  # and it can be opened again
        block = MemoryThreadBlock(config={"store_path": str(path)})
        item = _say(block, "read", thread_id="t1")["data"]["items"][0]
        assert (item["item_id"], item["content"], item["version"]) == ("mem-7", "old", None)
        block.close()
