"""The provider-agnostic LLM configuration and shared call helper.

Request shapes are pinned for both protocol families through an httpx
MockTransport (tests/llm_fakes.py) — no network, no real key.
"""

from __future__ import annotations

import base64
import json

import httpx
import pytest

from app.core import llm_client
from app.core.http_errors import INPUT, UNAVAILABLE, BlockUnavailable
from app.core.llm_client import LLMCallError, image_part
from app.core.llm_config import (
    LLMNotConfigured,
    LLMSettings,
    llm_configured,
    llm_settings,
    llm_status,
)
from tests import llm_fakes

PNG = base64.b64encode(b"\x89PNG\r\n\x1a\nnot-really-a-png").decode()


# ── configuration ──────────────────────────────────────────────────────────


def test_nothing_configured_is_a_typed_refusal_naming_every_missing_setting():
    with pytest.raises(LLMNotConfigured) as info:
        llm_settings({})
    exc = info.value
    assert isinstance(exc, BlockUnavailable)
    assert exc.error_kind == UNAVAILABLE
    assert str(exc).startswith("no LLM provider configured")
    assert exc.missing == ["LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL"]
    assert llm_configured({}) is False


def test_no_vendor_default_fills_a_partial_configuration():
    with pytest.raises(LLMNotConfigured) as info:
        llm_settings({"LLM_PROVIDER": "openai_compatible"})
    assert info.value.missing == ["LLM_BASE_URL", "LLM_MODEL"]


@pytest.mark.parametrize("env, fragment", [
    ({"LLM_PROVIDER": "acme", "LLM_BASE_URL": "https://x.invalid", "LLM_MODEL": "m"},
     "not a supported protocol family"),
    ({"LLM_PROVIDER": "openai_compatible", "LLM_BASE_URL": "x.invalid", "LLM_MODEL": "m"},
     "must be an http(s) URL"),
    ({"LLM_PROVIDER": "openai_compatible", "LLM_BASE_URL": "https://x.invalid", "LLM_MODEL": "m",
      "LLM_TIMEOUT_S": "soon"}, "number of seconds"),
    ({"LLM_PROVIDER": "openai_compatible", "LLM_BASE_URL": "https://x.invalid", "LLM_MODEL": "m",
      "LLM_TIMEOUT_S": "0"}, "must be positive"),
    ({"LLM_PROVIDER": "anthropic", "LLM_BASE_URL": "https://x.invalid", "LLM_MODEL": "m"},
     "LLM_API_KEY"),
])
def test_invalid_settings_are_refused(env, fragment):
    with pytest.raises(LLMNotConfigured, match="no LLM provider configured") as info:
        llm_settings(env)
    assert fragment in str(info.value)


def test_openai_compatible_needs_no_key_and_reads_every_setting():
    s = llm_settings({"LLM_PROVIDER": "OpenAI_Compatible", "LLM_BASE_URL": "http://gw.invalid/v1/",
                      "LLM_MODEL": "m1", "LLM_TIMEOUT_S": "12.5", "LLM_VISION_MODEL": "v1"})
    assert (s.provider, s.model, s.api_key, s.timeout_s, s.vision_model) == (
        "openai_compatible", "m1", "", 12.5, "v1")
    assert s.endpoint == "http://gw.invalid/v1/chat/completions"


@pytest.mark.parametrize("base, endpoint", [
    ("https://a.invalid", "https://a.invalid/v1/messages"),
    ("https://a.invalid/v1", "https://a.invalid/v1/messages"),
    ("https://a.invalid/v1/messages", "https://a.invalid/v1/messages"),
])
def test_anthropic_endpoint(base, endpoint):
    s = LLMSettings(provider="anthropic", base_url=base, model="m", api_key="k")
    assert s.endpoint == endpoint


def test_settings_never_print_the_key():
    s = LLMSettings(provider="anthropic", base_url="https://a.invalid", model="m", api_key="sekret")
    assert "sekret" not in repr(s)
    status = llm_status({"LLM_PROVIDER": "anthropic", "LLM_BASE_URL": "https://a.invalid",
                         "LLM_MODEL": "m", "LLM_API_KEY": "sekret"})
    assert status == {"configured": True, "provider": "anthropic", "model": "m"}


def test_status_when_unconfigured():
    status = llm_status({})
    assert status["configured"] is False
    assert status["missing"] == ["LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL"]
    assert status["error"].startswith("no LLM provider configured")


async def test_chat_without_configuration_raises_before_any_request(monkeypatch):
    llm_fakes.clear(monkeypatch)
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply("x"))
    with pytest.raises(LLMNotConfigured):
        await llm_client.chat([{"role": "user", "content": "hi"}])
    assert calls == []


# ── openai_compatible request shape ────────────────────────────────────────


async def test_openai_compatible_request_shape(monkeypatch):
    llm_fakes.configure(monkeypatch, "openai_compatible")
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply(
        "four", usage={"prompt_tokens": 7, "completion_tokens": 2, "total_tokens": 9}))

    reply = await llm_client.chat(
        [{"role": "system", "content": "Be brief."},
         {"role": "user", "content": [{"type": "text", "text": "what is in this?"},
                                      image_part("image/png", PNG)]}],
        max_tokens=50, temperature=0.1)

    call = calls[0]
    assert call["url"] == llm_fakes.OPENAI_BASE + "/chat/completions"
    assert call["headers"]["authorization"] == f"Bearer {llm_fakes.TEST_KEY}"
    assert "x-api-key" not in call["headers"]
    body = call["body"]
    assert body["model"] == llm_fakes.TEST_MODEL
    assert body["max_tokens"] == 50
    assert body["temperature"] == 0.1
    assert body["messages"][0] == {"role": "system", "content": "Be brief."}
    image = body["messages"][1]["content"][1]
    assert image == {"type": "image_url", "image_url": {"url": f"data:image/png;base64,{PNG}"}}
    assert (reply.text, reply.provider, reply.model, reply.total_tokens) == (
        "four", "openai_compatible", llm_fakes.TEST_MODEL, 9)
    assert reply.describe() == {"provider": "openai_compatible", "model": llm_fakes.TEST_MODEL}


async def test_openai_compatible_without_a_key_sends_no_authorization(monkeypatch):
    llm_fakes.configure(monkeypatch, "openai_compatible", api_key=None)
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply("ok"))
    await llm_client.chat([{"role": "user", "content": "hi"}])
    assert "authorization" not in calls[0]["headers"]


async def test_openai_compatible_tools_and_tool_calls(monkeypatch):
    llm_fakes.configure(monkeypatch, "openai_compatible")
    tool_call = {"id": "call_1", "type": "function",
                 "function": {"name": "lookup", "arguments": '{"q": "x"}'}}
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply(
        "", tool_calls=[tool_call]))
    tools = [{"type": "function", "function": {"name": "lookup", "parameters": {"type": "object"}}}]

    reply = await llm_client.chat([{"role": "user", "content": "find x"}], tools=tools)

    assert calls[0]["body"]["tools"] == tools
    assert calls[0]["body"]["tool_choice"] == "auto"
    assert reply.tool_calls == [tool_call]


async def test_vision_uses_the_vision_model_and_a_call_override_wins(monkeypatch):
    llm_fakes.configure(monkeypatch, LLM_VISION_MODEL="eyes-1")
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply("ok", model=body["model"]))
    r1 = await llm_client.chat([{"role": "user", "content": "x"}], vision=True)
    r2 = await llm_client.chat([{"role": "user", "content": "x"}], model="other-2")
    assert [c["body"]["model"] for c in calls] == ["eyes-1", "other-2"]
    assert (r1.model, r2.model) == ("eyes-1", "other-2")


# ── anthropic request shape ────────────────────────────────────────────────


async def test_anthropic_request_shape(monkeypatch):
    llm_fakes.configure(monkeypatch, "anthropic")
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.anthropic_reply(
        "a cat", usage={"input_tokens": 11, "output_tokens": 3}))

    reply = await llm_client.chat(
        [{"role": "system", "content": "Be brief."},
         {"role": "user", "content": [{"type": "text", "text": "what is in this?"},
                                      image_part("image/jpeg", PNG)]}],
        temperature=0.4)

    call = calls[0]
    assert call["url"] == llm_fakes.ANTHROPIC_BASE + "/v1/messages"
    assert call["headers"]["x-api-key"] == llm_fakes.TEST_KEY
    assert call["headers"]["anthropic-version"] == "2023-06-01"
    assert "authorization" not in call["headers"]
    body = call["body"]
    assert body["model"] == llm_fakes.TEST_MODEL
    assert body["system"] == "Be brief."
    assert body["max_tokens"] == llm_client.DEFAULT_MAX_TOKENS
    assert "temperature" not in body
    assert body["messages"] == [{"role": "user", "content": [
        {"type": "text", "text": "what is in this?"},
        {"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": PNG}},
    ]}]
    assert (reply.text, reply.provider, reply.total_tokens) == ("a cat", "anthropic", 14)


async def test_anthropic_tool_round_trip_is_translated(monkeypatch):
    llm_fakes.configure(monkeypatch, "anthropic")
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.anthropic_reply(
        "", extra_blocks=[{"type": "tool_use", "id": "tu_2", "name": "lookup", "input": {"q": "y"}}],
        stop_reason="tool_use"))
    tools = [{"type": "function", "function": {"name": "lookup", "description": "Look up",
                                               "parameters": {"type": "object", "properties": {}}}}]
    messages = [
        {"role": "user", "content": "find x"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "tu_1", "type": "function", "function": {"name": "lookup", "arguments": '{"q": "x"}'}}]},
        {"role": "tool", "tool_call_id": "tu_1", "content": "x is 1"},
        {"role": "user", "content": "and y?"},
    ]

    reply = await llm_client.chat(messages, tools=tools, max_tokens=100)

    body = calls[0]["body"]
    assert body["tools"] == [{"name": "lookup", "description": "Look up",
                              "input_schema": {"type": "object", "properties": {}}}]
    assert body["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "find x"}]},
        {"role": "assistant", "content": [
            {"type": "tool_use", "id": "tu_1", "name": "lookup", "input": {"q": "x"}}]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "tu_1", "content": "x is 1"},
            {"type": "text", "text": "and y?"}]},
    ]
    assert reply.stop_reason == "tool_use"
    assert reply.tool_calls == [{"id": "tu_2", "type": "function",
                                 "function": {"name": "lookup", "arguments": json.dumps({"q": "y"})}}]


async def test_anthropic_refusal_is_an_error_not_an_answer(monkeypatch):
    llm_fakes.configure(monkeypatch, "anthropic")
    llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.anthropic_reply("", stop_reason="refusal"))
    with pytest.raises(LLMCallError, match="refusal") as info:
        await llm_client.chat([{"role": "user", "content": "x"}])
    assert info.value.error_kind == INPUT


# ── failures are typed ─────────────────────────────────────────────────────


@pytest.mark.parametrize("status, kind", [(400, INPUT), (422, INPUT), (401, UNAVAILABLE),
                                          (404, UNAVAILABLE), (429, UNAVAILABLE), (503, UNAVAILABLE)])
async def test_http_errors_carry_a_kind(monkeypatch, status, kind):
    llm_fakes.configure(monkeypatch)
    llm_fakes.install(monkeypatch, lambda body, req: httpx.Response(status, text="nope"))
    with pytest.raises(LLMCallError) as info:
        await llm_client.chat([{"role": "user", "content": "x"}])
    assert info.value.error_kind == kind
    assert info.value.status_code == status
    assert f"HTTP {status}" in str(info.value)


async def test_unreachable_and_malformed_answers_are_unavailable(monkeypatch):
    llm_fakes.configure(monkeypatch)

    def boom(body, req):
        raise httpx.ConnectError("refused", request=req)

    llm_fakes.install(monkeypatch, boom)
    with pytest.raises(LLMCallError, match="unreachable"):
        await llm_client.chat([{"role": "user", "content": "x"}])

    llm_fakes.install(monkeypatch, lambda body, req: httpx.Response(200, json={"unexpected": True}))
    with pytest.raises(LLMCallError, match="unexpected response") as info:
        await llm_client.chat([{"role": "user", "content": "x"}])
    assert info.value.error_kind == UNAVAILABLE


def test_error_envelope_keeps_the_kind():
    env = llm_client.llm_error_envelope(LLMNotConfigured("no LLM provider configured: set X"), extra=1)
    assert env == {"status": "error", "error": "no LLM provider configured: set X",
                   "error_kind": UNAVAILABLE, "extra": 1}


# ── streaming ──────────────────────────────────────────────────────────────


def _sse(events):
    return httpx.Response(200, content="".join(f"data: {e}\n\n" for e in events).encode(),
                          headers={"content-type": "text/event-stream"})


async def test_stream_openai_compatible(monkeypatch):
    llm_fakes.configure(monkeypatch)
    calls = llm_fakes.install(monkeypatch, lambda body, req: _sse([
        json.dumps({"choices": [{"delta": {"content": "Hel"}}]}),
        json.dumps({"choices": [{"delta": {"content": "lo"}}]}),
        "[DONE]"]))
    pieces = [p async for p in llm_client.stream_chat([{"role": "user", "content": "hi"}])]
    assert pieces == ["Hel", "lo"]
    assert calls[0]["body"]["stream"] is True


async def test_stream_anthropic(monkeypatch):
    llm_fakes.configure(monkeypatch, "anthropic")
    calls = llm_fakes.install(monkeypatch, lambda body, req: _sse([
        json.dumps({"type": "message_start", "message": {}}),
        json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "Hi "}}),
        json.dumps({"type": "content_block_delta", "delta": {"type": "text_delta", "text": "there"}}),
        json.dumps({"type": "message_stop"})]))
    pieces = [p async for p in llm_client.stream_chat([{"role": "user", "content": "hi"}])]
    assert pieces == ["Hi ", "there"]
    assert calls[0]["body"]["stream"] is True
    assert calls[0]["body"]["max_tokens"] == llm_client.DEFAULT_MAX_TOKENS


async def test_stream_error_status_raises(monkeypatch):
    llm_fakes.configure(monkeypatch)
    llm_fakes.install(monkeypatch, lambda body, req: httpx.Response(503, text="down"))
    with pytest.raises(LLMCallError, match="HTTP 503"):
        async for _ in llm_client.stream_chat([{"role": "user", "content": "hi"}]):
            pass
