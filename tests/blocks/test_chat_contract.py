"""chat: malformed prompts and generation settings are refused, not chatted about."""

import asyncio

import pytest

from app.blocks.chat import ChatBlock
from tests import llm_fakes


def _exec(input_data, **params):
    return asyncio.run(ChatBlock().execute(input_data, params))


@pytest.mark.parametrize("payload", [
    {"text": 42}, {"text": ["a"]}, {"message": {"x": 1}}, {"prompt": 3.5},
])
def test_non_string_prompt_is_refused(payload):
    env = _exec(payload)
    assert env["status"] == "error"
    assert "must be a string" in env["result"]["error"]


@pytest.mark.parametrize("payload", [42, [1, 2], 3.5])
def test_non_text_non_object_input_is_refused(payload):
    env = _exec(payload)
    assert env["status"] == "error"


@pytest.mark.parametrize("max_tokens", [-1, 0, "many", 2.5, True])
def test_bad_max_tokens_is_refused(max_tokens):
    env = _exec({"text": "hi"}, max_tokens=max_tokens)
    assert env["status"] == "error"
    assert "max_tokens" in env["result"]["error"]


@pytest.mark.parametrize("temperature", [-0.1, 3, "hot"])
def test_bad_temperature_is_refused(temperature):
    env = _exec({"text": "hi"}, temperature=temperature)
    assert env["status"] == "error"
    assert "temperature" in env["result"]["error"]


def test_empty_object_is_not_a_prompt():
    assert _exec({})["status"] == "error"


def test_prompt_field_is_accepted(monkeypatch):
    llm_fakes.configure(monkeypatch)
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply("hi back"))
    env = _exec({"prompt": "hello there"})
    assert env["status"] == "success"
    assert env["result"]["text"] == "hi back"
    assert calls[0]["body"]["messages"][-1]["content"] == "hello there"


def test_unconfigured_provider_fails_loud():
    env = _exec({"prompt": "hello there"})
    assert env["status"] == "error"
    assert env["result"]["error_kind"] == "unavailable"
    assert "no LLM provider configured" in env["result"]["error"]


def test_default_provider_is_not_a_decorative_setting():
    assert "default_provider" not in ChatBlock.default_config
