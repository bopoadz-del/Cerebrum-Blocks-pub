"""spec_analyzer adds to the shared reader what a grade or a standard is by its own standard, and the sections."""

from __future__ import annotations

import pytest

from block_registry.spec_analyzer.kspecread import lookup_grade, lookup_standard, read_spec


@pytest.mark.parametrize("name,reference", [("BS EN 1992-1-1:2004", "BS EN 1992"), ("EN 206", "BS EN 206"), ("ASTM A615/A615M-22", "ASTM A615"), ("ACI 318M-14", "ACI 318"), ("ISO 9001", None)])
def test_a_standard_is_known_by_its_name_without_year_and_part(name, reference):
    assert (lookup_standard(name) or {}).get("reference") == reference


def test_a_grade_says_only_what_its_standard_gives():
    assert lookup_grade("Grade 60")["fy_mpa"] == 420 and lookup_grade("M30")["fcu_mpa"] == 30 and lookup_grade("M30")["fck_mpa"] is None
    assert lookup_grade("C30")["certain"] is False and "cube" in lookup_grade("C30")["note"] and "certain" not in lookup_grade("C30/37")


def test_a_grade_that_is_ruled_out_is_a_fact_like_any_other_with_its_sentence():
    out = read_spec("Steel shall not be Grade 40 rebar. Use ASTM A615. ASTM A615 is stamped on each bar.")
    grade = out["facts"][0]
    assert (grade["value"], grade["resolved"]["fy_mpa"], grade["words_that_decide"]) == ("40", 280, ["shall not"])
    assert [(s["reference"], s["times"]) for s in out["standards_referenced"]] == [("ASTM A615", 2)]
    assert out["grade_requirements"] is None and "language model" in out["how_to_use"] and "excluded" not in out


def test_the_titles_of_the_sections_are_listed():
    assert read_spec("SECTION 03300 - CAST-IN-PLACE CONCRETE\nPart 1. Cover is 40 mm.")["sections"] == ["CAST-IN-PLACE CONCRETE"]


def _read(text):
    out = read_spec(text)
    return [(f["value"], f["unit"] or f["currency"], f.get("per")) for f in out["facts"]] + [("not read", n["raw"]) for n in out["not_read"]]


@pytest.mark.parametrize("text,sums", [
    ("The bond is USD 1,000,000 / SAR 3,750,000.", [(1000000, "USD", None), (3750000, "SAR", None)]),
    ("The advance is KWD 1,250.125 / USD 4,100.50.", [(1250.125, "KWD", None), (4100.5, "USD", None)]),
    ("EUR 5,000/USD 5,400", [(5000, "EUR", None), (5400, "USD", None)]),
    ("SAR 45,000 / SAR 50,000", [(45000, "SAR", None), (50000, "SAR", None)]),
    ("5,000 SAR/6,000 USD", [(5000, "SAR", None), (6000, "USD", None)]),
    ("USD 1.5 million / SAR 5.6 million", [(1500000, "USD", None), (5600000, "SAR", None)]),
    ("USD 45M/SAR 170M", [(45000000, "USD", None), (170000000, "SAR", None)]),
    ("KWD 1 / Saudi riyals 12 / USD three", [(1, "KWD", None), (12, "riyals", None), (3, "USD", None)]),
    ("A deposit of SAR 500 / USD 133 per month", [(500, "SAR", None), (133, "USD", "month")]),
    ("The factor is SAR 100 per USD 26.67.", [(100, "SAR", "USD 26.67"), (26.67, "USD", None)]),
])
def test_a_sum_behind_a_stroke_keeps_its_currency_and_is_no_per(text, sums):
    assert _read(text) == sums


@pytest.mark.parametrize("text,facts", [
    ("Rate: SAR 500 / day.", [(500, "SAR", "day")]), ("SAR 120/bag", [(120, "SAR", "bag")]), ("The rate is 3.75 SAR/USD.", [(3.75, "SAR", "USD")]),
    ("SAR 4.5M/year", [(4500000, "SAR", "year")]), ("SAR 40/thousand bricks", [(40, "SAR", "thousand")]), ("Bags of 25 kg/bag", [(25, "kg", "bag")]),
])
def test_what_is_written_as_a_per_stays_one(text, facts):
    assert _read(text) == facts


@pytest.mark.parametrize("text,facts", [
    ("Cover 40 mm/50 mm", [(40, "mm", None), (50, "mm", None)]), ("Cover 40mm/50mm/60mm", [(40, "mm", None), (50, "mm", None), (60, "mm", None)]),
    ("Strength 25 N/mm2/3600 psi", [(25, "MPa", None), (3600, "psi", None)]), ("Supply 230 V/50 Hz", [(230, "V", None), (50, "Hz", None)]),
    ("Tolerance +5 mm/-3 mm", [(5, "mm", None), (-3, "mm", None)]), ("Between 28 days/7 days", [(28, "day", None), (7, "day", None)]),
    ("Pipe 100 mm/DN100", [(100, "mm", None), ("DN100", None, None)]), ("Bars 16 mm / T16", [(16, "mm", None), ("T16", None, None)]),
    ("Boards six foot/four foot", [(6, "ft", None), (4, "ft", None)]), ("Fee SAR 500 per two days", [(500, "SAR", "two days"), (2, "day", None)]),
    ("At 5 m/s2a", [(5, None, None), ("m/s2a", None, None)]), ("Codes A/101 and 12/-3", [("A/101", None, None), (12, None, None), ("3", None, None)]),
])
def test_a_figure_behind_a_stroke_is_a_figure_and_the_first_keeps_its_unit(text, facts):
    assert _read(text) == facts
