"""construction_v2 reads the quantities a text states, each with its unit and the words it belongs to.

Before: only "5m x 3m" and "5 no. Column" were read, so "Excavate 120 m3 of soil" gave no quantity; and every area
was turned into 150 mm of concrete with 120 kg of steel for each m3. The expected figures below are worked out by hand.
"""

from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from app.blocks.construction_v2 import ConstructionBlockV2
from app.core.quantity_reader import read_quantities, unit_of

ROOT = Path(__file__).resolve().parents[2]


def _run(given, **params):
    return asyncio.run(ConstructionBlockV2().execute(given, params))


def _rows(text):
    return [
        (q["item"], q["value"] if q["value"] is not None else (q.get("low"), q.get("high")), q["unit"], q["kind"])
        for q in read_quantities(text)["quantities"]
    ]


# Ten sentences of different trades and ways of writing.
SENTENCES = [
    ("Excavate 1,250.5 m³ of soil and pour 120 m3 of C30 concrete.",
     [("soil", 1250.5, "m3", "volume"), ("C30 concrete", 120, "m3", "volume")]),
    ("The contractor shall fix 45 tonnes of high-yield bars in the raft; ties weigh 300 kg.",
     [("high-yield bars", 45, "t", "mass"), ("ties weigh", 300, "kg", "mass")]),
    ("Net plastering area: 850 sqm, excluding 62.75 square metres of openings.",
     [("Net plastering area", 850, "m2", "area"), ("openings", 62.75, "m2", "area")]),
    ("The screed shall be between 150 and 200 mm thick.", [("screed", (150, 200), "mm", "length")]),
    ("Hang 12 no. doors and glaze 30 nos. windows, then set 4 pcs manhole covers.",
     [("doors", 12, "no.", "count"), ("windows", 30, "no.", "count"), ("manhole covers", 4, "no.", "count")]),
    ("A trench is 40 m long, 1.2 m wide and 2 m deep.",
     [("trench", 40, "m", "length"), ("trench", 1.2, "m", "length"), ("trench", 2, "m", "length")]),
    ("Backfill 85 cum of sand, 12 m^3 of gravel and 60 cubic metres of rubble.",
     [("sand", 85, "m3", "volume"), ("gravel", 12, "m3", "volume"), ("rubble", 60, "m3", "volume")]),
    ("Chillers rated 250 kW at 20 l/s; feeder of 11 kV.",
     [("Chillers rated", 250, "kW", "power"), ("Chillers rated", 20, "l/s", "volume/time"), ("feeder", 11, "kV", "voltage")]),
    ("Safe bearing pressure is 150 kN/m2 and the blocks reach 7 N/mm2 after 28 days.",
     [("Safe bearing pressure", 150, "kPa", "pressure"), ("blocks reach", 7, "MPa", "pressure"), ("blocks reach", 28, "day", "time")]),
    ("Lay 320 SQM of 20 MM thick granite, allowing 5% waste.",
     [("granite", 320, "m2", "area"), ("granite", 20, "mm", "length"), ("waste", 5, "%", "percent")]),
]


@pytest.mark.parametrize("text,expected", SENTENCES)
def test_each_sentence_gives_its_figures_units_and_what_they_are_of(text, expected):
    assert _rows(text) == expected
    out = _run({"text": text})
    assert out["status"] == "success"
    assert [(m["item"], m["unit"], m["type"]) for m in out["result"]["measurements"]] == [(i, u, k) for i, _v, u, k in expected]


@pytest.mark.parametrize("text,volume", [("Excavate 120 m3 of soil.", 120), ("Remove 75 m3 of rock from the basement.", 75)])
def test_soil_is_never_concrete_and_no_steel_is_added(text, volume):
    result = _run({"text": text})["result"]
    assert [q["value"] for q in result["quantities"]["volume"]] == [volume]
    assert set(result["quantities"]) == {"volume"}
    said = json.dumps(result).lower()
    assert "steel" not in said and "concrete" not in said and "rebar" not in said


@pytest.mark.parametrize("text,value,unit", [
    ("Room 5 m x 3 m.", 15, "m2"),
    ("Slab: 15.5m x 12.3m x 0.3m", 57.195, "m3"),        # 15.5 * 12.3 = 190.65; * 0.3 = 57.195
    ("Pad 2 m x 1500 mm.", 3, "m2"),                       # 2 * 1.5
])
def test_sides_that_each_carry_a_unit_are_multiplied_exactly_and_nothing_else_is_made_of_them(text, value, unit):
    result = _run({"text": text})["result"]
    (row,) = result["measurements"]
    assert (row["type"], row["value"], row["unit"]) == ("dimension", value, unit)
    assert set(result["quantities"]) == {"dimension"}


def test_sides_with_the_unit_written_once_are_given_and_not_multiplied():
    (row,) = read_quantities("Column 600 x 400 mm.")["quantities"]
    assert [s["value"] for s in row["sides"]] == [600, 400] and row["value"] is None and row["unit_written_once"] is True


@pytest.mark.parametrize("text,base,unit", [
    ("45 tonnes of bars", 45000, "kg"), ("850 mm of insulation", 0.85, "m"), ("3 ha of topsoil", 30000, "m2"),
    ("7 N/mm2 blocks", 7000, "kPa"), ("2 weeks", 14, "day"),
])
def test_a_quantity_carries_its_exact_value_in_the_base_unit(text, base, unit):
    (row,) = read_quantities(text)["quantities"]
    assert (row["base_value"], row["base_unit"]) == (base, unit)


@pytest.mark.parametrize("text", ["12 tons of asphalt", "40 gallons of paint", "5 working weeks"])
def test_a_unit_without_one_fixed_size_is_read_and_not_converted(text):
    (row,) = read_quantities(text)["quantities"]
    assert row["value"] and "base_value" not in row


@pytest.mark.parametrize("text,low,high,unit", [
    ("from 28 to 35 days", 28, 35, "day"), ("10-12 no. piles", 10, 12, "no."), ("500 mm to 1 m deep", 0.5, 1, "m"),
    ("100 ± 5 mm", 95, 105, "mm"), ("-5 to 10 °C", -5, 10, "°C"),
])
def test_a_range_keeps_both_ends(text, low, high, unit):
    (row,) = read_quantities(text)["quantities"]
    assert (row["low"], row["high"], row["unit"]) == (low, high, unit)


@pytest.mark.parametrize("text,bound", [
    ("Cover not less than 40 mm", "at_least"), ("Gap of not more than 3 mm", "at_most"), ("Up to 30 m of pipe", "at_most"),
    ("approx. 45 t of steel", "about"), ("Cover 50 mm minimum", "at_least"),
])
def test_a_limit_is_not_read_as_a_plain_figure(text, bound):
    (row,) = read_quantities(text)["quantities"]
    assert row["bound"] == bound


def test_an_amount_per_unit_says_so():
    (row,) = read_quantities("350 kg of cement per cubic metre of concrete")["quantities"]
    assert (row["item"], row["value"], row["unit"], row["per"]) == ("cement", 350, "kg", "m3")


@pytest.mark.parametrize("text,raw", [
    ("Backfill 1 250 m3.", "1 250 m3"), ("Pipe of 12,5 m.", "12,5 m"), ("Bolts of 1/2 inch.", "1/2 inch"), ("Budget USD 3 M.", "3 M"),
])
def test_a_figure_with_two_readings_is_listed_and_not_guessed(text, raw):
    out = read_quantities(text)
    assert out["quantities"] == []
    assert out["not_read"][0]["raw"] == raw and out["not_read"][0]["reason"]


@pytest.mark.parametrize("text", ["Concrete 60 m3 Soil 120 m3", "Rebar 5 t Mesh 2 t"])
def test_words_that_may_belong_to_either_side_leave_the_item_open(text):
    first = read_quantities(text)["quantities"][0]
    assert first["item"] is None and first["item_unsure"] is True and first["before"] and first["after"]


def test_codes_dates_and_bare_figures_are_no_quantities():
    out = read_quantities("Supply 12 doors to drawing A-101, clause 3.2.4, SAR 5,000, on 2026-05-15.")
    assert out["quantities"] == []
    assert [(f["value"], f["before"], f["after"]) for f in out["figures_without_unit"]] == [(12, "Supply", "doors"), (5000, "SAR", "")]


@pytest.mark.parametrize("text,items", [("Provide 1 no. 25 kVA generator.", ["generator"] * 2), ("Drive 100 no. of 10 m piles.", ["piles"] * 2)])
def test_a_count_before_a_size_is_of_the_same_thing(text, items):
    assert [q["item"] for q in read_quantities(text)["quantities"]] == items


def test_a_text_that_states_a_quantity_twice_is_not_added_up():
    out = _run({"text": "Place 120 m3 of concrete. The 120 m3 of concrete is C40."})["result"]
    assert [q["value"] for q in out["quantities"]["volume"]] == [120, 120]
    assert "total" not in json.dumps(out["quantities"])


@pytest.mark.parametrize("given", [None, {}, "", "   ", {"text": "   "}, {"text": None}, {"text": 5}, 12345, [], ["12 m"],
                                   {"file_path": "a.pdf"}])
def test_nothing_or_no_text_is_refused_with_a_reason(given):
    out = _run(given)
    assert out["status"] == "error" and out["result"]["error"]
    direct = asyncio.run(ConstructionBlockV2().process(given))
    assert direct["status"] == "error" and "text" in direct["error"].lower() and direct["measurements"] == []


@pytest.mark.parametrize("params", [{"analysis_type": "poem"}, {"analysis_type": 3}, {"max_measurements": 0},
                                    {"max_measurements": "ten"}, {"extract_materials": "no"}])
def test_a_wrong_setting_is_refused(params):
    out = _run({"text": "Dig 5 m3 of clay."}, **params)
    assert out["status"] == "error" and next(iter(params)) in out["result"]["error"]


def test_the_settings_on_the_card_work():
    text = {"text": "Dig 5 m3 of clay, fix 2 t of steel."}
    assert _run(text, extract_measurements=False)["result"]["measurements"] == []
    assert _run(text, extract_quantities=False)["result"]["quantities"] == {}
    assert _run(text, extract_materials=False)["result"]["materials"] == []
    cut = _run(text, max_measurements=1)["result"]
    assert len(cut["measurements"]) == 1 and cut["metadata"]["measurements_left_out"] == 1


def test_a_contract_gives_its_terms_whole_and_names_no_currency_it_was_not_told():
    a = _run({"text": "The contract sum is SAR 1,250,000.50 with retention of 10% and 45 tonnes of bars."}, analysis_type="contract")
    q = a["result"]["quantities"]
    assert (q["contract_value"], q["contract_value_currency"], q["retention"]) == ("1,250,000.50", "SAR", "10%")
    assert q["mass"][0]["value"] == 45
    b = _run({"text": "Contract price: 90,000. Retention 2.5 %."}, analysis_type="contract")["result"]["quantities"]
    assert (b["contract_value"], b["contract_value_currency"], b["retention"]) == ("90,000", None, "2.5%")


def test_a_schedule_gives_each_activity_with_its_whole_id_and_duration():
    out = _run({"text": "Activity 10 excavation 25 days\nTask A120: raft pour 3 weeks"}, analysis_type="schedule")["result"]
    assert [(a["id"], a["name"], a["duration"], a["duration_unit"]) for a in out["activities"]] == [
        ("10", "excavation", "25", "day"), ("A120", "raft pour", "3", "week")]


@pytest.mark.parametrize("text,named", [("Five thousand textile samples of glass.", ["glass"]), ("Sand and tiles.", ["tile", "sand"])])
def test_a_material_is_a_word_of_its_own(text, named):
    assert [m["material"] for m in _run({"text": text})["result"]["materials"]] == named


@pytest.mark.parametrize("written,unit", [("Sq. M", "m2"), ("CUBIC  METRES", "m3"), ("kN/m²", "kPa"), ("m3 per day", "m3/day"), ("parsec", None)])
def test_a_unit_is_known_however_it_is_written(written, unit):
    known = unit_of(written)
    assert (known and known[1]) == unit


def test_the_reader_works_alone_in_an_empty_folder(tmp_path):
    shutil.copy(ROOT / "app/core/quantity_reader.py", tmp_path)
    code = "from quantity_reader import read_quantities as r; q = r('Dig 85 cum of clay')['quantities'][0]; print(q['value'], q['unit'], q['item'])"
    done = subprocess.run([sys.executable, "-I", "-c", "import sys; sys.path.insert(0, '.'); " + code], cwd=tmp_path,
                          capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["85", "m3", "clay"]


@pytest.mark.parametrize("module", ["app/core/quantity_reader.py", "app/blocks/construction_v2.py"])
def test_the_construction_kit_carries_the_same_code(module):
    assert (ROOT / "block_store/kits/construction/bundle" / module).read_bytes() == (ROOT / module).read_bytes()
