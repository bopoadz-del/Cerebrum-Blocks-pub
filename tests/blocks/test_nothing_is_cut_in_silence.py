"""A list that is not whole says so, or gives how many there are."""
from __future__ import annotations

import asyncio

import pytest

from app.blocks.code import CodeBlock
from app.containers.construction import ConstructionContainer


@pytest.fixture
def ask():
    container = ConstructionContainer()
    return lambda action, **given: asyncio.run(container.process(given, {"action": action}))


@pytest.mark.parametrize("many", [3, 45])
def test_each_bill_line_and_each_question_is_in_the_register(ask, many):
    lines = [{"description": f"Door {n}"} for n in range(many)]
    log = ask("submittal_log_generator", boq=lines, spec_sections=[{"value": f"Clause {n}"} for n in range(many)])
    drawings = [s for s in log["submittal_register"] if s["type"] == "Shop Drawing"]
    assert [s["description"] for s in drawings] == [f"Door {n}" for n in range(many)] and log["total_submittals"] == len(log["submittal_register"]) == 2 * many + 5
    rfis = ask("rfi_generator", issues=[{"description": f"Which size at {n}?"} for n in range(many)])
    assert rfis["total_rfis"] == len(rfis["rfis"]) == many


@pytest.mark.parametrize("many", [4, 61])
def test_each_duty_of_a_contract_and_each_activity_is_there(ask, many):
    text = "\n".join(f"The Contractor shall supply item {n} on time." for n in range(many))
    assert len(ConstructionContainer()._extract_obligations(text)) == many
    out = ask("progress_tracker", planned_percent=10, actual_percent=9, activities=[{"name": f"A{n}", "planned_percent": 5, "actual_percent": 4} for n in range(many)])
    assert [a["activity"] for a in out["activities"]] == [f"A{n}" for n in range(many)]
    out = ask("warranty_maintenance_schedule", systems=[{"name": f"Unit {n}", "type": "mechanical"} for n in range(many)])
    assert {t["system"] for t in out["maintenance_schedule"]} == {f"Unit {n}" for n in range(many)}


def test_what_stands_late_in_a_text_is_read_too():
    text = "words " * 2000 + "\n" + "\n".join(f"{n} nos Fire Doors" for n in range(1, 71))
    found = ConstructionContainer()._extract_measurements_advanced(text, {})
    assert sum(m["type"] == "count" for m in found) == 70


def test_a_programs_output_that_is_cut_says_so(monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    ask = lambda code: asyncio.run(CodeBlock().process({"code": code, "language": "python"}, {"operation": "execute"}))  # noqa: E731
    whole, cut = ask("print('x' * 50)"), ask("print('x' * 20000)")
    if whole["status"] != "success":
        pytest.skip(whole["error"])
    assert whole["output_cut_short"] is False and cut["output_cut_short"] is True and len(cut["output"]) == 10_000
