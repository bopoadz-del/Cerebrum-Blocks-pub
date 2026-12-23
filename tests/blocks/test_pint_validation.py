"""pint_validation: one figure in five stages, and a plain word for what was not checked."""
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


@pytest.mark.parametrize("span,depth,overall", [
    ("6 m", "400 mm", "pass"),       # 15 to 1
    ("24 m", "300 mm", "fail"),      # 80 to 1, more than 50
    ("40 m", "0,05 m", "fail"), ("7,5 m", "0,45 m", "pass"), ("6,000 mm", "400 mm", "pass"), ("20 ft", "1 in", "fail"),
])
def test_a_named_span_and_depth_are_judged(block, span, depth, overall):
    for given in ({"span": span, "depth": depth}, {"context": {"span": span, "depth": depth}}, {"claim": "the roof beam, 1 off", "span": span, "depth": depth}):
        out = _run(_process(block, given))
        assert out["overall"] == overall and out["first_failure"] == (None if overall == "pass" else "physical")
        assert "span/depth" in _stage(out, "physical")["reason"]


@pytest.mark.parametrize("claim", [
    "a wall 60 m long and 200 mm thick", "a 300 m pipe of 100 mm", "The slab is 200 mm thick over a 30 m by 40 m floor",
    "a road of 4 km on 150 mm of base", "60 kN/m on a 100 mm wide strip 3 m deep",
    "forty metres span on a fifty millimetre steel section", "concrete at -500 MPa", "temperature was 5,900 °C", "Water at 3 bananas",
])
def test_a_sentence_is_neither_failed_nor_passed(block, claim):
    """Any two lengths 50 to 1 apart failed as an impossible beam, and everything else a sentence said passed."""
    for given in ({"claim": claim}, {"claim": claim, "context": {"duration_weeks": 1, "available_weeks": 2}}):
        out = _run(_process(block, given))
        assert out["overall"] == "not_judged" and out["first_failure"] is None
        assert _stage(out, "physical")["pass"] is None and "span and depth" in _stage(out, "physical")["reason"]
        assert {"syntactic", "dimensional", "physical", "empirical"} <= set(out["not_checked"])


@pytest.mark.parametrize("given", [
    {"span": "40 m"}, {"depth": "50 mm"}, {"span": 40, "depth": 0.05}, {"span": "40", "depth": "50 mm"}, {"span": "40 kg", "depth": "50 mm"},
    {"span": "0 m", "depth": "50 mm"}, {"span": "-4 m", "depth": "50 mm"}, {"span": "  ", "depth": "50 mm"}, {"span": ["4 m"], "depth": "5 mm"}, {"span": "9**9 m", "depth": "1 m"},
])
def test_a_span_or_depth_that_is_no_length_is_refused(block, given):
    out = _run(block.process({"value": 5, **given}))
    assert out["status"] == "error" and "together" in out["error"]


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
    {"material_type": ["x"]}, {"currency": 5}, {"strict": "false"}, {"slack_factor": 0.5}, {"duration_weeks": "nan", "available_weeks": 1}, {"slack_factor": "inf"},
])
def test_a_context_that_cannot_be_used_is_refused_in_words(block, context):
    out = _run(block.process({"value": 5, "unit": "m", "context": context}))
    assert out["status"] == "error" and "context." in out["error"]


def test_bounds_written_as_text_are_figures(block):
    inside = _run(block.process({"value": 5, "context": {"empirical_min": "1", "empirical_max": "10"}}))
    outside = _run(block.process({"value": 50, "context": {"empirical_min": "1", "empirical_max": "10"}}))
    assert (inside["overall"], outside["overall"], outside["first_failure"]) == ("pass", "fail", "empirical")


@pytest.mark.parametrize("unit", ["KZT/m3", "MYR/kg", "NGN"])
def test_every_currency_in_use_is_a_currency(block, unit):
    assert _run(block.process({"value": 300, "unit": unit}))["stages"]["dimensional"]["pass"] is True


def test_a_word_that_is_no_currency_is_no_unit(block):
    assert _run(block.process({"value": 300, "unit": "QQQ/m3"}))["first_failure"] == "dimensional"


# -- a bound, a unit and a currency mean what they say ---------------------------


@pytest.mark.parametrize("value,context,overall", [
    (5, {"empirical_min": 10}, "fail"), (15, {"empirical_min": 10}, "pass"), (5, {"empirical_max": 4}, "fail"), (3, {"empirical_max": 4}, "pass"),
    (-5, {"empirical_max": -6, "physical_min": -100}, "fail"), (6, {"empirical_min": 10, "slack_factor": 2}, "pass"),
    (6, {"empirical_min": 10, "slack_factor": 2, "strict": True}, "fail"),
    (300, {"empirical_min": 400, "material_type": "concrete", "metric": "rate_usd_per_m3"}, "fail"),
])
def test_a_bound_the_caller_gives_is_used_alone_too(block, value, context, overall):
    out = _run(_process(block, {"value": value, "context": context}))
    assert (out["overall"], out["first_failure"]) == (overall, None if overall == "pass" else "empirical")


@pytest.mark.parametrize("value,unit,metric,first_failure", [
    (30, "MPa", "compressive_mpa", None), (30000, "kPa", "compressive_mpa", None), (30, "N/mm2", "compressive_mpa", None),
    (30, "kg", "compressive_mpa", "dimensional"), (30, "Pa", "compressive_mpa", "empirical"), (30, "SAR", "compressive_mpa", "dimensional"),
    (300, "kg/m3", "rate_usd_per_m3", "dimensional"), (300, "USD/m2", "rate_usd_per_m3", "dimensional"), (250000, "l", "volume_m3", None),
])
def test_the_unit_is_held_against_the_metric(block, value, unit, metric, first_failure):
    out = _run(_process(block, {"value": value, "unit": unit, "context": {"material_type": "concrete", "metric": metric}}))
    assert out["first_failure"] == first_failure, out["stages"]


def test_a_density_is_not_taken_for_a_price(block):
    out = _run(_process(block, {"value": 2400, "unit": "kg/m3", "context": {"material_type": "concrete"}}))
    assert out["overall"] == "pass" and "metric_inferred" not in out and "empirical" in out["not_checked"]


@pytest.mark.parametrize("context", [{}, {"currency": "SAR"}, {"currency": "USD"}])
def test_the_units_own_currency_picks_the_range(block, context):
    asked = {"material_type": "concrete", "metric": "rate_usd_per_m3", "strict": True, **context}
    assert _run(_process(block, {"value": 1200, "unit": "SAR/m3", "context": asked}))["overall"] == "pass"
    assert _run(_process(block, {"value": 1200, "unit": "USD/m3", "context": asked}))["first_failure"] == "empirical"
    assert _run(_process(block, {"value": 1200, "unit": "SAR/m3", "context": {"material_type": "concrete"}}))["metric_inferred"] == "rate_usd_per_m3"


def test_a_currency_with_no_range_of_its_own_is_not_held_to_another(block):
    out = _run(_process(block, {"value": 30000, "unit": "JPY/m3", "context": {"material_type": "concrete", "metric": "rate_usd_per_m3"}}))
    assert out["overall"] == "pass" and "empirical" in out["not_checked"] and "JPY" in _stage(out, "empirical")["reason"]


@pytest.mark.parametrize("value,unit,context,below", [
    (-300, "degC", {}, True), (-300, None, {"metric": "temperature_degc"}, True), (-500, "degF", {}, True), (-1, "K", {}, True),
    (-300, "degC", {"physical_min": -1000}, True), (-273, "degC", {}, False), (-300, "delta_degC", {}, False), (-40, "°C", {}, False), (-20, "degF", {}, False),
])
def test_nothing_is_colder_than_absolute_zero(block, value, unit, context, below):
    physical = _stage(_run(_process(block, {"value": value, "unit": unit, "context": context})), "physical")
    assert (physical["pass"] is False and "absolute zero" in physical["reason"]) is below


def test_what_could_not_be_checked_is_named(block):
    out = _run(_process(block, {"value": 5}))
    assert out["overall"] == "pass" and out["not_checked"] == ["dimensional", "empirical", "operational"]
    assert _run(block.process({"value": 5, "unit": "  "}))["status"] == "error"
