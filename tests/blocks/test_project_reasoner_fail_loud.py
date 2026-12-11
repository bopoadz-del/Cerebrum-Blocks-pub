"""project_reasoner fails loud when no LLM provider is configured.

_call_llm raises the typed "no LLM provider configured" error (a
BlockUnavailable, so a RuntimeError) naming the missing settings instead of
fabricating an answer or silently downgrading.
"""

from __future__ import annotations

import asyncio

import pytest

from app.blocks.project_reasoner import ProjectReasonerBlock
from app.core.llm_config import LLMNotConfigured
from tests import llm_fakes


def test_call_llm_refuses_when_no_provider_is_configured(monkeypatch):
    llm_fakes.clear(monkeypatch)
    block = ProjectReasonerBlock()
    with pytest.raises(LLMNotConfigured, match="no LLM provider configured") as info:
        asyncio.run(block._call_llm("what is the critical path?"))
    assert isinstance(info.value, RuntimeError)
    assert "LLM_PROVIDER" in str(info.value)


def test_call_llm_uses_the_configured_provider(monkeypatch):
    llm_fakes.configure(monkeypatch)
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply("Pour, cure, strip."))
    block = ProjectReasonerBlock()

    text = asyncio.run(block._call_llm("what is the critical path?"))

    assert text == "Pour, cure, strip."
    assert calls[0]["url"] == llm_fakes.OPENAI_BASE + "/chat/completions"
    assert calls[0]["body"]["model"] == llm_fakes.TEST_MODEL
