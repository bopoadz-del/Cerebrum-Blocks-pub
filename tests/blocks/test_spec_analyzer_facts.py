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
