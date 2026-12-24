"""The store containers libraries and reasoning_engine give back what the block they ask answers, a refusal included."""

from __future__ import annotations

import asyncio
import sys

import pytest

from block_store.containers.libraries import LibrariesContainer
from block_store.containers.reasoning_engine import ReasoningEngineContainer

BILL = [{"item_key": "c30", "quantity": 100, "unit": "m3", "rate": 300}, {"item_key": "rebar", "quantity": 40, "unit": "t", "rate": 3000}]


@pytest.fixture(autouse=True)
def _blocks_of_this_test(monkeypatch):
    """Inside a server all containers share its one learning engine; each test here starts with a new one."""
    if server := sys.modules.get("app.dependencies"):
        monkeypatch.setattr(server, "block_instances", {})


def _ask(container, given, params=None):
    return asyncio.run(container().process(given, params))


def _compute(**given):
    return _ask(LibrariesContainer, {"action": "library_compute", **given})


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
    {"library": "sympy", "function": "sympify", "args": ["__import__('os').getcwd()"]},  # ran as Python and gave the folder
    {"library": "numpy", "function": "loadtxt", "args": [__file__], "kwargs": {"dtype": "str"}},  # gave the file's text
    {"library": "numpy", "function": "genfromtxt", "args": [__file__]}, {"library": "numpy", "function": "savetxt", "args": ["x.txt", [1]]},
    {"library": "pandas", "function": "read_csv", "args": [__file__]}, {"library": "yaml", "function": "unsafe_load", "args": ["!!python/object/apply:os.getcwd []"]},
    {"library": "yaml", "function": "safe_load", "args": ["a: 1"]}, {"library": "numpy", "function": "mean.__globals__", "args": [[1]]},
    {"library": "numpy", "function": "zeros", "args": [10 ** 9]}, {"library": "os", "function": "getcwd"},
    {"library": " ", "function": "x"}, {"library": 5, "function": "x"}, {"library": ["numpy"], "function": "mean"}, {"library": "numpy"}, {},
])
@pytest.mark.parametrize("config", [None, {"allow_dynamic_import": True}])
def test_only_the_functions_on_the_list_are_run(given, config):
    """Any function of a listed library was: text as Python, any file read or written."""
    out = asyncio.run(LibrariesContainer(config=config).process({"action": "library_compute", **given}))
    assert out["status"] == "error" and "result" not in out and "mean" in out["functions"]["numpy"]


@pytest.mark.parametrize("function,args,kwargs,answer", [
    ("mean", [[2, 4, 9]], {}, 5.0), ("percentile", [[1, 2, 3, 4, 5], 75], {}, 4.0), ("std", [[2, 4]], {"ddof": 0}, 1.0),
    ("interp", [2.5, [1, 2, 3], [10, 20, 40]], {}, 30.0), ("linalg.solve", [[[2, 0], [0, 4]], [6, 8]], {}, [3.0, 2.0]), ("max", [[3, 7]], {}, 7),
])
def test_a_listed_function_is_worked_on_figures(function, args, kwargs, answer):
    assert _compute(library="numpy", function=function, args=args, kwargs=kwargs)["result"] == answer


@pytest.mark.parametrize("args,kwargs", [
    (["x"], {}), ([["1", "2"]], {}), ([[1, None]], {}), ([{"a": 1}], {}), ([[1, float("nan")]], {}), ([[10 ** 400]], {}), ("1,2", {}), ([], {}), (None, {}), ([[]], {}),
    ([[1, 2]], {"dtype": "str"}), ([[1, 2]], "axis"), ([[1, 2]], {"axis": 7}), ([[1, [2, 3]]], {}),
])
def test_what_is_no_figure_is_refused(args, kwargs):
    out = _compute(library="numpy", function="mean", args=args, kwargs=kwargs)
    assert out["status"] == "error" and out["error"].strip() and "result" not in out


@pytest.mark.parametrize("module", ["this", "app.main", "os", " ", 5, "sympy.core"])
def test_a_module_that_is_not_listed_is_not_looked_at(module):
    """It was imported, which runs it."""
    sys.modules.pop("this", None)
    assert _ask(LibrariesContainer, {"action": "library_check", "module": module})["status"] == "error" and "this" not in sys.modules


def test_the_container_claims_as_many_libraries_as_it_lists():
    info = _ask(LibrariesContainer, {"action": "library_info"})
    assert f" {info['total_libraries']} " in LibrariesContainer.description and "100" not in LibrariesContainer.description
    assert _ask(LibrariesContainer, {"action": "library_check", "module": "numpy"})["version"][0].isdigit()


def test_an_action_of_the_container_is_not_handed_on_as_the_blocks_own():
    """drawing_qto and historical_benchmark answered that they know no such action, whatever was asked of them."""
    assert "item is required" in _ask(LibrariesContainer, {"action": "benchmark_lookup"})["error"]
    assert "item is required" in _ask(LibrariesContainer, {}, {"action": "benchmark_lookup"})["error"]
    assert "item is required" in _ask(LibrariesContainer, {"action": "benchmark_lookup"}, {"action": "benchmark_lookup"})["error"]
    refused = _ask(LibrariesContainer, {"action": "benchmark_lookup"}, {"action": "record"})  # neither is guessed
    assert refused["status"] == "error" and "action is said" in refused["error"]
    assert "action must be" not in _ask(LibrariesContainer, {"action": "drawing_qto"})["error"]


def test_the_files_a_container_is_asked_for_without_one_are_no_success():
    for action in ("bim_extract", "primavera_parse", "drawing_qto", "boq_process", "recommend"):
        assert _ask(LibrariesContainer, {"action": action})["status"] == "error", action


def test_what_the_container_was_taught_stays_with_it():
    """Each call asked a new learning engine, so every correction was called recorded and was gone."""
    container = LibrariesContainer()
    counts = [asyncio.run(container.process({"action": "learn", "correction_data": {"formula_id": "slab", "predicted": 10, "actual": a}}))["sample_count"]
              for a in (11, 12, 13)]
    assert counts == [1, 2, 3]
    assert asyncio.run(container.process({"action": "tier_status"}))["total_formulas"] == 1


def test_the_reasoning_container_gives_the_blocks_own_figures():
    out = _ask(ReasoningEngineContainer, {"action": "reason", "boq_data": BILL, "historical_benchmarks": {"c30": {"avg_cost": 240}}})
    assert out["status"] == "success" and out["reasoning"]["variances"][0]["variance_pct"] == 25.0


def test_the_reasoning_container_promises_only_what_the_store_holds():
    """Four of its five blocks are not in the Store, and it offered eleven actions that could only fail."""
    health = _ask(ReasoningEngineContainer, {"action": "health_check"})
    assert health["all_blocks_registered"] is True
    actions = [a for group in _ask(ReasoningEngineContainer, {"action": "list_actions"})["actions"].values() for a in group]
    given = {"boq_data": BILL, "historical_benchmarks": {"c30": {"avg_cost": 240}}}
    assert all(_ask(ReasoningEngineContainer, {"action": a, **given})["status"] == "success" for a in actions)
    refused = _ask(ReasoningEngineContainer, {"action": "vault_store", **given})
    assert refused["status"] == "error" and set(refused["available_actions"]) == set(actions)
    for word in ("evidence", "credib", "predict", "forecast"):
        assert word not in ReasoningEngineContainer.description.lower() and word not in str(ReasoningEngineContainer.ui_schema).lower()


@pytest.mark.parametrize("bill", [BILL, "bill", {"c30": 5}, [5]])
def test_a_pipeline_with_nothing_worked_is_no_success(bill):
    out = _ask(ReasoningEngineContainer, {"action": "reason", "boq_data": bill})
    assert out["status"] == "error" and out["error"].strip() and "reasoning" not in out
