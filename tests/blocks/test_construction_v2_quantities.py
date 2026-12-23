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
import time
from pathlib import Path

import pytest

from app.blocks.construction_v2 import ConstructionBlockV2
from block_registry.construction_v2.ksitetext import read_quantities, unit_of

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


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    """Only the block's folder is copied out of the Store; its adapter answers twice in a row."""
    shutil.copytree(ROOT / "block_registry/construction_v2", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    code = ("import sys; sys.path.insert(0, 'part'); from block import run\n"
            "for text in ('Dig 85 cum of clay', 'Do not fix more than 3 t of bars'):\n"
            "    m = run(input=text)['measurements'][0]; print(m['value'], m['unit'], m['item'], m.get('bound'))\n"
            "print(run(input='  ')['status'])")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert done.stdout.splitlines() == ["85 m3 clay None", "3 t bars at_most", "error"]


@pytest.mark.parametrize("module", ["block_registry/construction_v2/ksitetext/" + name for name in
                                    ("__init__.py", "document.py", "money.py", "quantities.py", "wording.py")] + ["app/blocks/construction_v2.py"])
def test_the_construction_kit_carries_the_same_code(module):
    assert (ROOT / "block_store/kits/construction/bundle" / module).read_bytes() == (ROOT / module).read_bytes()


# ── Found by a second pair of eyes ───────────────────────────────────────────


@pytest.mark.parametrize("text,value,unit", [
    ("توريد ١٢٫٥ m3 من الخرسانة", 12.5, "m3"),  # was read as 5 m3
    ("1٬250 m3 of soil", 1250, "m3"), ("1'250 m3 Aushub", 1250, "m3"), ("12\u2019500 m2 of tiles", 12500, "m2"),  # were 250, 250, 500
    ("توريد ١٢ m3", 12, "m3"),
])
def test_the_figures_of_other_hands_are_read_whole(text, value, unit):
    rows = read_quantities(text)["quantities"]
    assert [(r["value"], r["unit"]) for r in rows] == [(value, unit)]
    assert rows[0]["raw"] in text  # as it is written


@pytest.mark.parametrize("text,reason", [
    ("0,250 m3 of grout", "decimal comma"),  # was read as 250 m3
    ("a 5 mW pump", "thousandth"),  # was read as 5 MW
    ("99999999999999999999999 m3", "larger than any quantity"),
])
def test_a_figure_a_thousand_times_out_is_listed_and_not_guessed(text, reason):
    out = read_quantities(text)
    assert out["quantities"] == [] and reason in out["not_read"][0]["reason"]


def test_a_power_of_ten_is_not_read_as_its_exponent():
    assert read_quantities("10^3 m3 of water")["quantities"] == []


def test_a_long_text_without_a_full_stop_is_read_whole_and_in_time():
    """The time grew with the square of the length: 300,000 letters without a full stop were never read to the end."""
    began = time.monotonic()
    rows = read_quantities("12 m3 of soil and " * 15000)["quantities"]
    assert len(rows) == 15000 and {(r["value"], r["unit"], r["item"]) for r in rows} == {(12, "m3", "soil")}
    assert time.monotonic() - began < 60


@pytest.mark.parametrize("text,value,currency", [
    ("The Contract Price is 1.250.000,00 EUR.", "1.250.000,00", "EUR"),  # was "1.250", without a currency
    ("Contract Sum: SAR 12,500,000. Retention is 10%.", "12,500,000", "SAR"),
])
def test_a_contract_value_is_kept_whole_as_written(text, value, currency):
    out = _run(text, analysis_type="contract")["result"]
    assert (out["quantities"]["contract_value"], out["quantities"]["contract_value_currency"]) == (value, currency)


# ── A figure keeps its multiplier, its unit and its direction, or it is listed as not read ───────────────────────────


def _contract(text):
    return _run(text, analysis_type="contract")["result"]


@pytest.mark.parametrize("text,written,amount,currency", [
    ("The contract sum is USD 2.5 million.", "2.5 million", 2500000, "USD"),
    ("Contract sum: SAR 45M", "45M", 45000000, "SAR"),
    ("Contract value AED 1.5bn, fixed.", "1.5bn", 1500000000, "AED"),
    ("The Contract Price is EUR 1.250.000,00", "1.250.000,00", 1250000, "EUR"),
    ("Contract amount: INR 12,50,000", "12,50,000", 1250000, "INR"),
    ("Contract sum SAR 1 250 000", "1 250 000", 1250000, "SAR"),
    ("The contract sum is 750 thousand GBP", "750 thousand", 750000, "GBP"),
])
def test_a_contract_sum_keeps_its_multiplier(text, written, amount, currency):
    """"USD 2.5 million" was a contract value of 2.5."""
    q = _contract(text)["quantities"]
    assert (q["contract_value"], q["contract_value_amount"], q["contract_value_currency"]) == (written, amount, currency)


@pytest.mark.parametrize("text,reason", [
    ("Contract price: EUR 1.250", "point can group thousands"), ("The contract sum has been raised by USD 1 million.", "other words stand between"),
    ("The contract sum is not USD 5,000.", 'holds a "not"'), ("The contract sum is two million dollars.", "written in words"),
])
def test_a_contract_sum_that_is_not_certain_is_listed_and_not_given(text, reason):
    out = _contract(text)
    assert "contract_value" not in out["quantities"] and any(reason in n["reason"] for n in out["not_read"])


def test_two_contract_sums_are_both_given_and_none_is_chosen():
    q = _contract("Original Contract Sum SAR 10m. The revised contract sum is SAR 12m.")["quantities"]
    assert q["contract_value"] is None and [s["amount"] for s in q["contract_values"]] == [10000000, 12000000]


@pytest.mark.parametrize("text,field,bound", [("The contract sum shall not exceed USD 3,000.", "contract_value_bound", "at_most"),
                                              ("Retention shall not exceed 10%.", "retention_bound", "at_most"),
                                              ("Retention of at least 5 % is held.", "retention_bound", "at_least")])
def test_a_term_of_a_contract_keeps_its_direction(text, field, bound):
    assert _contract(text)["quantities"][field] == bound


@pytest.mark.parametrize("text,value,unit", [("2.5 million m3 of soil", 2500000, "m3"), ("Lay 12 thousand sqm of turf", 12000, "m2"), ("3 lakh kg of steel", 300000, "kg")])
def test_a_quantity_keeps_its_multiplier(text, value, unit):
    (row,) = read_quantities(text)["quantities"]
    assert (row["value"], row["unit"]) == (value, unit)


@pytest.mark.parametrize("text,bound", [
    ("Do not place more than 50 m3 per day.", "at_most"), ("No pour shall be more than 60 m3.", "at_most"), ("In no case may the lift exceed 1.5 m.", "at_most"),
    ("Piles shall never be shorter than 12 m.", "at_least"), ("Cover shall not be\nless than\n40 mm", "at_least"), ("No slab may be less than 150 mm thick.", "at_least"),
    ("The minimum cover is 40 mm.", "at_least"), ("Maximum size of aggregate: 20 mm", "at_most"), ("Gap ≤ 3 mm", "at_most"), ("Bars of 6 m or more", "at_least"),
    ("The test shall not start later than 28 days", "at_most"), ("If the depth exceeds 1.2 m, shore it.", "more_than"),
    ("Pours of more than 50 m3 are not permitted.", "at_most"), ("Layers of less than 100 mm are prohibited.", "at_least"), ("Pipes up to (max.) 50 m", "at_most"),
    ("The wall is not loaded and shall be more than 200 mm thick.", "more_than"), ("Joints are limited to 25 m.", "at_most"),
])
def test_a_limit_is_read_the_right_way_round_wherever_the_not_stands(text, bound):
    """"Do not place more than 50 m3" was more than 50 m3."""
    (row,) = read_quantities(text)["quantities"]
    assert row.get("bound") == bound and "bound_unsure" not in row


@pytest.mark.parametrize("text,bound", [("Give notice not earlier than 14 days before the visit.", "at_most"), ("Pay not later than 7 days before the visit.", "at_least"),
                                        ("Pay not later than 7 days after the visit.", "at_most"), ("Test not earlier than 28 days after casting.", "at_least")])
def test_a_time_counted_back_from_a_day_turns_round(text, bound):
    assert read_quantities(text)["quantities"][0]["bound"] == bound


def test_each_of_two_limits_in_one_sentence_has_its_own_direction():
    for text in ("Cover shall not be less than 40 mm or more than 60 mm.", "Cover 40 mm min 60 mm max", "min 40 mm max 60 mm", "not less than 40 mm nor more than 60 mm",
                 "Layers not thinner than 40 mm and at most 60 mm"):
        assert [(q["value"], q["bound"]) for q in read_quantities(text)["quantities"]] == [(40, "at_least"), (60, "at_most")], text


@pytest.mark.parametrize("text,words", [("Walls not shown shall be more than 200 mm thick.", "more than"), ("The beam spans over 30 m.", "over"),
                                        ("Do not, without approval, place more than 50 m3.", "more than"), ("Do not drill within 300 mm of the edge.", "within"),
                                        ("Walls more than 3 m high shall not be painted.", "more than")])
def test_a_limit_that_can_be_read_both_ways_says_so(text, words):
    (row,) = read_quantities(text)["quantities"]
    assert row["bound_unsure"] is True and row["bound_words"] == words and "bound" not in row


@pytest.mark.parametrize("text,value", [("Do not use 20 mm bars.", 20), ("The slab shall not be 100 mm thick.", 100)])
def test_a_figure_that_shall_not_be_is_marked(text, value):
    (row,) = read_quantities(text)["quantities"]
    assert row["value"] == value and row["negated"] is True
    assert "negated" not in read_quantities(text.replace(" not", ""))["quantities"][0]


@pytest.mark.parametrize("text,raw", [
    ("two hundred m3 of soil", "two hundred m3"), ("120m3concrete", "120m3concrete"), ("½ m of sand", "½ m"), ("Section 12 M of the code", "12 M"),
    ("a fee of 1.5bn", "1.5bn"), ("AED 500 k", "500 k"), ("a ratio of 0,45", "0,45"), ("SAR 1 250 000", "1 250 000"), ("forty (14) days", "forty (14) days"),
    ("2 to 3 million m3", "2 to 3 million m3"), ("a turnover of USD 45–90M", "45–90M"), ("a plan above USD 1T", "1T"), ("some 1.2M visits", "1.2M"),
])
def test_a_figure_that_is_not_read_is_listed_and_never_left_out_in_silence(text, raw):
    out = read_quantities(text)
    assert out["quantities"] == [] and [n["raw"] for n in out["not_read"]] == [raw] and out["not_read"][0]["reason"]


def test_a_figure_that_repeats_its_words_is_read():
    assert [(q["value"], q["unit"]) for q in read_quantities("Pay within fourteen (14) days and fix twenty-five (25) no. lamps")["quantities"]] == [(14, "day"), (25, "no.")]


@pytest.mark.parametrize("text", ["The building is held. Old boundary walls.", "Fields and gold shields depend on welding."])
def test_ld_inside_a_word_is_no_clause(text):
    assert _contract(text)["clauses"] == []


def test_a_clause_that_is_said_not_to_apply_is_no_clause():
    (row,) = _contract("No liquidated damages shall apply.")["clauses"]
    assert row["found"] is False and row["said_not_to_apply"] == 1
    assert _contract("LDs are 0.1% per day.")["clauses"][0]["found"] is True


def test_what_a_party_shall_not_do_is_no_obligation():
    duties = _contract("The Contractor shall not close the road. The Employer shall pay SAR 1,000.50 in 28 days, in full.")["obligations"]
    assert [d["type"] for d in duties] == ["contractor_prohibition", "employer_obligation"] and duties[1]["text"].endswith("in full.")


def test_an_inspection_that_is_not_asked_for_is_told_apart():
    out = _run("No inspection is required for blinding. The engineer shall witness each test.", analysis_type="specification")["result"]
    assert [q["value"] for q in out["qa_qc"]] == ["The engineer shall witness each test."] and len(out["qa_qc_not_asked_for"]) == 1


def test_an_activity_keeps_a_digit_in_its_name_and_one_without_a_duration_is_named():
    text = "Activity A110 Blinding Zone 2 5 days\nA120 Level 3 slab 10 working days\nActivity A130 no time given\nTask CIV-1010: piling 2,5 weeks"
    out = _run(text, analysis_type="schedule")["result"]
    assert [(a["id"], a["name"], a["duration"], a["duration_unit"]) for a in out["activities"]] == [
        ("A110", "Blinding Zone 2", "5", "day"), ("A120", "Level 3 slab", "10", "working day")]
    assert [a["id"] for a in out["activities_not_read"]] == ["A130", "CIV-1010"]


def test_the_word_concrete_does_not_make_a_text_a_non_conformance_report():
    """"ncr" stands in "concrete"; a contract that names it lost its terms."""
    out = _run("The contract sum is USD 9,000 for concrete works.")["result"]
    assert out["metadata"]["analysis_type"] == "contract" and out["quantities"]["contract_value_amount"] == 9000


@pytest.mark.parametrize("row", ["1 ", "5 m ", "5 m x ", "1 111 ", "1\u00a0111\u00a0", "5 5m ", "one ", "1,111,", "\n", "not more than 5 m "])
def test_the_time_grows_in_line_with_the_text(row):
    """A row of figures without a word between them took the square of its length."""
    def seconds(letters):
        began = time.perf_counter()
        read_quantities((row * letters)[:letters] + " 7 m of pipe")
        return time.perf_counter() - began

    seconds(1000)
    short, long = seconds(10_000), seconds(80_000)
    assert long < 30 and long < max(1.0, 24 * short)  # 8 times the text; the square would be 64 times


def test_a_row_of_figures_is_never_cut_inside_one():
    out = read_quantities("1 1 " * 1500 + "1 250 m3")
    assert out["quantities"] == [] and out["not_read"][-1]["raw"].endswith("250 m3")


def test_a_not_far_before_a_figure_is_not_said_to_be_about_it():
    (row,) = read_quantities("If the builder has not become entitled to receive the final certificate by the date 28 days prior, he shall extend it.")["quantities"]
    assert row["negated_unsure"] is True and "negated" not in row


def test_a_metre_in_a_line_of_capitals_is_a_metre():
    assert [(q["value"], q["unit"]) for q in read_quantities("LENGTH OF KERB 20 M")["quantities"]] == [(20, "m")]
