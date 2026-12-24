"""recommendation_template judges figures that are there, in the caller's own currency.

Before: an empty list and a row without a figure both answered "No critical issues found.", every amount was printed as
USD, "failed" was no failure, and a row both late and over its cost was only late.
"""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
import sys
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


@pytest.mark.parametrize("name", ["app/blocks/recommendation_template.py"] + ["block_registry/recommendation_template/kadvise/" + part for part in ("__init__.py", "advise.py")])
def test_the_construction_kit_carries_the_same_code(name):
    assert (ROOT / "block_store/kits/construction/bundle" / name).read_bytes() == (ROOT / name).read_bytes()


@pytest.mark.parametrize("figure", ["1e9999999", "1e400", "-1e50", "1e-400"])
def test_a_figure_without_end_is_refused_and_does_not_stop_the_block(figure):
    out = _ask([{"item": "slab", "variance_pct": figure}])
    assert out["status"] == "error" and "variance_pct" in out["error"]


# ── What to do is said by the rules file, or by a person ─────────────────────────────────────────────────────────────

EVERY_FINDING = [{"risk_level": "medium"}, {"risk_level": "high"}, {"risk_level": "critical"}, {"test_result": "marginal"}, {"test_result": "fail"},
                 {"variance_pct": 7}, {"variance_pct": -30}, {"delay_days": 40}, {"carbon_kgco2e": 20000}]


@pytest.mark.parametrize("row", EVERY_FINDING)
def test_no_step_is_made_up(row):
    """A medium risk said "Issue STOP WORK order immediately", and a marginal test stopped the work too."""
    out = _ask([{"item": "x", **row}])
    assert out["action_items"] == [] and "for a person to decide" in out["action_items_note"]
    said = json.dumps(out).lower()
    assert not any(words in said for words in ("stop work", "escalate", "re-tender", "within 24 hours", "report to be raised"))


@pytest.mark.parametrize("row,because", [({"variance_pct": 18.5}, "variance_pct 18.5 is more than 10"), ({"delay_days": 40}, "delay_days 40 is more than 30"),
                                         ({"risk_level": "medium"}, "risk_level is medium")])
def test_each_finding_names_the_limit_it_is_past(row, because):
    out = _ask([{"item": "x", **row}])
    assert out["all_recommendations"][0]["because"].startswith(because) and "from no standard" in out["limits_note"]


def _rules(monkeypatch, tmp_path, rules):
    path = tmp_path / "rules.json"
    path.write_text(json.dumps(rules), encoding="utf-8")
    monkeypatch.setenv("RECOMMENDATION_RULES_PATH", str(path))


@pytest.mark.parametrize("key,row,steps", [("auto_safety_high", {"risk_level": "high"}, ["Clear the area"]), ("auto_quality_medium", {"test_result": "marginal"}, ["Test again", "Keep the sample"])])
def test_the_steps_of_a_finding_come_from_the_operators_rules(tmp_path, monkeypatch, key, row, steps):
    _rules(monkeypatch, tmp_path, {key: {"action_items": steps}})
    out = _ask([{"item": "x", **row}])
    assert out["action_items"] == steps and "action_items_note" not in out and "rules_problem" not in out
    assert key in _ask(None, operation="list_rules")["built_in_keys"]
    assert _ask([{"item": "x", "delay_days": 3}])["action_items"] == []  # another finding gets none of them


def test_a_rules_file_that_is_set_and_not_there_is_told(tmp_path, monkeypatch):
    monkeypatch.setenv("RECOMMENDATION_RULES_PATH", str(tmp_path / "gone.json"))
    for out in (_ask([{"item": "a", "variance_pct": 30}]), _ask(None, operation="list_rules")):
        assert out["status"] == "success" and "'gone.json'" in out["rules_problem"]


@pytest.mark.parametrize("rule,why", [
    ({"template": "t", "condition": {"field": "x", "op": "above", "value": 1}}, "op 'above'"), ({"template": "t", "condition": {"field": "x", "op": "gt", "value": "many"}}, "no figure"),
    ({"template": "t"}, "no condition"), ({"condition": {"field": "x", "value": 1}}, "no template"), ({"template": "t", "condition": {"field": "x", "value": 1}, "action_items": "go"}, "action_items"),
])
def test_a_rule_that_can_never_apply_is_told_and_not_skipped(tmp_path, monkeypatch, rule, why):
    _rules(monkeypatch, tmp_path, {"mine": rule})
    assert why in _ask([{"variance_pct": 30}])["rules_problem"]


def test_a_value_that_a_rule_cannot_compare_is_refused(tmp_path, monkeypatch):
    _rules(monkeypatch, tmp_path, {"wet": {"condition": {"field": "slump_mm", "op": "gt", "value": 150}, "template": "{item} {batch}"}})
    assert "slump_mm must be a number" in _ask([{"slump_mm": "180 mm"}])["error"]
    assert _ask([{"item": "mix", "slump_mm": 180}])["recommendation_text"].endswith("mix (batch not given)")


@pytest.mark.parametrize("value,given,hit", [(90, 90.0, True), (90, "90.00", True), ("90", 90, True), (90.0, "90", True), (0.5, ".5", True), (90, 90.1, False), ("007", 7, False), (1, True, False),
                                             ("Open", "open ", True), ("open", "closed", False)])
def test_a_rule_for_a_figure_meets_it_however_it_is_written(tmp_path, monkeypatch, value, given, hit):
    _rules(monkeypatch, tmp_path, {"mine": {"condition": {"field": "score", "value": value}, "severity": "high", "template": "{item}"}})
    out = _ask([{"item": "x", "score": given}])
    assert ([r["rule_key"] for r in out["all_recommendations"]] == ["mine"]) is hit


def test_a_severity_is_read_whatever_its_capitals(tmp_path, monkeypatch):
    """"Critical" with a capital was sorted behind everything else."""
    _rules(monkeypatch, tmp_path, {"mine": {"condition": {"field": "leak", "value": "yes"}, "severity": " CRITICAL", "template": "leak"}})
    out = _ask([{"item": "a", "delay_days": 3}, {"item": "b", "leak": "yes"}, {"item": "c", "variance_pct": 12}])
    assert (out["severity"], [r["severity"] for r in out["all_recommendations"]]) == ("critical", ["critical", "high", "medium"])
    assert _ask(None, operation="list_rules")["rule_library"]["mine"]["severity"] == "critical"
    _rules(monkeypatch, tmp_path, {"mine": {"condition": {"field": "leak", "value": "yes"}, "severity": "urgent", "template": "leak"}})
    assert "severity 'urgent'" in _ask([{"delay_days": 3}])["rules_problem"]


@pytest.mark.parametrize("row", [{"cost_impact": 42000, "currency": "SAR"}, {"cost_impact_usd": 42000}])
def test_the_currency_that_the_product_says_stands(row):
    """The product said EUR, a row of the request SAR, and "42,000 SAR" was printed."""
    rows = [{"item": "x", "variance_pct": 12, **row}]
    out = _ask(rows, {"currency": "EUR"})
    assert out["status"] == "error" and "the product says currency EUR" in out["error"] and "not the request's to change" in out["error"]
    assert _ask(rows)["status"] == _ask(None, {"currency": "EUR", "variance_data": rows})["status"] == "success"  # each row's own, where one voice says both
    assert "42,000 EUR" in _ask([{"variance_pct": 12, "cost_impact": 42000}], {"currency": "EUR"})["recommendation_text"]
    assert "42,000 EUR" in _ask([{"variance_pct": 12, "cost_impact": 42000, "currency": "eur"}], {"currency": "EUR"})["recommendation_text"].replace("eur", "EUR")


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    shutil.copytree(ROOT / "block_registry/recommendation_template", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    (tmp_path / "rules.json").write_text('{"auto_schedule_high": {"action_items": ["Call the planner"]}}', encoding="utf-8")
    code = ("import sys; sys.path.insert(0, 'part'); from block import run\n"
            "for days in (20, 40):\n    out = run(variance_data=[{'delay_days': days}]); print(out['severity'], len(out['action_items']))\n"
            "print(run(input='x')['status'], run()['status'])")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True,
                          env={**os.environ, "RECOMMENDATION_RULES_PATH": "rules.json"})
    assert done.stdout.split() == ["high", "1", "critical", "0", "error", "error"]


@pytest.mark.parametrize("name,value,category,severity", [
    ("Risk_Level", "critical", "safety", "critical"), ("RISK LEVEL", "High", "safety", "high"), ("Delay_Days", 45, "schedule", "critical"),
    ("Test-Result", "fail", "quality", "critical"), ("Variance_Pct", 40, "cost", "critical"), (" carbon_kgCO2e", 20000, "sustainability", "medium"),
])
@pytest.mark.parametrize("in_the_sheet", ["as the rule", "as the block"])
def test_a_rule_that_names_a_field_its_own_way_hides_no_row(tmp_path, monkeypatch, name, value, category, severity, in_the_sheet):
    """A rule on "Risk_Level" took the row's value away from the block, and a critical risk came back as nothing to report."""
    field = name if in_the_sheet == "as the rule" else name.strip().lower().replace(" ", "_").replace("-", "_")
    row = {"item": "Crane", field: value}
    for rule in ({"template": "mine {%s}" % name, "severity": "info", "condition": {"field": name, "op": "eq", "value": "other"}},
                 {"template": "mine {%s}" % name, "severity": "info", "condition": {"field": "hours", "op": "gt", "value": 4}}):
        _rules(monkeypatch, tmp_path, {"mine": rule})
        out = _ask([row])
        assert (out["status"], out["severity"], out["rows_judged"], out["rules_applied"]) == ("success", severity, 1, [f"auto_{category}_{severity}"]), out
        assert "not_used" not in out and out["all_recommendations"][0]["category"] == category
    # and the operator's rule meets the row beside the block's own finding, and prints it
    _rules(monkeypatch, tmp_path, {"mine": {"template": "mine {%s}" % name, "severity": "info", "condition": {"field": name, "value": value}}})
    out = _ask([row])
    assert out["rules_applied"] == [f"auto_{category}_{severity}", "mine"] and out["all_recommendations"][-1]["recommendation_text"].endswith(f"mine {value}")


def test_two_rules_that_write_one_field_two_ways_both_meet_it(tmp_path, monkeypatch):
    _rules(monkeypatch, tmp_path, {"a": {"template": "a {Crew Size}", "condition": {"field": "Crew Size", "op": "gt", "value": 4}},
                                   "b": {"template": "b {crew_size}", "condition": {"field": "crew_size", "op": "lt", "value": 9}}})
    out = _ask([{"item": "x", "CREW_SIZE": 6}])
    assert out["rules_applied"] == ["a", "b"] and sorted(r["recommendation_text"][-3:] for r in out["all_recommendations"]) == ["a 6", "b 6"]
    assert "give one" in _ask([{"item": "x", "CREW_SIZE": 6, "Crew Size": 7}])["error"]
