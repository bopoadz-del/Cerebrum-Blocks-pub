"""historical_benchmark: a rate says what it covers, a place without a sourced factor gets no figure, no item is refused.

Before: an empty item was priced as concrete ("" is inside every name), "fabricated structural steel" as rebar, and no
answer said whether labour was in the rate.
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

from app.blocks.historical_benchmark import HistoricalBenchmarkBlock
from block_registry.historical_benchmark.kunitrates import BASIS_NOTE, RATES

ROOT = Path(__file__).resolve().parents[2]


def _ask(given, params=None, table=None):
    config = {"location_factors_path": str(table)} if table else {}
    return asyncio.run(HistoricalBenchmarkBlock(config=config).process(given, params or {}))


@pytest.fixture
def table(tmp_path):
    path = tmp_path / "factors.json"
    path.write_text(json.dumps({"source": {"origin": "test index"}, "factors": {
        "Northtown": {"factor": 1.1, "source": {"publication": "Test Index 2026, table 3"}},
        "Southport": {"factor": 0.85, "source": {"publication": "Test Index 2026, table 4"}}}}), encoding="utf-8")
    return path


@pytest.mark.parametrize("given", [None, {}, "", "   ", {"item": ""}, {"item": "  "}, {"item": None}, 12345, [], ["concrete"],
                                   {"item": 5}, {"item": ["concrete"]}, {"text": "   "}])
def test_an_empty_item_is_refused_and_never_priced_as_concrete(given):
    out = _ask(given)
    assert out["status"] == "error" and out["error"].strip() and "matched_key" not in out


@pytest.mark.parametrize("item,basis,words", [
    ("concrete", "material", "labour NOT included"), ("ceramic tiles", "all_in", "material + labour"),
    ("bulk excavation", "plant_labour", "no material"), ("structural steel", "material", "labour NOT included"),
])
def test_each_rate_says_what_it_covers_priced_or_not(item, basis, words, table):
    for out in (_ask({"item": item, "location": "Northtown"}, table=table), _ask({"item": item, "location": "Northtown"})):
        assert out["basis"] == basis and words in out["basis_note"] and out["note"]


def test_every_rate_has_a_basis_that_is_explained():
    assert {rate.basis for rate in RATES} == set(BASIS_NOTE)


@pytest.mark.parametrize("place", ["Northtown", "Southport", ""])
def test_a_place_without_a_known_factor_gets_the_plain_words_and_no_figure(place):
    out = _ask({"item": "concrete", "location": place})
    assert out["status"] == "no_location_factor" and out["location_matched"] is False
    assert "no location factor is known" in out["location_note"].lower() and place in out["location_note"]
    assert "rates" not in out and "150" not in json.dumps(out)


@pytest.mark.parametrize("given,adjusted", [
    ({"item": "concrete", "location": "Northtown"}, 165.0),                                       # 150 * 1.1
    ({"item": "ceramic floor tiles", "location": "Southport"}, 51.0),                             # 60 * 0.85
    ({"item": "structural steel", "location": "Southport", "project_type": "data_center"}, 2.13),  # 2.5 * 0.85 = 2.125, whatever is built
])
def test_a_sourced_factor_prices_the_item(given, adjusted, table):
    out = _ask(given, table=table)
    assert out["status"] == "success" and out["rates"]["adjusted_usd"] == adjusted and out["rates"]["currency"] == "USD"
    assert out["factors"]["location_factor_source"]["publication"].startswith("Test Index 2026")
    assert "from no publication" in out["source_note"] and out["confidence"] == "low"


@pytest.mark.parametrize("item,key", [("fabricated structural steel", "structural steel"), ("concrete_m3", "concrete"), ("Ready-mix concrete", "concrete"),
                                      ("steel rebar", "reinforcing steel"), ("Painting works", "paint"), ("floor tile", "tiles")])
def test_a_rate_goes_by_its_names(item, key):
    assert _ask({"item": item})["matched_key"] == key


@pytest.mark.parametrize("item,both", [("concrete formwork", ("concrete", "formwork")), ("paint on plaster", ("plaster", "paint"))])
def test_an_item_that_names_two_things_is_left_to_the_caller(item, both):
    out = _ask({"item": item})
    assert out["status"] == "choose" and set(both) <= {c["item"] for c in out["candidates"]}


@pytest.mark.parametrize("item,may_mean", [
    ("stainless steel handrail", "structural steel"), ("steel door", "reinforcing steel"), ("steel", "structural steel"), ("concrete demolition", "concrete"),
    ("concrete pump hire", "concrete"), ("excavation in rock", "excavation"), ("marble tiles", "tiles"), ("fabricated structural steel frame", "structural steel"),
])
def test_an_item_that_only_shares_a_word_gets_the_candidates_and_no_figure(item, may_mean, table):
    """A steel door was priced as rebar per kg, and the demolition of concrete as ready-mix."""
    out = _ask({"item": item, "location": "Northtown"}, table=table)
    assert out["status"] == "choose" and "rates" not in out and "usd" not in json.dumps(out).lower()
    (named,) = [c for c in out["candidates"] if c["item"] == may_mean]
    assert named["unit"] and named["basis_note"] and named["note"]
    chosen = _ask({"item": named["item"], "unit": named["unit"], "location": "Northtown"}, table=table)
    assert chosen["status"] == "success" and chosen["matched_key"] == may_mean  # the caller's choice is then priced


@pytest.mark.parametrize("kind", ["healthcare", "data_center", "solar_plant"])
def test_a_kind_of_project_changes_no_price_and_the_answer_says_so(kind, table):
    """A hospital cost 1.20 times as much, by a factor from nowhere."""
    plain, asked = (_ask({"item": "concrete", "location": "Northtown", **more}, table=table) for more in ({}, {"project_type": kind}))
    assert asked["rates"] == plain["rates"] and asked["not_applied"]["project_type"] == kind and "not_applied" not in plain
    assert "project_type_factor" not in asked["factors"]


@pytest.mark.parametrize("item", ["crane hire", "s", "ready", "steeplechase"])
def test_an_item_without_a_rate_is_told_so(item):
    out = _ask({"item": item})
    assert out["status"] == "error" and "No benchmark rate" in out["error"]


@pytest.mark.parametrize("given", [
    {"action": "delete"}, {"action": "record", "formula_id": "f", "predicted": "many", "actual": 2},
    {"action": "record", "formula_id": "f", "predicted": 1, "actual": float("nan")}, {"action": "record", "correction_data": [1]},
])
def test_a_wrong_action_or_sample_is_refused(given):
    assert _ask(given)["status"] == "error"


def test_each_recorded_sample_is_kept_beside_the_ones_before_it(tmp_path):
    """Every call made a new engine, so each sample was called recorded and was gone with the call."""
    from app.core.learning_store import FileLearningStore

    def record(block, actual):
        return asyncio.run(block.process({"action": "record", "formula_id": "slab", "predicted": 100, "actual": actual}))

    in_memory = HistoricalBenchmarkBlock()
    assert [record(in_memory, a)["sample_count"] for a in (110, 90, 105)] == [1, 2, 3]
    assert "Kept in memory" in record(in_memory, 95)["note"]

    config = {"storage_backend": FileLearningStore(str(tmp_path / "samples.json"))}
    first = HistoricalBenchmarkBlock(config=config)
    assert [record(first, a)["sample_count"] for a in (110, 90)] == [1, 2] and "note" not in record(first, 100)
    assert record(HistoricalBenchmarkBlock(config=config), 105)["sample_count"] == 4  # after a restart


@pytest.mark.parametrize("item,asked,unit", [("concrete", "ft2", "m3"), ("concrete", "kg", "m3"), ("rebar", "t", "kg"), ("concrete", "ea", "m3"), ("concrete_kg", "", "m3")])
def test_a_unit_the_rate_is_not_for_is_refused(table, item, asked, unit):
    """165 USD per m3 of concrete was the answer to a question per kg."""
    out = _ask({"item": item, "unit": asked, "location": "Northtown"}, table=table)
    assert out["status"] == "error" and out["rate_is_per"] == unit and "rates" not in out and f"per {unit}" in out["error"]


@pytest.mark.parametrize("item,asked,unit", [("concrete", "m³", "m3"), ("concrete", "cu.m", "m3"), ("paint", "per sqm", "m2"), ("rebar", "KGS", "kg"), ("tiles", "", "m2")])
def test_the_ways_of_writing_the_rates_own_unit_are_known(table, item, asked, unit):
    out = _ask({"item": item, "unit": asked, "location": "Northtown"}, table=table)
    assert out["status"] == "success" and (out["unit"], out["rate_is_per"]) == (unit, unit)


def test_a_sample_held_in_memory_only_is_not_called_saved():
    out = _ask({"action": "record", "formula_id": "wall", "predicted": 100, "actual": 90})
    assert out["status"] == "success" and out["saved"] is False and "Kept in memory" in out["note"]


def test_the_block_runs_from_its_own_folder_alone(tmp_path, table):
    """The adapter once called a sample recorded that was gone with the call; it now says whose work that is."""
    shutil.copytree(ROOT / "block_registry/historical_benchmark", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    code = ("import sys; sys.path.insert(0, 'part'); from block import run\n"
            "for given in ({'item': 'concrete', 'unit': 'm3'}, {'input': {'item': 'tiles'}}):\n"
            "    print(run(location='Northtown', **given)['rates']['adjusted_usd'])\n"
            "print(run(item='steel door')['status'], run(input=' ')['status'], 'learning_engine' in run(action='record')['error'])")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True,
                          env={**os.environ, "LOCATION_FACTORS_PATH": str(table)})
    assert done.stdout.split() == ["165.0", "66.0", "choose", "error", "True"]
