"""Shared doubles for the provider-agnostic LLM client (no network).

``configure`` sets the ``LLM_*`` environment for one protocol family;
``install`` routes every request the shared client (app.core.llm_client)
makes through an ``httpx.MockTransport`` and records it.
"""

from __future__ import annotations

import json
from typing import Any, Callable, Dict, List, Optional

import httpx

from app.core import llm_client
from app.core.llm_config import ENV_VARS

OPENAI_BASE = "https://llm.test.invalid/v1"
ANTHROPIC_BASE = "https://messages.test.invalid"
TEST_MODEL = "test-model-1"
TEST_KEY = "test-key-not-real"


def clear(monkeypatch) -> None:
    for name in ENV_VARS:
        monkeypatch.delenv(name, raising=False)


def configure(monkeypatch, provider: str = "openai_compatible", *, base_url: Optional[str] = None,
              model: str = TEST_MODEL, api_key: Optional[str] = TEST_KEY, **extra: str) -> None:
    clear(monkeypatch)
    monkeypatch.setenv("LLM_PROVIDER", provider)
    monkeypatch.setenv("LLM_BASE_URL", base_url or (
        ANTHROPIC_BASE if provider == "anthropic" else OPENAI_BASE))
    monkeypatch.setenv("LLM_MODEL", model)
    if api_key is not None:
        monkeypatch.setenv("LLM_API_KEY", api_key)
    for name, value in extra.items():
        monkeypatch.setenv(name, value)


def install(monkeypatch, responder: Callable[[Dict[str, Any], httpx.Request], httpx.Response]) -> List[Dict[str, Any]]:
    """Route the client through ``responder(body, request)``. Returns the call log."""
    calls: List[Dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content or b"{}")
        calls.append({"url": str(request.url), "headers": dict(request.headers), "body": body})
        return responder(body, request)

    monkeypatch.setattr(llm_client, "_transport", httpx.MockTransport(handler))
    return calls


def openai_reply(content: str, usage: Optional[dict] = None, tool_calls: Optional[list] = None,
                 model: str = TEST_MODEL) -> httpx.Response:
    message: Dict[str, Any] = {"role": "assistant", "content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return httpx.Response(200, json={
        "model": model,
        "choices": [{"message": message, "finish_reason": "stop"}],
        "usage": usage if usage is not None else {},
    })


def anthropic_reply(text: str, usage: Optional[dict] = None, model: str = TEST_MODEL,
                    extra_blocks: Optional[list] = None, stop_reason: str = "end_turn") -> httpx.Response:
    content = [{"type": "text", "text": text}] if text else []
    content += extra_blocks or []
    return httpx.Response(200, json={
        "id": "msg_test", "type": "message", "role": "assistant", "model": model,
        "content": content, "stop_reason": stop_reason,
        "usage": usage if usage is not None else {"input_tokens": 3, "output_tokens": 5},
    })


def reply_for(provider: str, text: str) -> httpx.Response:
    return anthropic_reply(text) if provider == "anthropic" else openai_reply(text)
