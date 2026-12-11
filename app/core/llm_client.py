"""One shared LLM call for every block — any endpoint of a supported protocol family.

Blocks speak a single message shape (the chat shape: ``{"role", "content"}``
turns, ``system`` / ``user`` / ``assistant`` / ``tool`` roles, function-style
``tools`` and ``tool_calls``) and this module translates it for the configured
protocol family (:mod:`app.core.llm_config`):

* ``openai_compatible`` — ``POST {base}/chat/completions``; the shape is sent
  as is; images become ``image_url`` data-URI parts.
* ``anthropic`` — ``POST {base}/v1/messages``; ``system`` turns move to the
  top-level ``system`` field, ``tool`` turns become ``tool_result`` blocks,
  ``tool_calls`` become ``tool_use`` blocks, images become base64 ``image``
  blocks. Sampling ``temperature`` is not sent: current models of that family
  reject sampling parameters, so the request relies on the model's defaults.

Image parts are written with :func:`image_part` and are neutral until sent.

Every failure is typed: :class:`~app.core.llm_config.LLMNotConfigured` when no
provider is configured, :class:`LLMCallError` (with ``error_kind``) when the
provider cannot be reached or answers with an error. A call never returns an
empty success.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Dict, List, Optional

import httpx

from app.core.http_errors import INPUT, UNAVAILABLE
from app.core.llm_config import (
    ANTHROPIC,
    OPENAI_COMPATIBLE,
    LLMNotConfigured,
    LLMSettings,
    llm_settings,
)

__all__ = [
    "LLMCallError", "LLMNotConfigured", "LLMReply", "chat", "stream_chat",
    "image_part", "build_request", "parse_response", "llm_error_envelope",
]

#: The ``anthropic-version`` header value of the Messages protocol.
ANTHROPIC_PROTOCOL_VERSION = "2023-06-01"
#: The anthropic family requires ``max_tokens``; used when the caller sets none.
DEFAULT_MAX_TOKENS = 16000

#: Test seam: an ``httpx`` transport every client is built with (None = network).
_transport: Optional[httpx.AsyncBaseTransport] = None


class LLMCallError(RuntimeError):
    """The provider could not be reached or answered with an error."""

    def __init__(self, message: str, error_kind: str = UNAVAILABLE,
                 status_code: Optional[int] = None):
        super().__init__(message)
        self.error_kind = error_kind
        self.status_code = status_code


@dataclass
class LLMReply:
    """A provider's answer, and which provider/model produced it."""

    text: str
    provider: str
    model: str
    usage: Dict[str, Any] = field(default_factory=dict)
    tool_calls: List[Dict[str, Any]] = field(default_factory=list)
    stop_reason: Optional[str] = None

    @property
    def total_tokens(self) -> int:
        u = self.usage or {}
        if isinstance(u.get("total_tokens"), int):
            return u["total_tokens"]
        return int(u.get("input_tokens") or u.get("prompt_tokens") or 0) + \
            int(u.get("output_tokens") or u.get("completion_tokens") or 0)

    def describe(self) -> Dict[str, str]:
        return {"provider": self.provider, "model": self.model}


def image_part(media_type: str, data_b64: str) -> Dict[str, str]:
    """A neutral image content part (base64 data, no data-URI prefix)."""
    return {"type": "image", "media_type": media_type, "data": data_b64}


def llm_error_envelope(exc: BaseException, **extra: Any) -> Dict[str, Any]:
    """The blocks' error envelope for an LLM failure (keeps the typed kind)."""
    kind = getattr(exc, "error_kind", None)
    return {"status": "error", "error": str(exc),
            "error_kind": kind if kind in (UNAVAILABLE, INPUT) else UNAVAILABLE, **extra}


# ── request building ────────────────────────────────────────────────────────


def _openai_content(content: Any) -> Any:
    if not isinstance(content, list):
        return content
    parts = []
    for part in content:
        if isinstance(part, dict) and part.get("type") == "image":
            parts.append({"type": "image_url", "image_url": {
                "url": f"data:{part['media_type']};base64,{part['data']}"}})
        else:
            parts.append(part)
    return parts


def _anthropic_blocks(content: Any) -> List[Dict[str, Any]]:
    if content is None:
        return []
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    blocks = []
    for part in content:
        if not isinstance(part, dict):
            continue
        if part.get("type") == "image":
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": part["media_type"], "data": part["data"]}})
        elif part.get("type") == "text":
            blocks.append({"type": "text", "text": part.get("text", "")})
        else:
            raise LLMCallError(f"content part of type {part.get('type')!r} is not supported",
                               error_kind=INPUT)
    return blocks


def _anthropic_messages(messages: List[Dict[str, Any]]):
    system_parts: List[str] = []
    out: List[Dict[str, Any]] = []

    def add(role: str, blocks: List[Dict[str, Any]]) -> None:
        if not blocks:
            return
        if out and out[-1]["role"] == role:  # the protocol alternates roles
            out[-1]["content"].extend(blocks)
        else:
            out.append({"role": role, "content": list(blocks)})

    for msg in messages:
        role = msg.get("role")
        content = msg.get("content")
        if role == "system":
            text = content if isinstance(content, str) else " ".join(
                p.get("text", "") for p in (content or []) if isinstance(p, dict))
            if text:
                system_parts.append(text)
        elif role == "tool":
            add("user", [{"type": "tool_result", "tool_use_id": msg.get("tool_call_id", ""),
                          "content": content if isinstance(content, str) else json.dumps(content)}])
        elif role == "assistant":
            blocks = _anthropic_blocks(content)
            for tc in msg.get("tool_calls") or []:
                fn = tc.get("function") or {}
                raw = fn.get("arguments") or "{}"
                try:
                    args = json.loads(raw) if isinstance(raw, str) else raw
                except json.JSONDecodeError:
                    args = {}
                blocks.append({"type": "tool_use", "id": tc.get("id", ""),
                               "name": fn.get("name", ""), "input": args or {}})
            add("assistant", blocks)
        else:
            add("user", _anthropic_blocks(content))
    return "\n\n".join(system_parts), out


def build_request(
    settings: LLMSettings,
    messages: List[Dict[str, Any]],
    *,
    model: Optional[str] = None,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    stream: bool = False,
) -> Dict[str, Any]:
    """``{"url", "headers", "json"}`` for one chat request in the configured family."""
    model = model or settings.model
    if settings.provider == ANTHROPIC:
        system, converted = _anthropic_messages(messages)
        body: Dict[str, Any] = {
            "model": model,
            "max_tokens": int(max_tokens or DEFAULT_MAX_TOKENS),
            "messages": converted,
        }
        if system:
            body["system"] = system
        if tools:
            body["tools"] = [{
                "name": t["function"]["name"],
                "description": t["function"].get("description", ""),
                "input_schema": t["function"].get("parameters") or {"type": "object"},
            } for t in tools if isinstance(t.get("function"), dict)]
        if stream:
            body["stream"] = True
        headers = {"x-api-key": settings.api_key,
                   "anthropic-version": ANTHROPIC_PROTOCOL_VERSION,
                   "Content-Type": "application/json"}
        return {"url": settings.endpoint, "headers": headers, "json": body}

    body = {"model": model,
            "messages": [{**m, "content": _openai_content(m.get("content"))} for m in messages]}
    if max_tokens:
        body["max_tokens"] = int(max_tokens)
    if temperature is not None:
        body["temperature"] = temperature
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if stream:
        body["stream"] = True
    headers = {"Content-Type": "application/json"}
    if settings.api_key:
        headers["Authorization"] = f"Bearer {settings.api_key}"
    return {"url": settings.endpoint, "headers": headers, "json": body}


# ── response parsing ────────────────────────────────────────────────────────


def parse_response(settings: LLMSettings, data: Any, model: str) -> LLMReply:
    """The text (and tool calls) of a provider answer, or :class:`LLMCallError`."""
    try:
        if settings.provider == ANTHROPIC:
            stop = data.get("stop_reason")
            if stop == "refusal":
                raise LLMCallError("the model declined the request (stop_reason: refusal)",
                                   error_kind=INPUT)
            text_parts, tool_calls = [], []
            for block in data["content"]:
                if block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
                elif block.get("type") == "tool_use":
                    tool_calls.append({"id": block.get("id", ""), "type": "function",
                                       "function": {"name": block.get("name", ""),
                                                    "arguments": json.dumps(block.get("input") or {})}})
            return LLMReply(text="".join(text_parts), provider=settings.provider,
                            model=data.get("model") or model, usage=data.get("usage") or {},
                            tool_calls=tool_calls, stop_reason=stop)
        choice = data["choices"][0]
        message = choice["message"]
        return LLMReply(text=message.get("content") or "", provider=settings.provider,
                        model=data.get("model") or model, usage=data.get("usage") or {},
                        tool_calls=list(message.get("tool_calls") or []),
                        stop_reason=choice.get("finish_reason"))
    except LLMCallError:
        raise
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise LLMCallError(f"{settings.provider} provider returned an unexpected response "
                           f"({type(exc).__name__})") from exc


def _status_error(settings: LLMSettings, status: int, body: str) -> LLMCallError:
    # 400/422: the request itself was refused; anything else (auth, missing
    # model, rate limit, server error) is the integration being unavailable.
    kind = INPUT if status in (400, 422) else UNAVAILABLE
    return LLMCallError(f"{settings.provider} provider answered HTTP {status}: {body[:200]}",
                        error_kind=kind, status_code=status)


def _client(timeout: float) -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=timeout, transport=_transport)


async def chat(
    messages: List[Dict[str, Any]],
    *,
    model: Optional[str] = None,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    tools: Optional[List[Dict[str, Any]]] = None,
    vision: bool = False,
    timeout_s: Optional[float] = None,
    settings: Optional[LLMSettings] = None,
) -> LLMReply:
    """Send one chat request to the configured provider and return its answer.

    ``model`` overrides the configured model for this call; ``vision=True``
    uses the configured vision model when no override is given.
    """
    settings = settings or llm_settings()
    model = model or (settings.vision_model if vision else settings.model)
    req = build_request(settings, messages, model=model, max_tokens=max_tokens,
                        temperature=temperature, tools=tools)
    try:
        async with _client(timeout_s or settings.timeout_s) as client:
            resp = await client.post(req["url"], headers=req["headers"], json=req["json"])
    except httpx.TimeoutException as exc:
        raise LLMCallError(f"{settings.provider} provider timed out") from exc
    except httpx.HTTPError as exc:
        raise LLMCallError(f"{settings.provider} provider unreachable: {type(exc).__name__}") from exc
    if resp.status_code != 200:
        raise _status_error(settings, resp.status_code, resp.text)
    try:
        data = resp.json()
    except ValueError as exc:
        raise LLMCallError(f"{settings.provider} provider returned non-JSON") from exc
    return parse_response(settings, data, model)


async def stream_chat(
    messages: List[Dict[str, Any]],
    *,
    model: Optional[str] = None,
    max_tokens: Optional[int] = None,
    temperature: Optional[float] = None,
    timeout_s: Optional[float] = None,
    settings: Optional[LLMSettings] = None,
) -> AsyncIterator[str]:
    """Yield text deltas from a streamed chat request (raises on failure)."""
    settings = settings or llm_settings()
    model = model or settings.model
    req = build_request(settings, messages, model=model, max_tokens=max_tokens,
                        temperature=temperature, stream=True)
    try:
        async with _client(timeout_s or settings.timeout_s) as client:
            async with client.stream("POST", req["url"], headers=req["headers"],
                                     json=req["json"]) as resp:
                if resp.status_code != 200:
                    body = (await resp.aread()).decode("utf-8", "replace")
                    raise _status_error(settings, resp.status_code, body)
                async for line in resp.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if not data or data == "[DONE]":
                        continue
                    try:
                        event = json.loads(data)
                    except json.JSONDecodeError:
                        continue
                    if settings.provider == ANTHROPIC:
                        if event.get("type") == "error":
                            raise LLMCallError(f"{settings.provider} stream error: "
                                               f"{(event.get('error') or {}).get('message', '')}")
                        delta = event.get("delta") or {}
                        if event.get("type") == "content_block_delta" and delta.get("type") == "text_delta":
                            if delta.get("text"):
                                yield delta["text"]
                    else:
                        choices = event.get("choices") or []
                        piece = (choices[0].get("delta") or {}).get("content") if choices else None
                        if piece:
                            yield piece
    except httpx.TimeoutException as exc:
        raise LLMCallError(f"{settings.provider} provider timed out") from exc
    except httpx.HTTPError as exc:
        raise LLMCallError(f"{settings.provider} provider unreachable: {type(exc).__name__}") from exc


#: Protocol families, re-exported for callers that validate an option.
PROTOCOL_FAMILIES = (OPENAI_COMPATIBLE, ANTHROPIC)
