"""context_broker: works standalone (memory resolved from the Store
registry), what set writes get reads back, refusals are errors."""

import asyncio
import sys

import pytest

from app.blocks.context_broker import ContextBrokerBlock


@pytest.fixture(autouse=True)
def standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


def test_set_then_get_round_trip_standalone():
    block = ContextBrokerBlock()
    env = _exec(block, {"session_id": "s1", "key": "project", "value": "tower-B"}, action="set")
    assert env["status"] == "success", env
    _exec(block, {"session_id": "s1", "key": "phase", "value": 2}, action="set_context")
    got = _exec(block, {"session_id": "s1"}, action="get")
    assert got["status"] == "success"
    assert got["result"]["memory"] == {"project": "tower-B", "phase": 2}
    assert got["result"]["context"]["memory"] == {"project": "tower-B", "phase": 2}


def test_merge_and_clear():
    block = ContextBrokerBlock()
    _exec(block, {"session_id": "s", "key": "a", "value": 1}, action="set")
    merged = _exec(block, {"session_id": "s", "updates": {"b": 2}}, action="merge")
    assert merged["result"]["memory"] == {"a": 1, "b": 2}
    assert _exec(block, {"session_id": "s"}, action="clear")["result"]["cleared"] is True
    assert _exec(block, {"session_id": "s"}, action="get")["result"]["memory"] == {}


def test_sessions_are_isolated():
    block = ContextBrokerBlock()
    _exec(block, {"session_id": "a", "key": "k", "value": "A"}, action="set")
    assert _exec(block, {"session_id": "b"}, action="get")["result"]["memory"] == {}


def test_uses_platform_memory_when_injected():
    from app.blocks.memory import MemoryBlock

    memory = MemoryBlock(None, {})
    block = ContextBrokerBlock()
    block.set_platform({}, {}, lambda cls: cls(), memory_fn=lambda: memory)
    _exec(block, {"session_id": "p", "key": "k", "value": "v"}, action="set")
    assert asyncio.run(memory.process({"action": "get", "key": "ctx:p:memory"}))["value"] == {"k": "v"}


@pytest.mark.parametrize("payload,params", [
    ({"session_id": "s"}, {"action": "explode"}),
    ({"session_id": "s"}, {}),
    ("s", {"action": "get"}),
    (5, {"action": "get"}),
    ({}, {"action": "get"}),
    ({"session_id": 3}, {"action": "get"}),
    ({"session_id": "s", "value": 1}, {"action": "set"}),
    ({"session_id": "s", "key": "k"}, {"action": "set"}),
    ({"session_id": "s", "updates": [1]}, {"action": "merge"}),
    ({"session_id": "s", "key": "k", "value": 1, "ttl": -1}, {"action": "set"}),
])
def test_refusals(payload, params):
    env = _exec(ContextBrokerBlock(), payload, **params)
    assert env["status"] == "error", env
