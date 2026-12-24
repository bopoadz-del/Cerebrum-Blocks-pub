"""config: constructible with no arguments (the Store adapter's call), refusals are error envelopes."""

import asyncio

import pytest

from app.blocks.config import ConfigBlock


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


def test_constructs_with_no_arguments():
    assert ConfigBlock().name == "config"


def test_platform_construction_still_works():
    block = ConfigBlock(hal_block=None, config={})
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
