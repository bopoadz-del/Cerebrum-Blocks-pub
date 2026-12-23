"""The store containers libraries and reasoning_engine give back what the block they ask answers, a refusal included."""

from __future__ import annotations

import asyncio

import pytest

from block_store.containers.libraries import LibrariesContainer
from block_store.containers.reasoning_engine import ReasoningEngineContainer

BILL = [{"item_key": "c30", "quantity": 100, "unit": "m3", "rate": 300}, {"item_key": "rebar", "quantity": 40, "unit": "t", "rate": 3000}]


def _ask(container, given, params=None):
    return asyncio.run(container().process(given, params))


@pytest.mark.parametrize("container,action", [
    (LibrariesContainer, "sympy_reason"), (LibrariesContainer, "formula_execute"), (LibrariesContainer, "learn"),
    (ReasoningEngineContainer, "reason"), (ReasoningEngineContainer, "sympy_reason"),
])
@pytest.mark.parametrize("given", [{}, {"text": "   ", "input": "  "}, {"boq_data": []}, {"input_values": {}}])
def test_nothing_in_is_refused_through_the_container(container, action, given):
    out = _ask(container, {"action": action, **given})
    assert out["status"] == "error" and out["error"].strip()
    assert "not registered" not in out["error"] and "holds no block" not in out["error"]


@pytest.mark.parametrize("given", [{}, None, 12345, "   "])
def test_no_action_is_refused(given):
    for container in (LibrariesContainer, ReasoningEngineContainer):
        assert _ask(container, given)["status"] == "error"


@pytest.mark.parametrize("sizes,volume,cost", [((10, 8, 0.2), 16.0, 1920.0), ((12, 5, "250 mm"), 15.0, 1800.0)])
def test_a_chain_through_the_libraries_container(sizes, volume, cost):
    """The volume, its cost, the bill against the drawing, and the correction learned: each is the block's own answer."""
    formula = {"action": "formula_execute", "formula_key": "concrete_volume", "input_values": dict(zip(("length_m", "width_m", "thickness_m"), sizes))}
    got = _ask(LibrariesContainer, formula)["result"]["volume_m3"]
    assert got == volume
    line = {"action": "formula_execute", "formula_key": "unit_cost_total", "input_values": {"quantity": f"{got} m3", "unit_rate": "120 EUR/m3"}}
    priced = _ask(LibrariesContainer, line)
    assert (priced["execution_result"], priced["unit"]) == (cost, "EUR")
    # the bill has half the volume: +100%, worth half the cost
    bill = {"action": "sympy_reason", "boq_data": [{"item_key": "slab", "quantity": got / 2, "rate": 120}], "drawing_data": {"slab": got}}
    (row,) = _ask(LibrariesContainer, bill)["variances"]
    assert (row["variance_pct"], row["cost_impact"]) == (100.0, cost / 2)
    learned = _ask(LibrariesContainer, {"action": "learn", "correction_data": {"formula_id": "slab", "predicted": 0, "actual": got}})
    assert learned["status"] == "success" and learned["sample_count"] == 1


def test_the_lists_are_the_blocks_own():
    assert _ask(LibrariesContainer, {"action": "formula_list"})["total_formulas"] == 34
    assert _ask(LibrariesContainer, {"action": "tier_status"})["total_formulas"] == 0
    health = _ask(LibrariesContainer, {"action": "health_check"})["sub_blocks"]
    assert (health["formula_executor"], health["sympy_reasoning"], health["learning_engine"]) == ("registered",) * 3


@pytest.mark.parametrize("given", [
    {"library": "os", "function": "getcwd"}, {"library": "subprocess", "function": "run", "args": ["whoami"]},
    {"library": "yaml", "function": "sys.exit"}, {"library": "yaml", "function": "__class__"}, {"library": "yaml", "function": "safe_load", "args": "a: 1"},
    {"library": " ", "function": "x"}, {"library": 5, "function": "x"}, {"library": "yaml"},
])
def test_a_request_reaches_the_listed_libraries_and_nothing_else(given):
    out = _ask(LibrariesContainer, {"action": "library_compute", **given})
    assert out["status"] == "error" and "result" not in out


def test_a_listed_library_is_worked():
    out = _ask(LibrariesContainer, {"action": "library_compute", "library": "yaml", "function": "safe_load", "args": ["a: 1"]})
    assert out["result"] == {"a": 1}


def test_the_pipeline_says_which_stages_did_not_work_and_makes_no_confidence_up():
    out = _ask(ReasoningEngineContainer, {"action": "reason", "boq_data": BILL, "historical_benchmarks": {"c30": {"avg_cost": 240}}})
    assert out["status"] == "partial" and out["overall_confidence"] is None and out["evidence_id"] is None
    assert out["reasoning"]["variances"][0]["variance_pct"] == 25.0
    assert set(out["stages_not_worked"]) == {"validation", "credibility", "evidence"}


@pytest.mark.parametrize("bill", [BILL, "bill", {"c30": 5}, [5]])
def test_a_pipeline_with_nothing_worked_is_no_success(bill):
    out = _ask(ReasoningEngineContainer, {"action": "reason", "boq_data": bill})
    assert out["status"] == "error" and out["error"].strip() and "overall_confidence" not in out
