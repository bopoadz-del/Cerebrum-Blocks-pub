"""aviation_v2: utilisation (hours per aircraft per day) read from running text.

A report often gives a single aircraft's hours and the length of the period in
a sentence, or states the daily figure itself. The block reads the hours,
the days and the aircraft from the prose: one aircraft named by its mark or
type is a fleet of one, and a stated per-day figure is reported as stated.
"""

import asyncio

import pytest

from app.blocks.aviation_v2 import AviationBlockV2
from app.core import document_facts as df


def _run(text: str) -> dict:
    return asyncio.run(AviationBlockV2().process({"text": text}))


def _util(result: dict) -> dict:
    return result["metrics"]["utilization_rate"]


def _hours(result: dict) -> list:
    return [e["value"] for e in result["entities"]["flight_hours"]]


# -- single aircraft, hours over days ------------------------------------------------

def test_single_registered_aircraft_hours_over_days():
    text = ("Charter activity note. Air ambulance OY-RVK, a Beechcraft 200, flew 117 hours "
            "over 26 days while on contract to the regional health service.")
    result = _run(text)
    util = _util(result)
    assert util["value"] == pytest.approx(117 / 26, abs=0.01)
    assert util["unit"] == "hours/day"
    assert util["source"] == "computed_from_document"
    assert util["inputs"]["flight_hours"] == 117
    assert util["inputs"]["aircraft"] == 1
    assert util["inputs"]["days"] == 26
    assert "117" in _hours(result)


def test_single_aircraft_named_by_type_and_a_day_span_with_a_noun():
    text = ("Season wrap-up: the Bombardier Global 6500 accumulated 90.5 hours during a 35-day "
            "summer deployment from its island base.")
    util = _util(_run(text))
    assert util["value"] == pytest.approx(90.5 / 35, abs=0.01)
    assert util["inputs"]["aircraft"] == 1
    assert util["inputs"]["aircraft_basis"] == "one named aircraft"


def test_sole_aircraft_hours_in_hrs_over_a_period_of_days():
    text = ("The club's sole glider tug logged 38 hrs over a period of 19 days, "
            "with no technical defects raised.")
    result = _run(text)
    util = _util(result)
    assert util["value"] == pytest.approx(2.0, abs=0.01)
    assert util["inputs"]["aircraft_basis"] == "one aircraft stated"
    assert "38" in _hours(result)


def test_single_aircraft_hours_over_a_stated_month():
    text = "Aircraft LN-WDT flew 182 flight hours in November 2026 on the coastal network."
    util = _util(_run(text))
    assert util["value"] == pytest.approx(182 / 30, abs=0.01)
    assert util["inputs"]["days"] == 30


# -- stated per-day figure -------------------------------------------------------------

def test_stated_per_day_rate_is_reported_as_stated():
    text = ("Survey helicopter VH-QLD clocked 141 hours across 29 days, an average of 5.1 "
            "hours per day, against a contracted minimum of 4 flight hours a day.")
    result = _run(text)
    util = _util(result)
    assert util["value"] == 5.1
    assert util["unit"] == "hours/day"
    assert util["source"] == "document"
    assert "141" in _hours(result)


def test_stated_daily_rate_alone_is_enough():
    text = "Throughout the trial the demonstrator airframe averaged 3.4 hrs/day."
    util = _util(_run(text))
    assert util["value"] == 3.4
    assert util["source"] == "document"


def test_a_mark_starting_with_a_digit_is_not_read_as_a_figure():
    text = ("Utilisation review: aircraft 9H-MLT, an Airbus A321neo, flew a total of 341 block hours "
            "over a period of 31 days, which equates to 11.0 hours per day.")
    result = _run(text)
    util = _util(result)
    assert util["value"] == 11.0
    assert util["source"] == "document"
    assert "9H-MLT" in [e["value"] for e in result["entities"]["aircraft_registrations"]]
    assert df.parse_number("aircraft 9H-MLT, an Airbus") is None


# -- multi-aircraft fleet --------------------------------------------------------------

def test_fleet_hours_over_aircraft_and_days():
    text = ("Quarterly operations: the carrier operated a fleet of 6 aircraft, which flew "
            "4,212 block hours over the 78-day review period.")
    util = _util(_run(text))
    assert util["value"] == pytest.approx(4212 / (6 * 78), abs=0.01)
    assert util["inputs"]["aircraft"] == 6
    assert util["inputs"]["days"] == 78


def test_fleet_with_plural_type_designator():
    text = "Network update: our 7 Dash 8s flew 2,940 hours over 35 days."
    util = _util(_run(text))
    assert util["value"] == pytest.approx(2940 / (7 * 35), abs=0.01)
    assert util["inputs"]["aircraft"] == 7


def test_fleet_combined_daily_hours_are_shared_over_the_fleet():
    text = "The fleet of 5 aircraft flew a combined 41 hours per day in peak season."
    util = _util(_run(text))
    assert util["value"] == pytest.approx(8.2, abs=0.01)
    assert util["source"] == "computed_from_document"


def test_per_aircraft_per_day_figure_for_a_fleet():
    text = "Its 9 freighters averaged 7.7 hours per aircraft per day across the winter schedule."
    util = _util(_run(text))
    assert util["value"] == 7.7
    assert util["source"] == "document"


def test_two_marks_with_separate_hours_are_not_taken_as_one_aircraft():
    text = "D-AXEL flew 64 hours and D-AXEM flew 71 hours over 28 days."
    util = _util(_run(text))
    assert util["value"] is None
    assert "Insufficient inputs" in util["error"]


# -- missing inputs ------------------------------------------------------------------

def test_missing_days_gives_a_clean_null():
    text = "Trainer aircraft ZS-TFN flew 47 hours on the instrument syllabus."
    result = _run(text)
    util = _util(result)
    assert util["value"] is None
    assert "Insufficient inputs" in util["error"]
    assert "47" in _hours(result)


def test_hours_that_are_not_flying_time_are_not_used():
    text = ("Heavy check on C-FTRQ took 96 hours over 4 days and consumed 310 man hours. "
            "Crew duty is limited to 12 hours per day.")
    result = _run(text)
    util = _util(result)
    assert util["value"] is None
    assert "Insufficient inputs" in util["error"]
    assert _hours(result) == []


def test_fleet_hours_without_a_fleet_size_stay_null():
    text = "The turboprop fleet logged 1,150 block hours across 30 days."
    util = _util(_run(text))
    assert util["value"] is None
    assert "Insufficient inputs" in util["error"]


def test_labelled_lines_for_one_aircraft():
    text = ("Aircraft: OE-FKW (Diamond DA62)\n"
            "Total flight hours for the period: 58.8\n"
            "Number of days in period: 28")
    result = _run(text)
    util = _util(result)
    assert util["value"] == pytest.approx(2.1, abs=0.01)
    assert util["inputs"]["aircraft"] == 1
    assert "58.8" in _hours(result)


def test_a_per_day_rate_is_not_listed_as_a_total_of_hours():
    text = ("The lone Dornier 228 operated on the island route flew 96.6 hours between 1 and 21 "
            "October 2026, averaging 4.6 flight hours per day.")
    result = _run(text)
    util = _util(result)
    assert util["value"] == 4.6
    assert util["source"] == "document"
    assert _hours(result) == ["96.6"]
