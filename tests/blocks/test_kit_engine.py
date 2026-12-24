"""What the old rule engine promised, asked of the harness that now loads the teachings.

It failed closed: a declaration that did not parse was refused and never passed for "no
rules". Its sums were checked, and bad input was refused. The engine itself is gone.
"""
from __future__ import annotations

import ast
import json

import pytest

from tests.blocks.teachings import FIELDS, ROOT, assistant, evaluate, loaded, raw, taught


def _names(made) -> set[str]:
    return {k["name"] for k in made.harness.kernels.index("anyone")}


def test_the_rule_engine_is_gone_and_nothing_imports_it():
    assert not (ROOT / "app/blocks/kit_engine").exists() and not (ROOT / "app/blocks/kit_block.py").exists()
    for folder in ("app", "scripts", "block_registry", "block_store"):
        for path in (ROOT / folder).rglob("*.py"):
            source = path.read_text(encoding="utf-8", errors="replace")
            if "kit_engine" not in source and "kit_block" not in source:
                continue
            for node in ast.walk(ast.parse(source)):
                named = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""] if isinstance(node, ast.ImportFrom) else []
                assert not [n for n in named if n.startswith(("app.blocks.kit_engine", "app.blocks.kit_block"))], path


def _cut(teaching):
    return b'{"formulas": ['


def _wrong_example(teaching):
    teaching["kernels"][0]["examples"][0]["expected"] += 1
    return json.dumps(teaching).encode()


def _wrong_test(teaching):
    teaching["formulas"][0]["tests"][0]["expected"] += 1
    return json.dumps(teaching).encode()


def _no_such_formula(teaching):
    teaching["kernels"][0]["examples"][0]["formula"] = "enterprise.no_such_formula"
    return json.dumps(teaching).encode()


@pytest.mark.parametrize("break_it", [_cut, _wrong_example, _wrong_test, _no_such_formula])
@pytest.mark.parametrize("field", ["dental", "aesthetic"])
def test_a_teaching_that_is_wrong_in_one_place_is_refused_whole(tmp_path, field, break_it):
    made = assistant(tmp_path)
    before = _names(made)
    out = made.load_knowledge([("teaching.json", break_it(taught(field)))], publish=True)
    assert out["status"] == "refused" and out["errors"]
    assert _names(made) == before


@pytest.fixture(scope="module")
def clinics(tmp_path_factory):
    return loaded(tmp_path_factory.mktemp("clinics"), "dental", "aesthetic")


@pytest.mark.parametrize("formula, inputs, expected", [
    ("dental_mg_per_cartridge", {"concentration_pct": 3, "cartridge_volume_ml": 1.5}, 45),
    ("dental_weight_based_maximum", {"weight_kg": 32, "maximum_per_kg": 2.5}, 80),
    ("dental_cartridges_within", {"maximum_mg": 80, "mg_in_one_cartridge": 45}, 80 / 45),
    ("dental_weight_in_kg", {"weight_in_lb": 70}, 31.7514659),
    ("dental_torque_in_ncm", {"torque_in_nm": 0.15}, 15),
    ("aesthetic_units_per_ml", {"units_in_vial": 60, "diluent_ml": 2.4}, 25),
    ("aesthetic_volume_for_units", {"units_decided": 10, "units_per_ml": 25}, 0.4),
    ("aesthetic_drug_in_mg", {"strength_pct": 2.5, "amount": 4}, 100),
    ("aesthetic_days_past_minimum", {"days_since_last": 28, "minimum_interval_days": 42}, -14),
])
def test_the_clinics_sums_are_right_on_numbers_the_teaching_does_not_show(clinics, formula, inputs, expected):
    assert evaluate(clinics, formula, inputs) == pytest.approx(expected)


@pytest.mark.parametrize("formula, inputs", [
    ("dental_mg_per_cartridge", {"concentration_pct": 0, "cartridge_volume_ml": 2}),
    ("dental_mg_per_cartridge", {"concentration_pct": 101, "cartridge_volume_ml": 2}),
    ("dental_mg_per_cartridge", {"concentration_pct": 2}),
    ("dental_weight_based_maximum", {"weight_kg": -20, "maximum_per_kg": 3}),
    ("dental_weight_based_maximum", {"weight_kg": "about twenty", "maximum_per_kg": 3}),
    ("dental_open_items", {"items_required": 4, "items_closed": 5}),
    ("aesthetic_units_per_ml", {"units_in_vial": 90, "diluent_ml": 0}),
    ("aesthetic_open_items", {"items_required": 1, "items_closed": 2}),
])
def test_the_clinics_sums_refuse_what_cannot_be(clinics, formula, inputs):
    with pytest.raises(Exception):
        evaluate(clinics, formula, inputs)


def test_all_the_fields_live_in_one_company_without_one_taking_anothers_name(tmp_path):
    names = [item["name"] for field in FIELDS for part in ("formulas", "kernels") for item in taught(field)[part]]
    assert len(names) == len(set(names))
    assert all(json.loads(raw(field)) for field in FIELDS)
