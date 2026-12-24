"""Tests for the aviation cargo block."""

import pytest

from app.blocks.aviation_cargo_kit import AviationCargoKitBlock
from app.blocks.aviation_grounding_gate import AviationGroundingGateBlock


class _FakeVectorSearch:
    def __init__(self, results):
        self.results = results

    async def process(self, input_data, params=None):
        return {"results": self.results}


class _FakeChat:
    def __init__(self, answer):
        self.answer = answer

    async def process(self, input_data, params=None):
        return {"text": self.answer}


@pytest.fixture
def grounded_citations():
    return [
        {"text": "Business class fare is $2,500 round trip.", "id": "doc1"},
        {"text": "Economy fare is 1,200 SAR.", "id": "doc2"},
    ]


@pytest.mark.asyncio
async def test_cargo_kit_applies_safety_critical_gate():
    citations = [
        {"text": "Maximum pallet weight is 3,000 kg.", "id": "doc1"},
    ]
    block = AviationCargoKitBlock()
    block.wire("vector_search", _FakeVectorSearch(citations))
    block.wire("chat", _FakeChat("Maximum pallet weight is 3,000 kg."))
    block.wire("aviation_grounding_gate", AviationGroundingGateBlock())

    result = await block.process({
        "query": "What is the maximum pallet weight?",
        "project_id": "proj_1",
    })

    assert result["status"] == "success"
    assert result["domain"] == "cargo"
    assert result["verdict"] == "pass"
    assert any("safety-critical" in d.lower() for d in result["disclaimers"])


@pytest.mark.asyncio
async def test_cargo_kit_blocks_ungrounded_weight():
    citations = [
        {"text": "Cargo handling procedures must be followed.", "id": "doc1"},
    ]
    block = AviationCargoKitBlock()
    block.wire("vector_search", _FakeVectorSearch(citations))
    block.wire("chat", _FakeChat("Maximum pallet weight is 5,000 kg."))
    block.wire("aviation_grounding_gate", AviationGroundingGateBlock())

    result = await block.process({
        "query": "What is the maximum pallet weight?",
        "project_id": "proj_1",
    })

    assert result["domain"] == "cargo"
    assert result["verdict"] == "block"
    assert result["answer"] is None


@pytest.mark.asyncio
async def test_domain_kit_requires_project_id():
    block = AviationCargoKitBlock()
    result = await block.process({"query": "What is the fare?"})
    assert result["status"] == "error"
    assert "project_id" in result["blocked_reason"]


@pytest.mark.asyncio
async def test_cargo_kit_gives_a_failed_chat_as_an_error_not_as_the_answer(grounded_citations):
    block = AviationCargoKitBlock()
    block.wire("vector_search", _FakeVectorSearch(grounded_citations))
    block.wire("aviation_grounding_gate", AviationGroundingGateBlock(config={}))

    class _NoChat:
        async def process(self, input_data, params=None):
            return {"status": "error", "error": "no API key"}

    block.wire("chat", _NoChat())
    result = await block.process({"query": "What do the documents say?", "project_id": "p1"})
    assert result["status"] == "error"
    assert "no API key" in result["error"]
    assert result["answer"] is None
