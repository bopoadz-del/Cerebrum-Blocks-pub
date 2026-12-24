"""Tests for aviation_grounding_gate block scope enforcement."""

import pytest

from app.blocks.aviation_grounding_gate import AviationGroundingGateBlock


@pytest.fixture
def gate():
    return AviationGroundingGateBlock(config={})


@pytest.mark.asyncio
async def test_gate_passes_when_figure_is_cited(gate):
    result = await gate.process({
        "query": "What is the checked baggage allowance?",
        "answer": "Passengers may check up to 30 kg of baggage.",
        "citations": [
            {"text": "Checked baggage allowance is 30 kg per passenger on all routes."},
        ],
        "query_type": "weight",
    })
    assert result["status"] == "success"
    assert result["verdict"] == "pass"
    assert "Verify before operational use" in " ".join(result["required_disclaimers"])


@pytest.mark.asyncio
async def test_gate_blocks_fabricated_fare(gate):
    result = await gate.process({
        "query": "What is the fare from RUH to JED?",
        "answer": "The fare is 1,250 SAR.",
        "citations": [
            {"text": "Fares are subject to availability and seasonal pricing."},
        ],
        "query_type": "fare",
    })
    assert result["status"] == "success"
    assert result["verdict"] == "block"
    assert result["allowed_response"] is None
    assert "1250" in result["blocked_reason"]


@pytest.mark.asyncio
async def test_gate_blocks_weight_without_citation(gate):
    result = await gate.process({
        "query": "What is the maximum takeoff weight?",
        "answer": "The MTOW is 78,000 kg.",
        "citations": [],
        "query_type": "weight",
    })
    assert result["verdict"] == "block"


@pytest.mark.asyncio
async def test_gate_flags_weak_citation(gate):
    result = await gate.process({
        "query": "Fuel burn per hour?",
        "answer": "Fuel burn is approximately 2,400 kg per hour.",
        "citations": [
            {"text": "The aircraft consumes fuel during cruise."},
        ],
        "query_type": "fuel",
    })
    # Value not present, unit context absent -> block (score 0).
    assert result["verdict"] == "block"


@pytest.mark.asyncio
async def test_gate_passes_currency_with_symbol(gate):
    result = await gate.process({
        "query": "What is the business class fare?",
        "answer": "Business class is $2,500.",
        "citations": [
            {"text": "Business class fare: $2,500 round trip."},
        ],
        "query_type": "fare",
    })
    assert result["verdict"] == "pass"


@pytest.mark.asyncio
async def test_gate_blocks_when_numeric_answer_expected_but_missing(gate):
    result = await gate.process({
        "query": "How much does the ticket cost?",
        "answer": "Tickets are available on our website.",
        "citations": [
            {"text": "Tickets are available on our website."},
        ],
        "query_type": "fare",
    })
    assert result["verdict"] == "block"


@pytest.mark.asyncio
async def test_gate_does_not_mutate_answer_text(gate):
    answer = "The allowance is 30 kg."
    result = await gate.process({
        "query": "Allowance?",
        "answer": answer,
        "citations": [{"text": "Allowance is 30 kg."}],
        "query_type": "weight",
    })
    assert result["verdict"] == "pass"
    assert result["allowed_response"].startswith(answer)
    assert "30 kg" in result["allowed_response"]
    # The gate must not invent content inside the answer.
    assert "citation" not in result["allowed_response"].split("\n\n")[0]


@pytest.mark.asyncio
async def test_gate_does_not_alter_numeric_value(gate):
    result = await gate.process({
        "query": "Baggage allowance?",
        "answer": "30 kg.",
        "citations": [{"text": "30 kg allowance"}],
        "query_type": "weight",
    })
    assert "30 kg" in result["allowed_response"]
    assert "25 kg" not in result["allowed_response"]


# ---------------------------------------------------------------------------
# Bad-input / "success on nothing" guards. A safety gate must never return a
# `pass` verdict when there is no answer to verify. These reproduce the fault
# the owner found (verdict: pass on a text of spaces) and the related
# wrong-type / missing-field cases.
# ---------------------------------------------------------------------------

@pytest.mark.asyncio
async def test_gate_refuses_empty_answer(gate):
    result = await gate.process({
        "query": "What is the baggage allowance?",
        "answer": "",
        "citations": [{"text": "Allowance is 30 kg."}],
        "query_type": "weight",
    })
    assert result["verdict"] != "pass"
    assert result.get("allowed_response") is None


@pytest.mark.asyncio
async def test_gate_refuses_whitespace_answer(gate):
    result = await gate.process({
        "query": "What is the baggage allowance?",
        "answer": "   ",
        "citations": [{"text": "Allowance is 30 kg."}],
        "query_type": "weight",
    })
    assert result["verdict"] != "pass"


@pytest.mark.asyncio
async def test_gate_refuses_whitespace_query_and_no_answer(gate):
    # The exact degenerate case: a whitespace query with no answer previously
    # returned verdict: pass. A gate cannot pass an empty answer.
    result = await gate.process({"query": "   "})
    assert result["verdict"] != "pass"


@pytest.mark.asyncio
async def test_gate_refuses_non_string_answer(gate):
    result = await gate.process({
        "query": "fare?",
        "answer": 12345,
        "citations": [],
        "query_type": "fare",
    })
    assert result["verdict"] != "pass"
    assert result["status"] == "error"


@pytest.mark.asyncio
async def test_gate_refuses_non_dict_input(gate):
    result = await gate.process(12345)
    assert result["verdict"] != "pass"
    assert result["status"] == "error"


@pytest.mark.asyncio
async def test_gate_refuses_non_list_citations(gate):
    result = await gate.process({
        "query": "fare?",
        "answer": "The fare is 1,250 SAR.",
        "citations": "not-a-list",
        "query_type": "fare",
    })
    assert result["verdict"] != "pass"
    assert result["status"] == "error"


@pytest.mark.asyncio
async def test_gate_still_passes_a_grounded_answer_after_guards(gate):
    # Regression: the guards must not break the normal grounded-answer path.
    result = await gate.process({
        "query": "What is the checked baggage allowance?",
        "answer": "Passengers may check up to 30 kg of baggage.",
        "citations": [{"text": "Checked baggage allowance is 30 kg per passenger."}],
        "query_type": "weight",
    })
    assert result["verdict"] == "pass"


@pytest.mark.asyncio
@pytest.mark.parametrize("answer, source, verdict", [
    ("The fare is 2,500 USD.", "Economy fare: SAR 2,500.", "block"),
    ("The limit is 500 kg.", "The limit is 500 lb.", "block"),
    ("The fare is 250 SAR.", "Economy fare SAR 1,250.", "block"),
    ("The limit is 2000 kg.", "The limit is 1,200 kg.", "block"),
    ("The limit is 1200 kg [1].", "The limit is 1,200 kg.", "pass"),
    ("1. The limit is 1,200 kg.", "Limits (kg): 1200 per position.", "pass"),
    ("The limit is 1,200 kg [2].", "The limit is 1,200 kg.", "block"),  # there is no citation 2
])
async def test_a_figure_is_the_whole_number_with_its_own_unit(gate, answer, source, verdict):
    result = await gate.process({"query": "limit?", "answer": answer, "citations": [{"text": source}]})
    assert result["verdict"] == verdict, result["figure_checks"]
