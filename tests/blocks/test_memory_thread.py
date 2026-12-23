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
