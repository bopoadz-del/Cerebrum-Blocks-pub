"""recommendation_template judges figures that are there, in the caller's own currency.

Before: an empty list and a row without a figure both answered "No critical issues found.", every amount was printed as
USD, "failed" was no failure, and a row both late and over its cost was only late.
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from app.blocks.recommendation_template import RecommendationTemplateBlock

ROOT = Path(__file__).resolve().parents[2]


def _ask(rows=None, params=None, **more):
    given = more if rows is None else {"variance_data": rows, **more}
    return asyncio.run(RecommendationTemplateBlock().process(given, params or {}))


@pytest.mark.parametrize("given", [None, {}, "", "   ", 12345, [], "words", {"variance_data": []}, {"variance_data": None},
                                   {"variance_data": "x"}, {"variance_data": ["x"]}, {"variance_data": [5]}, {"text": "   "}])
def test_nothing_to_judge_is_refused_with_a_reason(given):
    out = asyncio.run(RecommendationTemplateBlock().process(given, {}))
    assert out["status"] == "error" and out["error"].strip()
    assert "recommendation_text" not in out


@pytest.mark.parametrize("row,why", [
    ({"item": "x"}, "no figure or result"), ({"item": "x", "variance_pct": "  "}, "no figure or result"), ({}, "no figure or result"),
    ({"item": "x", "cost_impact": 42000}, "give variance_pct"),
])
def test_rows_without_a_figure_are_refused(row, why):
    out = _ask([row])
    assert out["status"] == "error" and why in out["error"]


@pytest.mark.parametrize("row,field", [
    ({"variance_pct": "lots"}, "variance_pct"), ({"variance_pct": True}, "variance_pct"), ({"variance_pct": float("nan")}, "variance_pct"),
    ({"delay_days": [3]}, "delay_days"), ({"test_result": "maybe"}, "test_result"), ({"risk_level": "blue"}, "risk_level"),
    ({"carbon_kgco2e": -1}, "carbon_kgco2e"), ({"variance_pct": 12, "cost_impact": 5, "currency": 7}, "currency"),
    ({"variance_pct": 12, "cost_impact_usd": 5, "currency": "SAR"}, "cost_impact_usd"),
])
def test_a_value_its_field_cannot_hold_is_refused_and_named(row, field):
    out = _ask([{"variance_pct": 25}, row])
    assert out["status"] == "error" and out["error"].startswith("Row 2:") and field in out["error"]


@pytest.mark.parametrize("amount,currency,printed", [(42000, "SAR", "42,000 SAR"), (1250.5, "EUR", "1,250.5 EUR"), ("99999.99", "AED", "99,999.99 AED")])
def test_an_amount_is_exact_and_in_the_callers_currency(amount, currency, printed):
    in_row = _ask([{"item": "tiles", "variance_pct": 18.5, "cost_impact": amount, "currency": currency}])
    in_call = _ask([{"item": "tiles", "variance_pct": 18.5, "cost_impact": amount}], currency=currency)
    for out in (in_row, in_call):
        assert out["recommendation_text"] == f"💰 HIGH: tiles is 18.5% over benchmark. Estimated impact: {printed}."
        assert out["all_recommendations"][0]["currency"] == currency and "cost_impact_usd" not in out["all_recommendations"][0]
        assert "USD" not in json.dumps(out)


def test_no_currency_is_assumed_and_no_amount_is_made_up():
    assert "7,000 (currency not stated)" in _ask([{"item": "a", "variance_pct": 11, "cost_impact": 7000}])["recommendation_text"]
    assert "impact" not in _ask([{"item": "a", "variance_pct": 11}])["recommendation_text"]
    named = _ask([{"item": "a", "variance_pct": 11, "cost_impact_usd": 7000}], currency="SAR")
    assert "7,000 USD" in named["recommendation_text"] and named["all_recommendations"][0]["cost_impact_usd"] == 7000


@pytest.mark.parametrize("row,severity", [
    ({"variance_pct": 20.1}, "critical"), ({"variance_pct": 20}, "high"), ({"variance_pct": -10.5}, "high"), ({"variance_pct": 5.5}, "medium"),
    ({"delay_days": 31}, "critical"), ({"delay_days": 30}, "high"), ({"delay_days": 1}, "medium"), ({"test_result": "Failed"}, "critical"),
    ({"risk_level": "HIGH"}, "high"), ({"carbon_kgco2e": 10001}, "medium"),
])
def test_each_measure_gets_the_severity_of_its_threshold(row, severity):
    out = _ask([{"item": "x", **row}])
    assert (out["severity"], out["recommendation_count"], out["rows_judged"]) == (severity, 1, 1)


@pytest.mark.parametrize("row", [{"variance_pct": 5}, {"delay_days": 0}, {"delay_days": -4}, {"test_result": "pass"}, {"risk_level": "low"}, {"carbon": 9000}])
def test_a_judged_row_below_every_threshold_says_so(row):
    out = _ask([{"item": "x", **row}])
    assert out["status"] == "success" and out["recommendation_text"] == "No critical issues found." and out["rows_judged"] == 1


def test_a_row_late_and_over_cost_gets_both():
    out = _ask([{"item": "lift", "variance_pct": 25, "delay_days": 3}])
    assert [(r["category"], r["severity"]) for r in out["all_recommendations"]] == [("cost", "critical"), ("schedule", "medium")]


def test_the_rows_that_were_not_judged_are_named_beside_the_ones_that_were():
    out = _ask([{"item": "steel", "variance_pct": 12}, {"item": "paint"}, {"item": "glass", "cost_impact": 5}])
    assert out["rows_judged"] == 1 and [(n["row"], n["item"]) for n in out["not_judged"]] == [(2, "paint"), (3, "glass")]


def test_the_order_is_severity_then_amount_and_the_cut_is_told():
    rows = [{"item": "a", "variance_pct": 11, "cost_impact": 10}, {"item": "b", "variance_pct": 12, "cost_impact": 900},
            {"item": "c", "variance_pct": 30, "cost_impact": 1}]
    out = _ask(rows, {"max_recommendations": 2, "include_action_items": False}, currency="SAR")
    assert [r["item"] for r in out["all_recommendations"]] == ["c", "b"] and out["recommendations_left_out"] == 1
    assert out["action_items"] == [] and all(r["action_items"] == [] for r in out["all_recommendations"])


@pytest.mark.parametrize("params", [{"max_recommendations": 0}, {"max_recommendations": "all"}, {"operation": "guess"}])
def test_a_wrong_setting_is_refused(params):
    assert _ask([{"variance_pct": 30}], params)["status"] == "error"


def test_the_operators_own_rules_are_applied_and_a_broken_file_is_told(tmp_path, monkeypatch):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps({"wet": {"condition": {"field": "slump_mm", "op": "gt", "value": 150}, "severity": "high",
                                        "category": "quality", "template": "{item} slump {slump_mm} mm"}}), encoding="utf-8")
    monkeypatch.setenv("RECOMMENDATION_RULES_PATH", str(path))
    assert [_ask([{"item": "mix 1", "slump_mm": s}])["recommendation_text"] for s in (180, 120)] == ["✅ mix 1 slump 180 mm", "No critical issues found."]
    path.write_text("{not json", encoding="utf-8")
    assert "could not be read" in _ask([{"item": "a", "variance_pct": 30}])["rules_problem"]


def test_the_rules_it_judges_by_can_be_read():
    rules = _ask(None, operation="list_rules")
    assert rules["status"] == "success" and rules["built_in_rules"]["cost"]["above"][0] == [20, "critical"]


def test_the_construction_kit_carries_the_same_code():
    name = "app/blocks/recommendation_template.py"
    assert (ROOT / "block_store/kits/construction/bundle" / name).read_bytes() == (ROOT / name).read_bytes()
