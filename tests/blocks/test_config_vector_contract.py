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


# -- vector: caller-supplied embeddings; manifest and code agree -------------

import json
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[2]


def test_vector_add_and_search_with_caller_embeddings():
    block = VectorBlock()
    for doc_id, vec in (("north", [1.0, 0.0, 0.0]), ("east", [0.0, 1.0, 0.0]),
                        ("north_east", [0.7, 0.7, 0.0])):
        env = _exec(block, {"id": doc_id, "embedding": vec}, action="add")
        assert env["status"] == "success", env
        assert env["result"]["embedding"] == "caller" and env["result"]["vector_dim"] == 3
    found = _exec(block, {"embedding": [0.9, 0.1, 0.0], "top_k": 2, "threshold": 0.0},
                  action="search")
    assert found["status"] == "success", found
    assert [r["id"] for r in found["result"]["results"]] == ["north", "north_east"]
    got = _exec(block, {"id": "east"}, action="get")["result"]
    assert got["vector"] == [0.0, 1.0, 0.0] and got["embedding"] == "caller"


def test_vector_caller_embedding_with_text_keeps_both():
    block = VectorBlock()
    env = _exec(block, {"text": "pump curve", "embedding": [0.2, 0.4]}, action="add")
    assert env["status"] == "success", env
    got = _exec(block, {"id": env["result"]["id"]}, action="get")["result"]
    assert got["text"] == "pump curve" and got["vector"] == [0.2, 0.4]


@pytest.mark.parametrize("action", ["add", "search", "get", "delete", "count"])
@pytest.mark.parametrize("payload", ["steel beam load", "doc_123", [0.5, 0.5, 0.1], 7])
def test_vector_input_that_is_not_an_object_is_refused_not_stored(payload, action):
    # The declared input is a JSON object; a bare string or list is the wrong
    # type -- refused, never guessed into 'text', 'id', 'query' or 'embedding'.
    block = VectorBlock()
    env = _exec(block, payload, action=action)
    assert env["status"] == "error", env
    assert "input must be an object" in env["result"]["error"]
    assert _exec(block, {}, action="count")["result"]["count"] == 0


def test_vector_json_text_of_an_object_is_that_object():
    block = VectorBlock()
    env = _exec(block, '{"text": "pump curve", "id": "p1"}', action="add")
    assert env["status"] == "success" and env["result"]["id"] == "p1"
    assert _exec(block, {"id": "p1"}, action="get")["result"]["text"] == "pump curve"


@pytest.mark.parametrize("payload,action", [
    ({"embedding": []}, "add"),
    ({"embedding": ["a", 1]}, "add"),
    ({"embedding": [0, 0, 0]}, "add"),
    ({"embedding": [float("nan"), 1.0]}, "add"),
    ({"embedding": "1,2"}, "search"),
])
def test_vector_malformed_embeddings_are_refused(payload, action):
    assert _exec(VectorBlock(), payload, action=action)["status"] == "error"


def test_vector_dimension_mismatch_is_refused_not_scored_zero():
    block = VectorBlock()
    _exec(block, {"id": "a", "embedding": [1.0, 0.0, 0.0]}, action="add")
    bad_add = _exec(block, {"id": "b", "embedding": [1.0, 0.0]}, action="add")
    assert bad_add["status"] == "error" and "dimension" in bad_add["result"]["error"]
    bad_query = _exec(block, {"query": "text against caller vectors"}, action="search")
    assert bad_query["status"] == "error" and "dimension" in bad_query["result"]["error"]


def test_vector_action_defaults_to_the_declared_default():
    manifest = json.loads((_ROOT / "block_registry" / "vector" / "block.json").read_text())
    action = next(i for i in manifest["inputs"] if i["name"] == "action")
    env = asyncio.run(VectorBlock().execute({"text": "no action given"}, {}))
    assert action["default"] == "add"
    assert env["status"] == "success" and env["result"]["added"] is True


def test_vector_manifest_declares_every_field_each_action_reads():
    manifest = json.loads((_ROOT / "block_registry" / "vector" / "block.json").read_text())
    inputs = {i["name"]: i for i in manifest["inputs"]}
    assert set(inputs["embedding"]["actions"]) == {"add", "search"}
    assert inputs["text"]["required_unless"] == ["embedding"]
    assert inputs["query"]["required_unless"] == ["embedding"]
    assert set(inputs["id"]["required_for"]) == {"get", "delete"}
    for name in ("metadata", "top_k", "threshold"):
        assert name in inputs
