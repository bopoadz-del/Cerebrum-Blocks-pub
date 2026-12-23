"""historical_benchmark: a rate says what it covers, a place without a sourced factor gets no figure, no item is refused.

Before: an empty item was priced as concrete ("" is inside every name), "fabricated structural steel" as rebar, and no
answer said whether labour was in the rate.
"""

from __future__ import annotations

import asyncio
import json

import pytest

from app.blocks import historical_benchmark as hb
from app.blocks.historical_benchmark import HistoricalBenchmarkBlock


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
    assert {spec["basis"] for spec in hb._BASE_RATES.values()} == set(hb._BASIS_NOTE)


@pytest.mark.parametrize("place", ["Northtown", "Southport", ""])
def test_a_place_without_a_known_factor_gets_the_plain_words_and_no_figure(place):
    out = _ask({"item": "concrete", "location": place})
    assert out["status"] == "no_location_factor" and out["location_matched"] is False
    assert "no location factor is known" in out["location_note"].lower() and place in out["location_note"]
    assert "rates" not in out and "150" not in json.dumps(out)


@pytest.mark.parametrize("given,adjusted", [
    ({"item": "concrete", "location": "Northtown"}, 165.0),                                       # 150 * 1.1
    ({"item": "ceramic floor tiles", "location": "Southport"}, 51.0),                             # 60 * 0.85
    ({"item": "structural steel", "location": "Southport", "project_type": "data_center"}, 2.44),  # 2.5 * 0.85 * 1.15 = 2.44375
])
def test_a_sourced_factor_prices_the_item(given, adjusted, table):
    out = _ask(given, table=table)
    assert out["status"] == "success" and out["rates"]["adjusted_usd"] == adjusted and out["rates"]["currency"] == "USD"
    assert out["factors"]["location_factor_source"]["publication"].startswith("Test Index 2026")
    assert "from no publication" in out["source_note"] and out["confidence"] == "low"


@pytest.mark.parametrize("item,key", [("fabricated structural steel frame", "structural steel"), ("concrete_m3", "concrete"),
                                      ("steel rebar", "steel"), ("Painting works", "paint"), ("floor tile", "tiles")])
def test_the_most_particular_rate_is_taken(item, key):
    assert _ask({"item": item})["matched_key"] == key


@pytest.mark.parametrize("item,both", [("concrete formwork", ("concrete", "formwork")), ("paint on plaster", ("plaster", "paint"))])
def test_an_item_that_names_two_things_is_left_to_the_caller(item, both):
    out = _ask({"item": item})
    assert out["status"] == "error" and all(name in out["error"] for name in both)


@pytest.mark.parametrize("item", ["crane hire", "s", "ready", "steeplechase"])
def test_an_item_without_a_rate_is_told_so(item):
    out = _ask({"item": item})
    assert out["status"] == "error" and "No benchmark rate" in out["error"]


def test_the_rate_says_its_own_unit_when_the_caller_asks_in_another(table):
    out = _ask({"item": "concrete", "unit": "ea", "location": "Northtown"}, table=table)
    assert (out["unit"], out["rate_is_per"]) == ("ea", "m3")


@pytest.mark.parametrize("given", [
    {"action": "delete"}, {"action": "record", "formula_id": "f", "predicted": "many", "actual": 2},
    {"action": "record", "formula_id": "f", "predicted": 1, "actual": float("nan")}, {"action": "record", "correction_data": [1]},
])
def test_a_wrong_action_or_sample_is_refused(given):
    assert _ask(given)["status"] == "error"
