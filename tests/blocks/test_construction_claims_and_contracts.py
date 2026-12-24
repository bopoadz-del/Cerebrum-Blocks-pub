"""A claim rests on events that were given, and a contract is given by its sentences.

Before: without events ``claims_builder`` made up two, 35 days and 73,000 of cost, and a "settlement range" from 70 % of the
claim; ``process_contract`` judged the contract's value, obligations and risk by patterns of its own."""

from __future__ import annotations

import asyncio
import json

import pytest

from app.blocks.spec_analyzer import SpecAnalyzerBlock
from app.containers.construction import ConstructionContainer

EVENT = {"description": "Late access to the yard", "delay_days": 12, "date": "2026-03-02", "responsibility": "employer", "cost_impact": 9000}


def _ask(given, action, **beside):
    made = ConstructionContainer()
    made.wire("spec_analyzer", SpecAnalyzerBlock())
    return asyncio.run(made.process(given, {"action": action, **beside}))


@pytest.mark.parametrize("given,word", [({}, "give delay_events"), ({"delay_events": []}, "give delay_events"), ({"delay_events": ["late"]}, "a list of events"), ({"delay_events": [{}]}, "description"),
                                        ({"delay_events": [{"description": "Rain"}]}, "Rain"), ({"delay_events": [{**EVENT, "delay_days": "12"}]}, "number of days")])
def test_without_events_there_is_no_claim(given, word):
    out = _ask(given, "claims_builder")
    assert out["status"] == "error" and word in out["error"] and "DE-001" not in json.dumps(out)


@pytest.mark.parametrize("events,days,cost", [([EVENT], 12, 9000), ([EVENT, {**EVENT, "description": "Flood", "delay_days": 3, "cost_impact": 1000}], 15, 10000)])
def test_the_claim_holds_what_was_given_and_no_settlement(events, days, cost):
    out = _ask({"delay_events": events}, "claims_builder")
    assert out["status"] == "success" and out["delay_summary"]["total_delay_days"] == days and out["quantum_calculation"]["total_claim"] == cost
    assert "settlement_range" not in json.dumps(out) and "claim_strength" not in out["risk_assessment"]


@pytest.mark.parametrize("text,value,sentence", [
    ("The Contract Price is USD 4-5 million. The Contractor shall under no circumstances sublet.", None, "The Contract Price is USD 4-5 million."),
    ("Retention of 10 % is released after 12 months.", "10", "Retention of 10 % is released after 12 months.")])
def test_a_contract_is_given_by_its_sentences(text, value, sentence):
    out = _ask({"extracted_text": text}, "process_contract")
    assert out["status"] == "success" and sentence in {row["sentence"] for row in [*out["facts"], *out["not_read"]] if "sentence" in row}, out
    if value:
        assert value in {str(f["value"]) for f in out["facts"]}
    for name in ("extracted_clauses", "key_obligations", "financial_terms", "risk_assessment", "summary"):
        assert out[name] is None


def test_a_claim_with_a_contract_gives_the_contracts_facts(tmp_path):
    fitz = pytest.importorskip("fitz")
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "Notice of delay shall be given within 28 days.")
    doc.save(tmp_path / "contract.pdf")
    out = _ask({"delay_events": [EVENT]}, "claims_builder", contract_file=str(tmp_path / "contract.pdf"))
    assert out["entitlement_analysis"]["contract_facts"][0]["sentence"] == "Notice of delay shall be given within 28 days."
    asked = _ask({"delay_events": [EVENT], "contract_file": str(tmp_path / "contract.pdf")}, "claims_builder")
    assert asked["status"] == "error" and "contract_file is the program's to say" in asked["error"]
