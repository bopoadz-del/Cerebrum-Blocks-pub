"""A specification through the construction container: facts with their sentences, no "requirement", and no file by a path in text."""

from __future__ import annotations

import asyncio

import fitz
import pytest

from app.blocks.spec_analyzer import SpecAnalyzerBlock
from app.containers.construction import ConstructionContainer

TEXT = "03  CONCRETE\nConcrete strength shall be not less than 4,000 psi. Steel shall not be Grade 40. No test certificate is required for M25 blinding."


@pytest.fixture
def container():
    made = ConstructionContainer()
    made.wire("spec_analyzer", SpecAnalyzerBlock())
    return made


def _ask(container, given, **beside):
    return asyncio.run(container.process(given, {"action": "process_specification_full", **beside}))


def test_each_fact_is_an_item_with_its_sentence_and_nothing_is_called_a_requirement(container):
    out = _ask(container, {"extracted_text": TEXT})
    items = {i["value"]: i for i in out["spec_items"] if i["category"] == "Fact"}
    assert items["4000 psi"]["words_that_decide"] == ["shall", "not less than"]
    assert items["40"]["section"] == "Steel shall not be Grade 40." and items["40"]["meaning"] == "for the reader of the sentence" and "confidence" not in items["40"]
    assert out["divisions_found"] == [3] and "concrete" in out["materials_referenced"]
    for name in ("grade_requirements", "material_specs", "compliance_flags", "testing_requirements", "qa_qc_requirements"):
        assert out[name] is None
    assert [n["sentence"] for n in out["named"] if n["name"] == "test certificate"] == ["No test certificate is required for M25 blinding."]


@pytest.mark.parametrize("action", ["process_specification_full", "spec_analyze"])
def test_the_products_own_code_hands_a_file_and_a_request_names_none(container, tmp_path, action):
    path = tmp_path / "spec.pdf"
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "Steel shall not be Grade 40.")
    doc.save(path)
    out = _ask(container, {"file_path": path}, action=action)
    assert out["status"] == "success" and out["facts"][0]["sentence"] == "Steel shall not be Grade 40."
    assert _ask(container, {}, action=action, file_path=str(path))["facts"] == out["facts"]  # beside the input it is the program's
    out = _ask(container, {"file_path": str(path)}, action=action)
    assert out["status"] == "error" and "the program's to say" in out["error"]
