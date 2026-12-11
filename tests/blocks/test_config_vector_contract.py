"""config and vector: constructible with no arguments (the Store adapter's
call), refusals are error envelopes, no fake backends."""

import asyncio
import sys

import pytest

from app.blocks.config import ConfigBlock
from app.blocks.vector import VectorBlock


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


@pytest.mark.parametrize("cls", [ConfigBlock, VectorBlock])
def test_constructs_with_no_arguments(cls):
    block = cls()
    assert block.name in ("config", "vector")


@pytest.mark.parametrize("cls", [ConfigBlock, VectorBlock])
def test_platform_construction_still_works(cls):
    block = cls(hal_block=None, config={})
    assert block.config is not None


# -- config ------------------------------------------------------------------

def test_config_get_set_round_trip():
    block = ConfigBlock()
    env = _exec(block, {"block": "chat", "key": "max_tokens", "value": 99}, action="set")
    assert env["status"] == "success"
    assert _exec(block, {"block": "chat"}, action="get")["result"]["max_tokens"] == 99


def test_config_get_of_unknown_block_is_an_error_not_empty():
    env = _exec(ConfigBlock(), {"block": "no_such_block"}, action="get")
    assert env["status"] == "error"


@pytest.mark.parametrize("payload,action", [
    ({}, "get"), ({"block": "chat"}, "set"), ({"block": "chat", "key": "k"}, "set"),
    ({}, "explode"), ("text", "get"), (5, "get_all"),
])
def test_config_refusals(payload, action):
    assert _exec(ConfigBlock(), payload, action=action)["status"] == "error"


def test_config_defaults_do_not_advertise_fake_backends():
    configs = ConfigBlock().configs
    assert configs["vector"]["backend"] in VectorBlock.BACKENDS


# -- vector ------------------------------------------------------------------

def test_vector_add_search_get_count_delete():
    block = VectorBlock()
    add = _exec(block, {"text": "steel beam load", "id": "d1"}, action="add")
    assert add["status"] == "success", add
    assert add["result"]["embedding"] in ("hash_fallback",) or add["result"]["embedding"].startswith("model:")
    found = _exec(block, {"query": "steel beam load", "top_k": 3}, action="search")["result"]
    assert found["results"][0]["id"] == "d1"
    assert found["results"][0]["score"] == pytest.approx(1.0)
    assert _exec(block, {"id": "d1"}, action="get")["result"]["text"] == "steel beam load"
    assert _exec(block, {}, action="count")["result"]["count"] == 1
    assert _exec(block, {"id": "d1"}, action="delete")["result"]["deleted"] is True
    assert _exec(block, {"id": "d1"}, action="get")["status"] == "error"


def test_vector_collections_are_separate():
    block = VectorBlock()
    _exec(block, {"text": "a", "id": "x"}, action="add", collection="one")
    assert _exec(block, {}, action="count", collection="one")["result"]["count"] == 1
    assert _exec(block, {}, action="count", collection="two")["result"]["count"] == 0


def test_vector_memory_backend_standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    block = VectorBlock()
    env = _exec(block, {"text": "pump curve", "id": "m1"}, action="add", backend="memory")
    assert env["status"] == "success", env
    res = _exec(block, {"query": "pump curve"}, action="search", backend="memory")["result"]
    assert [r["id"] for r in res["results"]] == ["m1"]
    assert _exec(block, {}, action="count", backend="memory")["result"]["count"] == 1


@pytest.mark.parametrize("payload,action,params", [
    ({}, "add", {}),
    ({"text": ""}, "add", {}),
    ({}, "search", {}),
    ({"query": "q", "top_k": 0}, "search", {}),
    ({}, "get", {}),
    ({"id": "nope"}, "get", {}),
    ({}, "explode", {}),
    ({"text": "x"}, "add", {"backend": "chroma"}),
    (7, "add", {}),
])
def test_vector_refusals(payload, action, params):
    env = _exec(VectorBlock(), payload, action=action, **params)
    assert env["status"] == "error", env
