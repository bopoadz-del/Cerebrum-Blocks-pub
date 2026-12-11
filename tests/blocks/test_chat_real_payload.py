"""ChatBlock.process — entry-point coverage against a doubled provider.

Why this file exists
--------------------
``tests/blocks/test_chat.py`` drives ``execute`` and asserts only the
UniversalBlock envelope keys, which ``TypedBlock.execute`` supplies whatever
``process`` returned. The control-delete in ``scripts/certify_block.py`` gutted
``ChatBlock.process`` to ``{"block": ..., "status": "success"}`` and that suite
stayed GREEN.

Nothing here touches the network and no real key is used. The provider is
configured through the ``LLM_*`` environment and its transport is an
``httpx.MockTransport`` installed in the shared client (tests/llm_fakes.py).
Every assertion is on a value ``process`` had to build: the assistant text
lifted out of the provider envelope, the prompt it assembled before sending,
and the typed refusal when no provider is configured or the provider fails.

The system-prompt test uses a real artifact on disk —
``app/prompts/construction_expert.txt``.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from app.blocks import chat as chat_module
from app.blocks.chat import ChatBlock
from tests import llm_fakes


PROMPTS_DIR = Path(chat_module.__file__).resolve().parents[1] / "prompts"
REAL_SYSTEM_PROMPT = PROMPTS_DIR / "construction_expert.txt"


@pytest.fixture
def cloud_env(monkeypatch):
    """A configured openai_compatible provider at a test endpoint."""
    llm_fakes.configure(monkeypatch, "openai_compatible")


# ── the provider's answer becomes the block's payload ──────────────────────


async def test_provider_content_becomes_the_text_payload(monkeypatch, cloud_env):
    answer = "Slump for C30 to BS EN 206 is class S3 (100-150 mm)."
    calls = llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.openai_reply(answer, {"total_tokens": 137})
    )

    result = await ChatBlock().process(
        {"text": "What slump class applies to C30?"},
        {"max_tokens": 512, "temperature": 0.1},
    )

    assert result["status"] == "success"
    assert result["text"] == answer
    assert result["provider"] == "openai_compatible"
    assert result["model"] == llm_fakes.TEST_MODEL
    assert result["tokens"] == {"total_tokens": 137}

    # The request was resolved from the LLM_* configuration.
    assert len(calls) == 1
    assert calls[0]["url"] == llm_fakes.OPENAI_BASE + "/chat/completions"
    assert calls[0]["headers"]["authorization"] == f"Bearer {llm_fakes.TEST_KEY}"
    assert calls[0]["body"]["model"] == llm_fakes.TEST_MODEL
    assert calls[0]["body"]["max_tokens"] == 512
    assert calls[0]["body"]["temperature"] == 0.1


async def test_model_param_overrides_the_configured_model(monkeypatch, cloud_env):
    calls = llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.openai_reply("ok", model=body["model"]))
    result = await ChatBlock().process({"text": "hi"}, {"model": "other-model"})
    assert calls[0]["body"]["model"] == "other-model"
    assert result["model"] == "other-model"


async def test_anthropic_family_reports_its_provider(monkeypatch):
    llm_fakes.configure(monkeypatch, "anthropic")
    calls = llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.anthropic_reply("Answer from the messages API."))

    result = await ChatBlock().process(
        {"text": "hello"}, {"system_prompt": "Be brief."})

    assert result["status"] == "success"
    assert result["text"] == "Answer from the messages API."
    assert result["provider"] == "anthropic"
    assert result["model"] == llm_fakes.TEST_MODEL
    assert calls[0]["url"] == llm_fakes.ANTHROPIC_BASE + "/v1/messages"
    assert calls[0]["body"]["system"] == "Be brief."
    assert calls[0]["body"]["messages"] == [
        {"role": "user", "content": [{"type": "text", "text": "hello"}]}]


async def test_system_prompt_file_on_disk_is_loaded_into_the_conversation(
    monkeypatch, cloud_env
):
    """A real prompt artifact is read and prepended; the echo proves it landed."""
    assert REAL_SYSTEM_PROMPT.is_file()
    first_line = REAL_SYSTEM_PROMPT.read_text(encoding="utf-8").splitlines()[0]

    llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.openai_reply(json.dumps(body["messages"])))

    result = await ChatBlock().process(
        {"text": "Summarise the handover procedure."},
        {"system_prompt_file": "construction_expert.txt"},
    )

    echoed = json.loads(result["text"])
    assert [m["role"] for m in echoed] == ["system", "user"]
    assert echoed[0]["content"].startswith(first_line)
    assert "senior Project Management Consultant" in echoed[0]["content"]
    assert echoed[1]["content"] == "Summarise the handover procedure."


async def test_system_prompt_file_outside_the_prompts_dir_is_dropped(
    monkeypatch, cloud_env
):
    """Traversal is refused: the conversation goes out with no system turn."""
    llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.openai_reply(json.dumps(body["messages"])))

    result = await ChatBlock().process(
        {"text": "hello"},
        {"system_prompt_file": "../core/llm_config.py"},
    )

    echoed = json.loads(result["text"])
    assert [m["role"] for m in echoed] == ["user"]
    assert "LLM_BASE_URL" not in result["text"], "prompt file content leaked"


async def test_retrieved_chunks_are_folded_into_the_user_turn(monkeypatch, cloud_env):
    """use_rag rewrites the message; the doubled provider echoes what it got."""
    from app.core.rag import retriever as retriever_module

    chunk = retriever_module.RetrievedChunk(
        doc_id="spec-03",
        chunk_index=7,
        text="Curing shall continue for a minimum of seven days.",
        score=0.82,
        metadata={},
    )

    async def _fake_retrieve(query, project_id, k=5):
        assert query == "How long is curing?"
        assert project_id == "proj-42"
        return [chunk]

    monkeypatch.setattr(retriever_module, "retrieve", _fake_retrieve)
    llm_fakes.install(
        monkeypatch, lambda body, req: llm_fakes.openai_reply(body["messages"][-1]["content"]))

    result = await ChatBlock().process(
        {"text": "How long is curing?"},
        {"use_rag": True, "project_id": "proj-42"},
    )

    sent = result["text"]
    assert sent.startswith("Relevant project context:\n[spec-03#7] ")
    assert "Curing shall continue for a minimum of seven days." in sent
    assert sent.endswith("User question: How long is curing?")


async def test_streamed_reply_yields_the_provider_deltas(monkeypatch, cloud_env):
    sse = (
        'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\n'
        'data: {"choices":[{"delta":{"content":"lo"}}]}\n\n'
        "data: [DONE]\n\n"
    )
    llm_fakes.install(monkeypatch, lambda body, req: httpx.Response(
        200, text=sse, headers={"content-type": "text/event-stream"}))

    result = await ChatBlock().process({"text": "hi"}, {"stream": True})
    assert result["provider"] == "openai_compatible"
    pieces = [p async for p in result["stream"]]
    assert "".join(pieces) == "Hello"


# ── the failure paths are errors, never a canned answer ────────────────────


async def test_provider_http_error_is_reported_as_an_error(monkeypatch, cloud_env):
    llm_fakes.install(
        monkeypatch, lambda body, req: httpx.Response(503, text="upstream capacity exceeded"))

    result = await ChatBlock().process({"text": "ping"}, {})

    assert result["status"] == "error"
    assert result["error_kind"] == "unavailable"
    assert "HTTP 503" in result["error"]
    assert "upstream capacity exceeded" in result["error"]
    assert "text" not in result, "a provider failure must not read as a model reply"


async def test_no_provider_configured_is_a_typed_refusal_naming_the_settings():
    result = await ChatBlock().process({"text": "estimate the rebar tonnage"}, {})

    assert result["status"] == "error"
    assert result["error_kind"] == "unavailable"
    assert result["error"].startswith("no LLM provider configured")
    for name in ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_MODEL"):
        assert name in result["error"]
    assert "text" not in result


async def test_blank_prompt_is_refused_before_any_call(monkeypatch, cloud_env):
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply("x"))
    result = await ChatBlock().process({"text": "   "}, {})
    assert result["status"] == "error"
    assert "non-empty prompt" in result["error"]
    assert calls == []
