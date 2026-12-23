"""spec_analyzer: a strength keeps its unit and direction, a code is read whole, and what shall not be is no requirement.

Before: "f'c = 30 MPa" gave nothing, "fc' = 4,000 psi" a strength of "4,000", "37.5 MPa concrete" one of 5, "EN 1992-1-1"
was cut to 1992-1, and "shall not be Grade 40" asked for Grade 40.
"""

from __future__ import annotations

import asyncio
import shutil
import subprocess
import sys
import time
from pathlib import Path

import fitz
import pytest

from app.blocks.spec_analyzer import SpecAnalyzerBlock
from block_registry.spec_analyzer.kspecread import lookup_grade, lookup_standard, read_spec

ROOT = Path(__file__).resolve().parents[2]


def _values(rows, *types):
    return [r["value"] for r in rows if not types or r["type"] in types]


@pytest.mark.parametrize("text,kind,amount,unit,mpa,bound", [
    ("f'c = 30 MPa", "concrete_strength", 30, "MPa", 30, None), ("fc' = 4,000 psi", "concrete_strength", 4000, "psi", 27.579, None),
    ("f\u2019c shall be not less than 280 kg/cm2", "concrete_strength", 280, "kg/cm2", 27.4586, "at_least"), ("fc = 25 kPa", "concrete_strength", 25, "kPa", 0.025, None),
    ("fy = 60 ksi", "rebar_yield", 60, "ksi", 413.6854, None), ("Use 37.5 MPa concrete.", "concrete_strength", 37.5, "MPa", 37.5, None),
    ("Compressive strength shall not be more than 2.5 N/mm2.", "concrete_strength", 2.5, "MPa", 2.5, "at_most"),
    ("Tensile strength of at least 500 MPa", "strength", 500, "MPa", 500, "at_least"),
])
def test_a_strength_has_its_figure_unit_and_direction(text, kind, amount, unit, mpa, bound):
    (row,) = read_spec(text)["grade_requirements"]
    assert (row["type"], row["amount"], row["unit"], row["mpa"], row.get("bound")) == (kind, amount, unit, mpa, bound)


@pytest.mark.parametrize("text", ["f'c = 30", "fy = 420 for all bars"])
def test_a_strength_without_a_unit_is_listed_and_not_given(text):
    out = read_spec(text)
    assert out["grade_requirements"] == [] and "no unit" in out["not_read"][0]["reason"]


@pytest.mark.parametrize("text,grades", [
    ("Concrete M25 in footings", ["M25"]), ("B500B bars", ["B500B"]), ("Concrete of C30/37", ["C30/37"]), ("S355J2 plates and Fe 500 bars", ["S355J2", "Fe 500"]),
    ("Grades 40 and 60 bars", ["40", "60"]), ("Bolts of Grade 8.8", ["8.8"]), ("Cement shall be Type II or Type V.", ["II", "V"]), ("Finish of Class A", ["A"]),
    ("The type of concrete, the grade beam and a grade 300 mm below", []),
])
def test_a_grade_is_read_whole_with_or_without_the_word(text, grades):
    assert _values(read_spec(text)["grade_requirements"], "grade") == grades


@pytest.mark.parametrize("text,code", [("M25 as shown", "M25"), ("Provide C20 at each bay", "C20")])
def test_a_code_with_two_readings_is_left_open(text, code):
    out = read_spec(text)
    assert out["grade_requirements"] == [] and out["not_read"][0]["raw"] == code and "can be" in out["not_read"][0]["reason"]
    assert read_spec("Fix M20 bolts cast into the concrete.")["grade_requirements"] == []


@pytest.mark.parametrize("text,names", [
    ("Design to EN 1992-1-1 and BS EN 206.", ["EN 1992-1-1", "BS EN 206"]), ("BS EN 1992-1-1:2004+A1:2014 applies.", ["BS EN 1992-1-1:2004+A1:2014"]),
    ("Welders to BS EN ISO 9606-1:2017", ["BS EN ISO 9606-1:2017"]), ("ASTM A615/A615M-22, A706 and A996", ["ASTM A615/A615M-22", "ASTM A706", "ASTM A996"]),
    ("Weld to AWS D1.1/D1.1M; soil to AASHTO M 145.", ["AWS D1.1/D1.1M", "AASHTO M 145"]), ("The cover IS 40 mm, mixed AS 3 parts.", []),
])
def test_a_standard_is_named_whole_and_once(text, names):
    assert [s["reference"] for s in read_spec(text)["standards_referenced"]] == names


@pytest.mark.parametrize("text,out_of,asked", [
    ("Steel shall not be Grade 40. Concrete shall not conform to ACI 318.", ["40", "318"], []),
    ("Reinforcement shall not be\nGrade 40", ["40"], []), ("Grade 40 bars shall not be used.", ["40"], []), ("Use Grade 60 bars, not Grade 80.", ["80"], ["60"]),
    ("BS 4449 is not acceptable; use ASTM A615.", ["4449"], ["A615"]), ("Use B500B bars instead of B500A.", ["B500A"], ["B500B"]),
    ("Do not use concrete of 20 MPa.", ["20"], []), ("Under no circumstances shall Grade 40 be used.", ["40"], []), ("The use of Grade 40 is prohibited.", ["40"], []),
])
def test_what_shall_not_be_is_ruled_out_and_not_asked_for(text, out_of, asked):
    out = read_spec(text)
    assert sorted(_values(out["excluded"])) == sorted(out_of) and _values(out["grade_requirements"]) == asked
    assert not {s["value"] for s in out["standards_referenced"]} & set(out_of)


@pytest.mark.parametrize("text,value,bound", [
    ("Bars shall not be lower than Grade 60.", "60", "at_least"), ("Concrete shall not be weaker than C30/37.", "C30/37", "at_least"), ("Grade 60 bars or higher", "60", None),
    ("Grade 60 or higher", "60", "at_least"), ("No admixture other than Type F shall be used.", "F", None), ("Do not deliver bars without a certificate to BS 4449.", "4449", None),
])
def test_a_not_that_belongs_to_a_limit_or_a_condition_still_asks(text, value, bound):
    out = read_spec(text)
    (row,) = [r for r in out["grade_requirements"] if r["value"] == value]
    assert row.get("bound") == bound and out["excluded"] == []


def test_a_not_that_may_mean_something_else_leaves_the_grade_open():
    out = read_spec("Reinforcement in walls not shown shall be Grade 60.")
    assert out["grade_requirements"] == out["excluded"] == [] and 'holds a "not"' in out["not_read"][0]["reason"]


def test_a_duty_that_is_not_required_is_told_apart_and_none_is_cut_off():
    out = read_spec("Shop drawings are not required for kerbs. No submittal required. " + "Shop drawings shall be sent for doors. " * 7)
    assert [f["flag_type"] for f in out["compliance_flags"]] == ["shop_drawing"] * 7
    assert [f["flag_type"] for f in out["compliance_not_asked_for"]] == ["shop_drawing", "submittal"]


def test_what_is_said_of_a_material_keeps_its_decimals_and_what_is_forbidden_is_apart():
    out = read_spec("Concrete shall have a water-cement ratio of 0.45 or less. Aggregate shall not contain more than 0.05 % chloride. Concrete shall not be dropped freely.")
    assert any("0.45 or less" in m["specification"] for m in out["material_specs"])
    assert [m["specification"] for m in out["material_prohibitions"]] == ["shall not be dropped freely"] or \
        {m["material_type"] for m in out["material_prohibitions"]} == {"aggregate", "concrete"}


@pytest.mark.parametrize("name,reference", [("BS EN 1992-1-1:2004", "BS EN 1992"), ("EN 206", "BS EN 206"), ("ASTM A615/A615M-22", "ASTM A615"), ("ACI 318M-14", "ACI 318"), ("ISO 9001", None)])
def test_a_standard_is_known_by_its_name_without_year_and_part(name, reference):
    assert (lookup_standard(name) or {}).get("reference") == reference


def test_a_grade_says_only_what_its_standard_gives():
    assert lookup_grade("Grade 60")["fy_mpa"] == 420 and lookup_grade("M30") == {**lookup_grade("M30"), "fcu_mpa": 30, "fck_mpa": None}
    assert lookup_grade("C30")["certain"] is False and "cube" in lookup_grade("C30")["note"] and "certain" not in lookup_grade("C30/37")


def test_pages_without_text_are_named(tmp_path):
    doc = fitz.open()
    for n in range(3):
        page = doc.new_page()
        if n != 1:
            page.insert_text((50, 60), "Rebar to ASTM A615 Grade 60, with words enough for a text layer on this page of the file. " * 2)
        else:
            page.draw_rect(fitz.Rect(50, 50, 200, 200), fill=(0.5, 0.5, 0.5))
    doc.save(tmp_path / "mixed.pdf")
    out = asyncio.run(SpecAnalyzerBlock().process({"file_path": str(tmp_path / "mixed.pdf")}))
    assert out["status"] == "success" and out["pages_without_text"] == [2] and "hold no text layer" in out["note"]


@pytest.mark.parametrize("row", ["Grade 60 ", "ASTM A615, ", "not Grade 40 ", "shop drawing ", "waterproof   ", "\n", "Concrete shall be C30 to ACI 318. "])
def test_the_time_grows_in_line_with_the_text(row):
    def seconds(letters):
        began = time.perf_counter()
        read_spec((row * letters)[:letters] + " end")
        return time.perf_counter() - began

    seconds(1000)
    short, long = seconds(10_000), seconds(80_000)
    assert long < 60 and long < max(1.0, 24 * short)


@pytest.mark.parametrize("name", ["quantities.py", "wording.py"])
def test_both_readers_of_text_carry_the_same_reader_of_figures(name):
    """Each block is copied alone, so each holds its own copy; the two never drift apart."""
    assert (ROOT / "block_registry/spec_analyzer/kspecread" / name).read_bytes() == (ROOT / "block_registry/construction_v2/ksitetext" / name).read_bytes()


def test_the_block_runs_from_its_own_folder_alone(tmp_path):
    shutil.copytree(ROOT / "block_registry/spec_analyzer", tmp_path / "part", ignore=shutil.ignore_patterns("__pycache__"))
    doc = fitz.open()
    doc.new_page().insert_text((50, 60), "Slabs shall be of concrete C40/50.")
    doc.save(tmp_path / "a.pdf")
    code = ("import sys; sys.path.insert(0, 'part'); from block import run\n"
            "for given in ({'input': 'B500B bars'}, {'file_path': 'a.pdf'}):\n    print(run(**given)['grade_requirements'][0]['value'])\n"
            "print(run(input=' ')['status'], run(file_path='none.pdf')['status'])")
    done = subprocess.run([sys.executable, "-I", "-c", code], cwd=tmp_path, capture_output=True, text=True, check=True)
    assert done.stdout.split() == ["B500B", "C40/50", "error", "error"]


def test_the_construction_container_passes_on_the_unit_and_what_is_ruled_out():
    from app.containers.construction import ConstructionContainer

    container = ConstructionContainer()
    container.wire("spec_analyzer", SpecAnalyzerBlock())
    out = asyncio.run(container.process_specification_full(
        {"extracted_text": "Concrete strength shall be not less than 4,000 psi. Steel shall not be Grade 40. Fix M25 as shown."}, {}))
    (strength,) = [i for i in out["spec_items"] if i["key"] == "concrete_strength"]
    assert (strength["value"], strength["bound"]) == ("4,000 psi", "at_least")
    assert [e["value"] for e in out["excluded"]] == ["40"] and [n["raw"] for n in out["not_read"]] == ["M25"]
