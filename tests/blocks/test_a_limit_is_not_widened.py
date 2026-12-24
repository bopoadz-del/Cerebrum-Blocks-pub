"""A limit the product gives is not widened by another field of a request, nor where the request gives nothing.

The same field said twice is refused by one_call. These are the ways around it: a level the operator has set, a slack for
the product's own range, a unit the product did not name, and a status that told of every formula."""

from __future__ import annotations

import asyncio

import pytest

from app.blocks.learning_engine import LearningEngineBlock
from app.blocks.pint_validation import PintValidationBlock
from app.blocks.sandbox import SandboxBlock


def _run(block, given, params=None):
    return asyncio.run(block.process(given, params or {}))


@pytest.mark.parametrize("config,beside,level", [("isolated", {}, "none"), ("isolated", {}, "strict"), ("isolated", {}, None), ("strict", {"level": "isolated"}, None), (" Isolated", {}, "permissive")])
@pytest.mark.parametrize("code,language", [("result = 1", "python"), ("console.log(1)", "javascript")])
def test_isolated_is_not_taken_away(monkeypatch, config, beside, level, code, language):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    monkeypatch.delenv("SANDBOX_RUNNER_URL", raising=False)
    out = _run(SandboxBlock(config={"default_level": config}), {"action": "execute", "code": code, "language": language, **({"level": level} if level else {})}, beside)
    assert out["success"] is False and out["blocked"] is True and "SANDBOX_RUNNER_URL" in out["error"]


@pytest.mark.parametrize("given", [{"slack_factor": 100}, {"context": {"slack_factor": 100}}])
@pytest.mark.parametrize("product", [{"empirical_max": 40}, {"empirical_min": 90, "empirical_max": 100}])
def test_a_request_gives_the_products_range_no_slack(given, product):
    out = _run(PintValidationBlock(), {"value": 60, "unit": "m3", **given}, {"context": product})
    assert out["status"] == "error" and "slack_factor" in out["error"]
    own = _run(PintValidationBlock(), {"value": 60, "unit": "m3"}, {"context": {**product, "slack_factor": 2}})
    assert own["overall"] == "pass" and _run(PintValidationBlock(), {"value": 60, "unit": "m3"}, {"context": product})["overall"] == "fail"


@pytest.mark.parametrize("bound,stage", [("physical_max", "physical"), ("empirical_max", "empirical")])
@pytest.mark.parametrize("unit,value,fine", [("km3", 39, False), ("m3", 39, True), ("m3", 41, False), ("l", 39000, True), ("l", 41000, False)])
def test_the_products_bound_is_in_the_metrics_own_unit(bound, stage, unit, value, fine):
    out = _run(PintValidationBlock(), {"value": value, "unit": unit}, {"context": {"metric": "volume_m3", bound: 40}})
    assert out["stages"][stage]["pass"] is fine, out["stages"][stage]


def test_the_status_of_one_formula_tells_of_no_other():
    block = LearningEngineBlock()
    for name, actual in (("mine", 110), ("theirs", 120)):
        assert _run(block, {"operation": "record_correction", "formula_id": name, "predicted": 100, "actual": actual})["status"] == "success"
    for given, beside in (({"operation": "status"}, {"formula_id": "mine"}), ({"operation": "status", "formula_id": "mine"}, {})):
        out = _run(block, given, beside)
        assert set(out["formula_summary"]) == {"mine"} and out["total_formulas"] == 1 and "theirs" not in str(out)
    assert _run(block, {"operation": "status", "formula_id": "nobodys"})["formula_summary"] == {}
    assert set(_run(block, {"operation": "status"})["formula_summary"]) == {"mine", "theirs"}
