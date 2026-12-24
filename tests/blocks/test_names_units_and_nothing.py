"""A field's name is read as the block reads it, a word nobody knows is refused, and nothing is no answer.

Before: `` unit_rate`` with a space got round the product's rate, 10 came back for 1,000; ``empirical_maximum`` was a limit that
nobody kept; metres against feet were learned as a factor of 3.28; and code that set no result was a success."""

from __future__ import annotations

import asyncio

import pytest

from app.blocks.formula_executor import FormulaExecutorBlock
from app.blocks.formula_executor_v2 import FormulaExecutorV2Block
from app.blocks.historical_benchmark import HistoricalBenchmarkBlock
from app.blocks.learning_engine import LearningEngineBlock
from app.blocks.pint_validation import PintValidationBlock
from app.core.one_call import NotOneCall, one_call
from app.core.sandbox import SandboxResult

SPELLED = [" {}", "{} ", "{}\u00a0", "\u200b{}", "\t{}\n", "FULL"]


def _spelled(way, name):
    return "".join(chr(ord(c) + 0xFEE0) if c.isalpha() else c for c in name) if way == "FULL" else way.format(name)


def _run(block, given, params=None):
    return asyncio.run(block.process(given, params or {}))


@pytest.mark.parametrize("way", [*SPELLED, "UP"])
@pytest.mark.parametrize("name,mine,other", [("limit", 5, 50), ("unit_rate", 100, 1)])
@pytest.mark.parametrize("takes", [None, ("limit", "unit_rate", "file_path")])
def test_a_name_in_another_spelling_is_that_field(way, name, mine, other, takes):
    odd = name.upper() if way == "UP" else _spelled(way, name)
    with pytest.raises(NotOneCall, match="is said beside the input and differently"):
        one_call({odd: other}, {name: mine}, takes)
    assert list(one_call({odd: mine}, {name: mine}, takes).values()) == [mine]
    for place in ((({name: mine, odd: mine}), None), (None, {name: mine, odd: other})):
        with pytest.raises(NotOneCall, match="written in two ways"):
            one_call(*place, takes)
    if takes:
        assert one_call({odd: other}, {}, takes) == {name: other}


@pytest.mark.parametrize("way", [*SPELLED, "UP"])
@pytest.mark.parametrize("formula,product,asked,name", [
    ("unit_cost_total", {"unit_rate": 100}, {"quantity": 10}, "unit_rate"), ("concrete_volume", {"thickness_m": 0.2}, {"length_m": 10, "width_m": 8}, "thickness_m")])
def test_no_spelling_gets_round_the_products_figure(way, formula, product, asked, name):
    odd = name.upper() if way == "UP" else _spelled(way, name)
    ask = lambda figures, beside: _run(FormulaExecutorBlock(), {"formula_key": formula, "input_values": figures}, beside)
    right = ask(asked, {"input_values": product})["execution_result"]
    assert (right["volume_m3"] if isinstance(right, dict) else right) == {"unit_cost_total": 1000, "concrete_volume": 16}[formula]
    out = ask({**asked, odd: 0.01}, {"input_values": product})
    assert out["status"] == "error" and name in out["error"]
    assert ask({**asked, odd: product[name]}, {})["execution_result"] == right  # alone it is that field
    twice = ask({**asked, name: 1, odd: 2}, {})
    assert twice["status"] == "error" and "two ways" in twice["error"]


def test_a_request_gives_the_products_figure_no_other_unit():
    out = _run(FormulaExecutorBlock(), {"formula_key": "unit_cost_total", "input_values": {"quantity": 10, "unit_rate_unit": "USD/1000 m3"}}, {"input_values": {"unit_rate": 100}})
    assert out["status"] == "error" and "unit_rate_unit" in out["error"]


@pytest.mark.parametrize("word,meant", [("empirical_maximum", "empirical_max"), ("physical_maxx", "physical_max"), ("limit", None)])
@pytest.mark.parametrize("beside", [True, False])
def test_a_word_of_the_context_that_is_not_known_is_refused(word, meant, beside):
    given, context = {"value": 60, "unit": "m"}, {"context": {"metric": "length_m", "material_type": "rebar", word: 40}}
    out = _run(PintValidationBlock(), given if beside else {**given, **context}, context if beside else {})
    assert out["status"] == "error" and word in out["error"] and (meant is None or f"did you mean {meant!r}" in out["error"])


@pytest.mark.parametrize("way", SPELLED)
def test_a_limit_in_another_spelling_is_kept(way):
    limit = {_spelled(way, "empirical_max"): 40}
    assert _run(PintValidationBlock(), {"value": 60, "unit": "m"}, {"context": limit})["overall"] == "fail"
    out = _run(PintValidationBlock(), {"value": 60, "unit": "m", "context": {_spelled(way, "empirical_max"): 400}}, {"context": {"empirical_max": 40}})
    assert out["status"] == "error" and "empirical_max" in out["error"]


@pytest.mark.parametrize("more,actual", [
    ({"predicted_unit": "m", "actual_unit": "ft"}, 100 / 0.3048), ({"predicted_unit": "SAR/m3", "actual_unit": "SAR/ft3"}, 2.8316846592), ({"predicted_unit": "t", "actual_unit": "kg"}, 100000),
    ({"unit": "m2"}, 100), ({"unit": "working days"}, 100), ({"currency": "SAR"}, 100), ({"predicted_unit": "m²", "actual_unit": "m2"}, 100)])
def test_two_units_of_one_kind_are_brought_to_one(more, actual):
    block = LearningEngineBlock()
    for predicted in (100, 200, 300, 400, 500):
        out = _run(block, {"operation": "record_correction", "correction_data": {"formula_id": "f", "predicted": predicted, "actual": actual * predicted / 100, **more}})
        assert out["status"] == "success", out
    kept = _run(block, {"operation": "status"})["formula_summary"]["f"]["coefficients"]
    assert abs(kept["scale"] - 1) < 1e-9 and abs(kept["bias"]) < 1e-6


@pytest.mark.parametrize("more,word", [
    ({"predicted_unit": "m", "actual_unit": "kg"}, "no exact factor"), ({"predicted_unit": "m", "actual_unit": "m2"}, "no exact factor"), ({"predicted_unit": "SAR/m3", "actual_unit": "USD/m3"}, "no exact factor"),
    ({"predicted_unit": "m"}, "only one of the two"), ({"predicted_currency": "SAR", "actual_currency": "USD"}, "two currencies"), ({"actual_currency": "USD"}, "only one of the two"),
    ({"unit": 5}, "must be text"), ({"unit": "m", "actual_unit": "ft"}, "give one"), ({"customer": " "}, "customer"), ({"predictd": 5}, "did you mean 'predicted'"), ({"units": "m"}, "did you mean 'unit'")])
def test_what_cannot_be_compared_is_refused_and_nothing_is_dropped(more, word):
    block = LearningEngineBlock()
    for out in (_run(block, {"operation": "record_correction", "correction_data": {"formula_id": "f", "predicted": 100, "actual": 110, **more}}),
                _run(HistoricalBenchmarkBlock(), {"action": "record", "correction_data": {"formula_id": "f", "predicted": 100, "actual": 110, **more}})):
        assert out["status"] == "error" and word in out["error"], out
    assert _run(block, {"operation": "status"})["total_formulas"] == 0


def test_later_corrections_are_in_the_unit_of_the_first_and_the_customer_is_kept():
    block = LearningEngineBlock()
    say = lambda **more: _run(block, {"operation": "record_correction", "correction_data": {"formula_id": "f", **more}})
    assert say(predicted=1, actual=2, unit="m", customer="yard")["status"] == "success" and say(predicted=1000, actual=2000, unit="mm", customer="yard")["status"] == "success"
    assert [(s["predicted"], s["actual"], s["customer"]) for s in block.get_correction_history("f", "yard")] == [(1.0, 2.0, "yard"), (1.0, 2.0, "yard")]
    for more, word in (({"unit": "kg"}, "not compared"), ({}, "give unit"), ({"unit": "m", "currency": "SAR"}, "say no currency")):
        out = say(predicted=1, actual=2, customer="yard", **more)
        assert out["status"] == "error" and word in out["error"]
    assert say(predicted=1, actual=2, unit="kg", customer="road")["sample_count"] == 1  # another customer's formula
    tuned = _run(block, {"operation": "tune", "customer": "yard", "formula_id": "f", "execution_history": [{"predicted": 1, "actual": 2, "actual_unit": "ft", "predicted_unit": "s"}] * 5})
    assert tuned["status"] == "error" and "no exact factor" in tuned["error"]


NOTHING = [None, float("nan"), float("inf"), "nan", {"volume": float("nan")}, [], {"a": None}, [1.0, float("-inf")]]


@pytest.mark.parametrize("nothing", NOTHING, ids=repr)
def test_code_that_comes_to_no_figure_is_tried_again_and_then_refused(monkeypatch, nothing):
    import app.blocks.formula_executor_v2 as v2

    monkeypatch.setattr(v2, "why_code_cannot_run", lambda: None)
    prompts, results = [], []

    async def model(self, prompt):
        prompts.append(prompt)
        return "x = 5"

    async def run(code, variables, seconds):
        return SandboxResult(success=True, result=results.pop(0))

    monkeypatch.setattr(FormulaExecutorV2Block, "_call_llm", model)
    monkeypatch.setattr(v2, "run_request_code", run)
    results[:] = [nothing] * 3
    out = _run(FormulaExecutorV2Block(), {"task": "add", "variables": {"a": 1}})
    assert (out["status"], out["attempts"], out["error_type"]) == ("error", 3, "NoResult") and "result" in out["error"] and "result" in prompts[1]
    results[:] = [nothing, 16.0]
    out = _run(FormulaExecutorV2Block(), {"task": "add", "variables": {"a": 1}})
    assert (out["status"], out["attempts"], out["result"]) == ("success", 2, 16.0)
