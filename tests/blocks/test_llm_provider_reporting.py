"""Every LLM-backed block reports the configured provider and model.

chat, knowledge, formula_executor_v2 and capture all call the operator's LLM
through app.core.llm_client: with either protocol family configured, the
block's output names that family and the model that answered; with nothing
configured, each refuses with a typed "no LLM provider configured" error and
sends nothing. (The image block is local-only — PIL / tesseract / YOLO — and
has no LLM path to report.)
"""

from __future__ import annotations

import json
import sys
import uuid

import pytest

from app.blocks.capture import CaptureBlock
from app.blocks.chat import ChatBlock
from app.blocks.formula_executor_v2 import FormulaExecutorV2Block
from app.blocks.knowledge import KnowledgeBlock
from app.blocks.vector_search import VectorSearchBlock
from tests import llm_fakes

FAMILIES = ["openai_compatible", "anthropic"]


async def _run_chat():
    env = await ChatBlock().execute({"prompt": "say hi"}, {})
    return env, env["result"]


async def _run_knowledge():
    collection = f"rep_{uuid.uuid4().hex[:10]}"
    seeded = await VectorSearchBlock().execute(
        [{"text": "Concrete must be moist-cured for seven days.", "metadata": {"page": 1}}],
        {"operation": "add", "collection": collection})
    assert seeded["status"] == "success", seeded
    env = await KnowledgeBlock().execute(
        {"question": "how long is concrete cured?"}, {"action": "ask", "collections": [collection]})
    return env, env["result"]


async def _run_formula():
    env = await FormulaExecutorV2Block().execute(
        {"task": "slab area", "variables": {"length_m": 10, "width_m": 8}}, {})
    return env, env["result"]


async def _run_capture():
    block = CaptureBlock()
    out = await block.process("Grid B-C, pour 2", {"action": "structure"})
    return {"status": out.get("status", "success")}, out


RUNNERS = {
    "chat": (_run_chat, "Hello there."),
    "knowledge": (_run_knowledge, "Seven days [Source 1]."),
    "formula_executor_v2": (_run_formula, "result = length_m * width_m"),
    "capture": (_run_capture, json.dumps({"clean_text": "Grid B-C", "tags": ["grid"]})),
}


@pytest.fixture(autouse=True)
def _standalone(monkeypatch, tmp_path):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


@pytest.mark.parametrize("family", FAMILIES)
@pytest.mark.parametrize("block_name", sorted(RUNNERS))
async def test_block_reports_the_configured_provider(monkeypatch, block_name, family):
    run, answer = RUNNERS[block_name]
    llm_fakes.configure(monkeypatch, family, model=f"{family}-model")
    reply = llm_fakes.anthropic_reply if family == "anthropic" else llm_fakes.openai_reply
    calls = llm_fakes.install(monkeypatch, lambda body, req: reply(answer, model=body["model"]))

    env, result = await run()

    assert env["status"] == "success", (block_name, env)
    assert result["provider"] == family
    assert result["model"] == f"{family}-model"
    assert calls, "the configured endpoint was not called"
    expected_url = (llm_fakes.ANTHROPIC_BASE + "/v1/messages" if family == "anthropic"
                    else llm_fakes.OPENAI_BASE + "/chat/completions")
    assert {c["url"] for c in calls} == {expected_url}
    assert {c["body"]["model"] for c in calls} == {f"{family}-model"}


@pytest.mark.parametrize("block_name", sorted(RUNNERS))
async def test_block_refuses_without_a_provider(monkeypatch, block_name):
    run, answer = RUNNERS[block_name]
    llm_fakes.clear(monkeypatch)
    calls = llm_fakes.install(monkeypatch, lambda body, req: llm_fakes.openai_reply(answer))

    env, result = await run()

    assert env["status"] == "error", (block_name, env)
    assert "no LLM provider configured" in result["error"]
    assert result.get("error_kind") == "unavailable"
    assert calls == []
