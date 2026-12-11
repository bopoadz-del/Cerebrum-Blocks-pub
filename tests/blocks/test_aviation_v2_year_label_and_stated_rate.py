"""aviation_v2: a calendar year in a label is never the value, and a per-day
rate the document states wins over one the block would compute.

"<label> in <year>: <number>" names the period in the label; the figure is
the number after the colon, thousands separators included. A daily rate set
beside a period total -- in parentheses, after a comma -- is the document's
own utilisation and is reported as stated, even when the block's own
hours / (aircraft x days) would give another value.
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


# -- a year in the label before the colon -----------------------------------------------

def test_year_in_label_before_colon_is_not_the_hours():
    text = ("Seaplane division review. Airborne hours in 2037: 3,358 for the sole DHC-3 Otter, "
            "over 292 days of the lake season.")
    result = _run(text)
    assert "3358" in _hours(result)
    assert "2037" not in _hours(result)
    util = _util(result)
    assert util["inputs"]["flight_hours"] == 3358
    assert util["inputs"]["aircraft"] == 1
    assert util["inputs"]["days"] == 292
    assert util["value"] == pytest.approx(3358 / 292, abs=0.01)
    assert util["source"] == "computed_from_document"


def test_year_in_label_with_registration_and_separated_thousands():
    text = "Flying hours in 2044: 2,555 recorded by aircraft TF-NRK across 365 days of operation."
    result = _run(text)
    assert _hours(result) == ["2555"]
    util = _util(result)
    assert util["inputs"]["flight_hours"] == 2555
    assert util["value"] == pytest.approx(7.0, abs=0.01)


def test_fiscal_year_in_label_is_skipped_by_the_shared_reader():
    text = "Block hours for FY2041: 12,410 across the network."
    fig = df.find_near(text, ["block hours"])
    assert fig is not None and fig["value"] == 12410
    figures = df.extract_figures(text)
    assert df.find_metric(figures, ["block hours"], "number", 2)["value"] == 12410


def test_shared_reader_year_in_label_for_other_domains():
    # the same structure in a non-aviation vocabulary
    text = "Admissions in 2039: 1,872 patients across both wards."
    figures = df.extract_figures(text)
    fig = df.find_metric(figures, ["admissions"], "number", 2) or df.find_near(text, ["admissions"])
    assert fig["value"] == 1872


def test_year_as_period_reference_is_not_counted_as_hours():
    text = "The only Pilatus PC-24 operated by the trust flew 1,496 hours during 2042."
    result = _run(text)
    assert "2042" not in _hours(result)
    assert "1496" in _hours(result)
    util = _util(result)
    assert util["inputs"]["flight_hours"] == 1496
    assert util["inputs"]["days"] == 365


def test_year_after_period_word_is_not_a_prose_count():
    text = "Ferry hours during 2046 were not reported by the lessor."
    assert not [f for f in df.extract_figures(text) if f["value"] == 2046]
    assert df.find_near(text, ["ferry hours"]) is None
    assert "2046" not in _hours(_run(text))


# -- a stated per-day rate -----------------------------------------------------------------

def test_parenthetical_rate_after_a_period_total_is_used():
    text = "Revenue hours in 2038: 4,745 over 365 days (13.0 hours per day) for the shuttle programme."
    result = _run(text)
    util = _util(result)
    assert util["value"] == 13.0
    assert util["source"] == "document"
    assert util["unit"] == "hours/day"
    assert "4745" in _hours(result)
    assert "2038" not in _hours(result)


def test_stated_rate_overrides_a_computed_one_that_disagrees():
    # 3,066 / (3 x 365) would be 2.8 per aircraft per day; the report states 8.4
    text = ("Commuter fleet statistics. Block hours: 3,066 over 365 days (8.4 hours per day) "
            "for our 3 Islanders.")
    util = _util(_run(text))
    assert util["value"] == 8.4
    assert util["source"] == "document"


def test_rate_after_a_comma_wins_over_the_computed_value():
    text = ("Flight hours in 2049: 1,092 for aircraft SX-DKV over 182 days, an average of "
            "6.3 hours per day.")
    util = _util(_run(text))
    assert util["value"] == 6.3
    assert util["source"] == "document"
    assert util["inputs"]["aircraft"] == 1


def test_rate_glossing_a_non_flying_total_is_not_utilisation():
    text = "Crew rest at the outstation: 560 hours over 56 days (10 hours per day)."
    util = _util(_run(text))
    assert util["value"] is None


# -- null cases stay null ------------------------------------------------------------------

@pytest.mark.parametrize("text", [
    "The maintenance hangar at the southern apron was repainted during 2043.",
    "Hangar availability in 2040: not published.",
    "Ground handling hours in 2045: 1,640 for the apron team.",
    "Simulator training took 6 hours per day for the new cadets.",
])
def test_no_utilisation_without_flying_figures(text):
    result = _run(text)
    assert _util(result)["value"] is None
    assert not [h for h in _hours(result) if h.startswith("20") and len(h) == 4]
