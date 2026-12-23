"""Pint validation â€” ported The_Fork app/blocks/validation_pipeline.py.

Five-stage (syntactic / dimensional / physical / empirical / operational)
numeric validation with Pint dimensional analysis and file-backed
empirical ranges. Tests are ported from The_Fork
tests/test_validation_pipeline.py and adapted to the Store's envelope.
"""
from __future__ import annotations

import asyncio

import pytest

from app.blocks.pint_validation import PintValidationBlock


@pytest.fixture
def block():
    return PintValidationBlock()


def _run(coro):
    return asyncio.run(coro)


async def _process(block, payload):
    result = await block.process(payload)
    assert result.get("status") == "success"
    return result


def _stage(result, name):
    return result["stages"][name]


# -- stage 1: syntactic -----------------------------------------------------

@pytest.mark.parametrize("payload", [
    {"value": None, "context": {"metric": "temperature_degc"}},  # nothing given was answered "success" until now
    {"claim": "   "}, {"value": None, "claim": ""}, {"text": "\n\t"}, {"description": " ", "unit": "m"},
    {"claim": "the wall is strong enough"}, {"claim": 12345}, "   ",
])
def test_nothing_to_validate_is_refused_and_never_passed(block, payload):
    result = _run(block.process(payload))
    assert result["status"] == "error" and result["error"].strip()
    assert "overall" not in result and "stages" not in result
    assert _run(block.execute(payload))["status"] == "error"


def test_syntactic_failure_short_circuits(block):
    result = _run(_process(block, {"value": "", "context": {"metric": "temperature_degc"}}))
    assert result["overall"] == "fail"
    assert result["first_failure"] == "syntactic"
    assert "skipped" in _stage(result, "physical")["reason"]


@pytest.mark.parametrize("claim,overall", [
    ("a 6 m span on a 400 mm deep beam", "pass"),       # 15 to 1
    ("a 24 m span on a 300 mm deep beam", "fail"),      # 80 to 1, more than 50
    ("forty metres span on a fifty millimetre section", "fail"),
])
def test_a_claim_with_figures_is_still_judged(block, claim, overall):
    assert _run(_process(block, {"claim": claim}))["overall"] == overall


@pytest.mark.parametrize("payload,says", [
    ({"value": 5, "unit": 5}, "unit must be text"),
    ({"value": 5, "context": "concrete"}, "context must be an object"),
    ({"value": 5, "context": {"physical_min": "low"}}, "physical_min must be a number"),
])
def test_a_wrong_type_is_refused_in_words(block, payload, says):
    result = _run(block.process(payload))
    assert result["status"] == "error" and says in result["error"]


@pytest.mark.parametrize("value", ["nan", "inf", "-infinity"])
def test_a_figure_that_is_not_finite_fails_also_as_text(block, value):
    assert _run(_process(block, {"value": value}))["first_failure"] == "syntactic"


def test_syntactic_non_numeric_string_fails(block):
    result = _run(_process(block, {"value": "hello"}))
    assert result["first_failure"] == "syntactic"


def test_syntactic_nan_and_inf_fail(block):
    assert _run(_process(block, {"value": float("nan")}))["first_failure"] == "syntactic"
    assert _run(_process(block, {"value": float("inf")}))["first_failure"] == "syntactic"


def test_syntactic_string_numeric_coerces(block):
    result = _run(_process(block, {"value": "  42.5 ", "context": {"metric": "temperature_degc"}}))
    assert result["value"] == 42.5


def test_prose_claim_runs_physical_and_fails(block):
    """Leftover-hat L4: worded 40 m span on a 50 mm steel section fails Physical."""
    result = _run(_process(block, {
        "value": None,
        "claim": (
            "forty metres span on a fifty millimetre steel section "
            "with eight hundred kilonewtons per metre"
        ),
    }))
    assert _stage(result, "syntactic")["pass"] is True
    assert _stage(result, "physical")["pass"] is False
    assert result["first_failure"] == "physical"
    assert result.get("tier") == 4


# -- stage 2: dimensional (Pint) ---------------------------------------------

def test_dimensional_unrecognised_unit_fails(block):
    result = _run(_process(block, {"value": 5.9, "unit": "gibberish_unit"}))
    assert _stage(result, "dimensional")["pass"] is False
    assert result["first_failure"] == "dimensional"


def test_dimensional_construction_shorthand_m3_parses(block):
    result = _run(_process(block, {"value": 5.9, "unit": "m3", "context": {"material_type": "concrete"}}))
    assert _stage(result, "dimensional")["pass"] is True
    assert result["metric_inferred"] == "volume_m3"


def test_dimensional_currency_unit_stripped(block):
    result = _run(_process(block, {"value": 100, "unit": "USD/m3", "context": {"material_type": "concrete"}}))
    assert _stage(result, "dimensional")["pass"] is True


def test_dimensional_degC_offset_parsed(block):
    result = _run(_process(block, {"value": 5.9, "unit": "degC", "context": {"material_type": "concrete"}}))
    assert _stage(result, "dimensional")["pass"] is True


# -- stage 3: physical --------------------------------------------------------

def test_physical_negative_volume_fails(block):
    result = _run(_process(block, {"value": -1, "context": {"metric": "volume_m3", "material_type": "concrete"}}))
    assert _stage(result, "physical")["pass"] is False
    assert "below physical_min" in _stage(result, "physical")["reason"]


def test_physical_negative_temperature_allowed(block):
    result = _run(_process(block, {"value": -20, "unit": "degC", "context": {"material_type": "concrete"}}))
    assert _stage(result, "physical")["pass"] is True


# -- stage 4: empirical (file-backed ranges) ---------------------------------

def test_empirical_concrete_rate_in_range_passes(block):
    result = _run(_process(block, {
        "value": 200,
        "unit": "USD/m3",
        "context": {"material_type": "concrete", "metric": "rate_usd_per_m3"},
    }))
    assert _stage(result, "empirical")["pass"] is True


def test_empirical_out_of_range_fails(block):
    result = _run(_process(block, {
        "value": 1_000_000,
        "unit": "USD/m3",
        "context": {"material_type": "concrete", "metric": "rate_usd_per_m3"},
    }))
    assert _stage(result, "empirical")["pass"] is False
    assert result["first_failure"] == "empirical"


def test_empirical_borderline_flag_and_strict_mode(block):
    result = _run(_process(block, {
        "value": 700,
        "unit": "USD/m3",
        "context": {"material_type": "concrete", "metric": "rate_usd_per_m3"},
    }))
    assert _stage(result, "empirical")["pass"] is True
    assert result.get("borderline") is True

    strict = _run(_process(block, {
        "value": 700,
        "unit": "USD/m3",
        "context": {"material_type": "concrete", "metric": "rate_usd_per_m3", "strict": True},
    }))
    assert _stage(strict, "empirical")["pass"] is False
    assert "strict" in _stage(strict, "empirical")["reason"]


# -- the donor's own regression -------------------------------------------------

def test_5900_degc_delta_fails_empirical(block):
    """The NumPy code-gen bug that motivated this block: 5,900 Â°C vs 5.9 Â°C."""
    result = _run(_process(block, {"value": 5900.0, "unit": "delta_degC", "context": {"metric": "temperature_degc"}}))
    assert result["overall"] == "fail"
    assert result["first_failure"] == "empirical"


# -- envelope + refusal --------------------------------------------------------

def test_empty_input_is_an_error_envelope(block):
    r = _run(block.execute({}))
    assert r["block_id"] == "pint_validation"
    assert r["status"] == "error"
    assert "Provide" in r["error"]


def test_execute_wraps_success_as_ok_envelope(block):
    r = _run(block.execute({"value": 5.9, "unit": "delta_degC", "context": {"metric": "temperature_degc"}}))
    assert r["status"] == "ok"
    assert r["result"]["overall"] == "pass"
    assert r["result"]["stages"]["dimensional"]["pass"] is True


# -- found by a second pair of eyes -------------------------------------


@pytest.mark.parametrize("unit", ["9**9**9**9 m", "m**2**2**2", "(9)**9**9 m", "m^999999999", "m" * 200])
def test_a_unit_that_is_a_sum_to_work_out_is_refused(block, unit):
    """ "9**9**9**9 m" held the whole program and never came back."""
    out = _run(block.process({"value": 5, "unit": unit}))
    assert out["status"] == "error" and "unit" in out["error"]


@pytest.mark.parametrize("context", [
    {"empirical_min": "a", "empirical_max": 10}, {"empirical_min": 10, "empirical_max": 1}, {"metric": 5},
    {"material_type": ["x"]}, {"currency": 5}, {"duration_weeks": "nan", "available_weeks": 1}, {"slack_factor": "inf"},
])
def test_a_context_that_cannot_be_used_is_refused_in_words(block, context):
    out = _run(block.process({"value": 5, "unit": "m", "context": context}))
    assert out["status"] == "error" and "context." in out["error"]


def test_bounds_written_as_text_are_figures(block):
    inside = _run(block.process({"value": 5, "context": {"empirical_min": "1", "empirical_max": "10"}}))
    outside = _run(block.process({"value": 50, "context": {"empirical_min": "1", "empirical_max": "10"}}))
    assert (inside["overall"], outside["overall"], outside["first_failure"]) == ("pass", "fail", "empirical")


def test_a_decimal_comma_in_a_claim(block):
    """0,05 m was read as 5 m, and a 40 m span on it passed."""
    assert _run(block.process({"claim": "a 40 m span on a 0,05 m deep beam"}))["overall"] == "fail"
    assert _run(block.process({"claim": "a 7,5 m span on a 0,45 m deep beam"}))["overall"] == "pass"
    assert _run(block.process({"claim": "a 6,000 mm span on a 400 mm deep beam"}))["overall"] == "pass"


@pytest.mark.parametrize("unit", ["KZT/m3", "MYR/kg", "NGN"])
def test_every_currency_in_use_is_a_currency(block, unit):
    assert _run(block.process({"value": 300, "unit": unit}))["stages"]["dimensional"]["pass"] is True


def test_a_word_that_is_no_currency_is_no_unit(block):
    assert _run(block.process({"value": 300, "unit": "QQQ/m3"}))["first_failure"] == "dimensional"
