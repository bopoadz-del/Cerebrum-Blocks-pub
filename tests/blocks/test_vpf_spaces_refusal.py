"""validation_pipeline_fork must not pass a content-free (whitespace) claim.

Regression: {"claim": "   "} / {"text": "   "} returned overall 'pass' — a
prompt of spaces validated as a pass. A whitespace claim with no numeric
value must be refused.
"""
from __future__ import annotations

import asyncio

from app.blocks.validation_pipeline_fork import ValidationPipelineForkBlock


def _run(coro):
    return asyncio.run(coro)


def test_whitespace_claim_is_refused():
    b = ValidationPipelineForkBlock()
    for inp in ({"claim": "   "}, {"text": "   "}, {"claim": "\t \n  "}, {"description": "  "}):
        r = _run(b.process(inp))
        assert r["status"] == "refused", (inp, r)
        assert (r.get("result") or {}).get("overall") != "pass"


def test_empty_and_missing_are_refused():
    b = ValidationPipelineForkBlock()
    for inp in ({"claim": ""}, {}, "   "):
        r = _run(b.process(inp))
        assert r["status"] == "refused", (inp, r)


def test_real_prose_claim_still_runs():
    b = ValidationPipelineForkBlock()
    r = _run(b.process({"claim": "the slab is 10 m by 8 m, 0.2 m thick"}))
    assert r["status"] in ("ok", "failed"), r
    assert (r["result"].get("overall")) in ("pass", "fail")
    assert r["result"]["stages"]  # the five stages ran


def test_real_numeric_value_still_validates():
    b = ValidationPipelineForkBlock()
    # finite numeric with a unit — syntactic/dimensional run, overall decided
    r = _run(b.process({"value": 5.9, "unit": "degC",
                        "context": {"material_type": "concrete", "metric": "temperature_degc"}}))
    assert r["status"] in ("ok", "failed"), r
    assert set(r["result"]["stages"]) == {
        "syntactic", "dimensional", "physical", "empirical", "operational"
    }


def test_nonfinite_value_fails_not_passes():
    b = ValidationPipelineForkBlock()
    r = _run(b.process({"value": float("nan"), "unit": "m"}))
    assert r["status"] == "failed", r
    assert r["result"]["overall"] == "fail"
