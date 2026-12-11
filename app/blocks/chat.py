"""Chat Block — chat completions from the configured LLM provider.

The provider is whatever the operator configured (``LLM_PROVIDER``,
``LLM_BASE_URL``, ``LLM_MODEL``, ``LLM_API_KEY`` — see
:mod:`app.core.llm_config`); the call goes through the shared client
:mod:`app.core.llm_client`. The response carries ``provider`` (the protocol
family) and ``model`` so callers see what served the answer.

There is no canned fallback: with no provider configured the block refuses with
a typed ``unavailable`` error naming the missing settings, and a provider
failure is reported as an error, never dressed up as a model reply.
"""

import json
import os
import logging
from pathlib import Path
from typing import Any, Dict, Optional

from app.core import llm_client
from app.core.llm_client import LLMCallError, LLMNotConfigured, llm_error_envelope
from app.core.http_errors import UNAVAILABLE
from app.core.llm_config import llm_settings
from app.core.typed_block import TypedBlock, Schema, ContentType


class ChatBlock(TypedBlock):
    """AI chat completions from the configured LLM provider."""

    name = "chat"
    version = "3.0.0"
    description = "AI chat completions from the configured LLM provider"
    layer = 2
    tags = ["ai", "core", "llm", "chat", "typed"]
    requires = []

    default_config = {
        "max_tokens": 2048,
        "temperature": 0.7,
    }
    call_config_keys = ("max_tokens", "temperature")
    #: Input fields that carry the user's prompt, in precedence order.
    PROMPT_FIELDS = ("text", "message", "prompt", "content", "extracted_text")

    accepted_input_types = ["Text", "TextContent", "ChatMessage"]
    produced_output_types = ["Text", "TextContent", "ChatMessage"]

    text_output_field = "text"

    input_schema = Schema(
        content_type=ContentType.TEXT,
        required_fields=[],
        optional_fields=["text", "message", "context"],
        format_hints={"max_length": 100000},
    )

    output_schema = Schema(
        content_type=ContentType.TEXT,
        required_fields=["text"],
        optional_fields=["provider", "model", "tokens", "status"],
        format_hints={},
    )

    ui_schema = {
        "input": {
            "type": "text",
            "accept": None,
            "placeholder": "Ask anything...",
            "multiline": True,
        },
        "output": {
            "type": "text",
            "fields": [
                {"name": "text", "type": "markdown", "label": "Response"},
            ],
        },
        "quick_actions": [
            {"icon": "💡", "label": "Explain", "prompt": "Explain this in simple terms"},
            {"icon": "📝", "label": "Summarize", "prompt": "Summarize the key points"},
        ],
    }

    @staticmethod
    def _refuse(message: str) -> Dict[str, Any]:
        return {"status": "error", "error": message}

    def _prompt(self, input_data: Any):
        """(prompt, problem). A prompt field that is present must be text."""
        if isinstance(input_data, str):
            if not input_data.strip():
                return None, "chat requires a non-empty prompt"
            return input_data, None
        if not isinstance(input_data, dict):
            return None, (
                f"input must be text or an object with a 'text' prompt "
                f"(got {type(input_data).__name__})"
            )
        for field in self.PROMPT_FIELDS:
            if field in input_data and input_data[field] is not None:
                value = input_data[field]
                if not isinstance(value, str):
                    return None, f"'{field}' must be a string (got {type(value).__name__})"
                if not value.strip():
                    return None, f"'{field}' is empty: chat requires a non-empty prompt"
                return value, None
        # A chained block's structured output with no prompt field is passed
        # on as its JSON text; an object with nothing in it is no prompt.
        payload = {k: v for k, v in input_data.items()
                   if k not in ("max_tokens", "temperature", "stream", "model",
                                "system_prompt", "system_prompt_file", "use_rag",
                                "project_id", "rag_k", "action")}
        if not payload:
            return None, "chat requires a prompt in 'text'"
        if set(payload) in ({"data"}, {"items"}):
            # The input adapter's wrapping of a bare number/boolean/list.
            raw = payload.get("data", payload.get("items"))
            return None, (
                "input must be text or an object with a 'text' prompt "
                f"(got {type(raw).__name__})"
            )
        return str(payload), None

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        message, problem = self._prompt(input_data)
        if problem:
            return self._refuse(problem)

        max_tokens = params.get("max_tokens", self.config.get("max_tokens", 2048))
        temperature = params.get("temperature", self.config.get("temperature", 0.7))
        if isinstance(max_tokens, bool) or not isinstance(max_tokens, int) or max_tokens < 1:
            return self._refuse("max_tokens must be a positive integer")
        if isinstance(temperature, bool) or not isinstance(temperature, (int, float)) \
                or not 0 <= temperature <= 2:
            return self._refuse("temperature must be a number between 0 and 2")
        stream = params.get("stream", False)
        model = params.get("model")  # None -> the configured LLM_MODEL
        if model is not None and (not isinstance(model, str) or not model.strip()):
            return self._refuse("model must be a non-empty string")

        system_prompt_text = self._resolve_system_prompt(input_data, params)

        use_rag = bool(
            params.get("use_rag")
            or (isinstance(input_data, dict) and input_data.get("use_rag"))
        )
        rag_project_id = (
            params.get("project_id")
            or (isinstance(input_data, dict) and input_data.get("project_id"))
        )
        if use_rag and rag_project_id:
            try:
                from app.core.rag.retriever import retrieve as _retrieve
                rag_k = int(params.get("rag_k", 5))
                chunks = await _retrieve(message, str(rag_project_id), k=rag_k)
                if chunks:
                    context = "\n\n".join(
                        f"[{c.doc_id}#{c.chunk_index}] {c.text}" for c in chunks
                    )
                    message = (
                        f"Relevant project context:\n{context}\n\n"
                        f"---\n\nUser question: {message}"
                    )
            except Exception as exc:  # noqa: BLE001
                _logging = logging.getLogger(__name__)
                _logging.warning(
                    "RAG retrieval failed for project %s: %s", rag_project_id, exc
                )

        try:
            settings = llm_settings()
        except LLMNotConfigured as exc:
            return llm_error_envelope(exc)
        return await self._call_cloud(
            message, model, max_tokens, temperature, stream, settings,
            system_prompt=system_prompt_text,
        )

    @staticmethod
    def _build_messages(message: str, system_prompt: Optional[str]) -> list:
        msgs = []
        if system_prompt and system_prompt.strip():
            msgs.append({"role": "system", "content": system_prompt})
        msgs.append({"role": "user", "content": message})
        return msgs

    def _resolve_system_prompt(
        self, input_data: Any, params: Dict
    ) -> Optional[str]:
        literal = None
        if isinstance(input_data, dict):
            literal = input_data.get("system_prompt")
        if not literal:
            literal = params.get("system_prompt")
        if isinstance(literal, str) and literal.strip():
            return literal

        fname = None
        if isinstance(input_data, dict):
            fname = input_data.get("system_prompt_file")
        if not fname:
            fname = params.get("system_prompt_file")
        if not fname:
            return None
        if not isinstance(fname, str):
            return None

        log = logging.getLogger(__name__)
        prompts_dir = (Path(__file__).parent.parent / "prompts").resolve()
        try:
            candidate = (prompts_dir / fname).resolve()
        except (OSError, ValueError) as exc:
            log.warning("system_prompt_file %r could not be resolved: %s", fname, exc)
            return None

        try:
            inside = candidate.is_relative_to(prompts_dir)
        except AttributeError:
            inside = str(candidate).startswith(str(prompts_dir) + os.sep)
        if not inside or candidate == prompts_dir:
            log.warning(
                "system_prompt_file %r rejected — resolves outside app/prompts/",
                fname,
            )
            return None
        if not candidate.is_file():
            log.warning(
                "system_prompt_file %r not found at %s", fname, candidate,
            )
            return None
        try:
            return candidate.read_text(encoding="utf-8")
        except OSError as exc:
            log.warning(
                "system_prompt_file %r failed to read: %s", fname, exc,
            )
            return None

    async def _call_cloud(
        self,
        message: str,
        model: Optional[str],
        max_tokens: int,
        temperature: float,
        stream: bool,
        settings,
        system_prompt: Optional[str] = None,
    ) -> Dict:
        messages = self._build_messages(message, system_prompt)
        effective_model = model or settings.model

        if stream:
            async def _stream_generator():
                try:
                    async for piece in llm_client.stream_chat(
                        messages, model=effective_model, max_tokens=max_tokens,
                        temperature=temperature, settings=settings,
                    ):
                        yield piece
                except LLMCallError as exc:
                    yield json.dumps({"type": "error", "message": str(exc),
                                      "error_kind": exc.error_kind})

            return {
                "status": "success",
                "text": "",
                "provider": settings.provider,
                "model": effective_model,
                "stream": _stream_generator(),
            }

        try:
            reply = await llm_client.chat(
                messages, model=effective_model, max_tokens=max_tokens,
                temperature=temperature, settings=settings,
            )
        except LLMCallError as exc:
            return llm_error_envelope(exc, provider=settings.provider, model=effective_model)
        if not reply.text.strip():
            return {"status": "error", "error": f"{settings.provider} provider returned an empty answer",
                    "error_kind": UNAVAILABLE, "provider": settings.provider, "model": reply.model}
        return {
            "status": "success",
            "text": reply.text,
            "provider": reply.provider,
            "model": reply.model,
            "tokens": reply.usage,
        }
