"""Domain semantics of the v2 document blocks (aviation, finance) and
the shared document reader.

Each test reads a document written for it (invented entities and figures,
varied layouts) and checks a result against the standard industry
definition of the quantity:

* computed metrics use the standard formula, period basis and denominator,
  and a value the document states wins over one computed from it;
* metrics stated in the usual wordings, abbreviations and layouts are read;
* extracted names stop at the end of the entity;
* the conditions an audit report raises are returned as
  structured findings, not only as context text.
"""

import asyncio
import json
import logging

import pytest

from app.blocks.aviation_v2 import AviationBlockV2
from app.blocks.finance_v2 import FinanceBlockV2
from app.core import document_facts as df


def run(block, text, **params):
    logging.disable(logging.WARNING)
    try:
        out = asyncio.run(block.execute({"text": text}, params))
    finally:
        logging.disable(logging.NOTSET)
    assert out["status"] == "success", out
    return out["result"]


def value(result, name, field="metrics"):
    entry = result[field].get(name) or {}
    return entry.get("value")


def party_names(result):
    return [p["name"] for p in result["parties"]]


# ---------------------------------------------------------------------------
# shared reader: reporting period, names, units, multiples
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, days, basis", [
    ("Statement period: 1 June 2027 to 30 June 2027", 30, "range"),
    ("MONTHLY FLASH REPORT - JULY 2027\nRooms sold: 900", 31, "month"),
    ("Occupancy summary for February 2028", 29, "month"),  # leap year
    ("Quarter ended 30 September 2027", 92, "quarter"),
    ("For the year ended 31 March 2027", 365, "year"),
    ("Days in period: 28", 28, "stated"),
])
def test_reporting_period_basis(text, days, basis):
    period = df.reporting_period(text)
    assert period is not None and period["days"] == days and period["basis"] == basis


def test_reporting_period_is_not_a_guest_stay():
    assert df.reporting_period("Arrival: 3 May 2027\nDeparture: 7 May 2027\nGuest: Ilse Varn") is None


def test_name_reader_stops_at_the_end_of_the_name():
    text = "Guest: Mr. Anselm Okoro  Room: 512\nCaptain: Brigid Tanaka First Officer: Omar Lindqvist"
    assert df.read_name(text, text.index("Mr.")) == "Mr. Anselm Okoro"
    assert df.read_name(text, text.index("Brigid"), extra_stops=("first officer",)) == "Brigid Tanaka"
    assert df.read_name("Dr. Imke Sorensen\nAllergies: none", 4) == "Imke Sorensen"


def test_units_and_multiples_are_read():
    figures = {f["label"]: f for f in df.extract_figures(
        "Leverage (net debt / EBITDA)      2.3x\nInterest cover                    6.1x\n"
        "Free cash flow was $12.4 million.\nFasting glucose 6.4 mmol/L.")}
    assert figures["Interest cover"]["value"] == 6.1 and figures["Interest cover"]["kind"] == "ratio"
    assert figures["Free cash flow"]["value"] == 12_400_000  # the line above is not part of its label


def test_unit_does_not_take_the_full_stop():
    fig = df.extract_figures("Serum potassium: 5.9 mmol/L.")[0]
    assert fig["unit"] == "mmol/L"


# ---------------------------------------------------------------------------
# aviation: utilisation, dispatch reliability, cancellation rate, crew
# ---------------------------------------------------------------------------

AVIATION_OPS = """Operational Performance Summary - Q2 2027 (1 April 2027 to 30 June 2027)
Operator: Northwind Island Airways Ltd operates a fleet of 8 Dash 8-400 aircraft.
Number of aircraft: 8
Block hours: 6,552
Scheduled departures: 7,280
Technical delays: 22
Technical cancellations: 6
Cancelled flights: 11
Fuel consumed: 4,914,000 kg
Captain: Saoirse Delaney First Officer: Kofi Mensah-Lund
Airframe total time: 31,408 FH
"""


def test_aviation_rates_follow_standard_definitions():
    r = run(AviationBlockV2(), AVIATION_OPS)
    days = 30 + 31 + 30
    assert value(r, "utilization_rate") == pytest.approx(6_552 / (8 * days), abs=0.01)
    assert value(r, "dispatch_reliability") == pytest.approx((7_280 - 22 - 6) / 7_280 * 100, abs=0.01)
    # all cancellations over scheduled flights (technical cancellations are
    # a subset and do not make the rate on their own)
    assert value(r, "cancellation_rate") == pytest.approx(11 / 7_280 * 100, abs=0.01)
    assert value(r, "fuel_burn_per_hour") == pytest.approx(4_914_000 / 6_552, abs=0.5)


def test_aviation_count_is_not_read_as_a_rate():
    r = run(AviationBlockV2(), "Technical cancellations: 9\nAircraft: 3\n")
    assert value(r, "cancellation_rate") is None


def test_aviation_crew_and_operator_names_stop_at_the_entity():
    r = run(AviationBlockV2(), AVIATION_OPS)
    names = party_names(r)
    assert "Saoirse Delaney" in names and "Kofi Mensah-Lund" in names
    assert any(n.rstrip(".") == "Northwind Island Airways Ltd" for n in names)
    assert not any("First Officer" in n or "operates" in n or "Ltd operates" in n for n in names)


def test_aviation_flight_hours_keep_thousands():
    r = run(AviationBlockV2(), AVIATION_OPS)
    hours = [e["value"] for e in r["entities"]["flight_hours"]]
    assert "31408" in hours


AVIATION_AUDIT = """PART-145 OVERSIGHT AUDIT
Audit reference: OA-27-114
Organisation: Lindmark Aero Services AB
Lead Auditor: Pieter Haverkamp

Findings
Finding 1 (Level 1): Aircraft released to service with an open deferred defect beyond its rectification interval.
Corrective action due: 3 May 2027
Finding 2 (Level 2): Shelf-life items in bonded store not segregated from serviceable stock.
Finding 3 (Observation): Tool control board labels faded.

Conclusion
Approval remains valid subject to immediate closure of the Level 1 finding.
"""


def test_aviation_audit_findings_are_structured():
    r = run(AviationBlockV2(), AVIATION_AUDIT)
    findings = [f for f in r["conclusion"]["findings"] if f["category"] == "finding"]
    assert [f.get("level") for f in findings] == ["level 1", "level 2", "observation"]
    assert findings[0]["fields"]["corrective_action_due"] == "3 May 2027"
    assert findings[1]["statement"].startswith("Shelf-life items")
    assert "level_1_finding" in r["conclusion"]["flags"]


# ---------------------------------------------------------------------------
# finance: ratios from statements, stated KPIs, audit findings
# ---------------------------------------------------------------------------

FINANCE_STATEMENTS = """TOLLGATE PRECISION COMPONENTS PLC
CONSOLIDATED INCOME STATEMENT
For the year ended 31 December 2027
(in thousands of USD)

                                    2027          2026
Revenue                          240,000       200,000
Cost of sales                   (150,000)     (128,000)
Gross profit                      90,000        72,000
Operating profit                  36,000        28,000
Profit for the year               24,000        18,000

CONSOLIDATED BALANCE SHEET (extract)
                                    2027          2026
Total assets                     300,000       260,000
Borrowings                        60,000        70,000
Total equity                     150,000       130,000
"""


def test_finance_ratios_use_standard_definitions():
    r = run(FinanceBlockV2(), FINANCE_STATEMENTS)
    assert r["document_type"] == "profit_loss"  # the first statement's title
    assert value(r, "operating_margin") == pytest.approx(15.0, abs=0.01)
    assert value(r, "revenue_growth") == pytest.approx(20.0, abs=0.01)
    assert value(r, "net_margin") == pytest.approx(10.0, abs=0.01)
    roe = r["metrics"]["return_on_equity"]
    assert roe["value"] == pytest.approx(24_000 / 140_000 * 100, abs=0.01)  # average equity
    assert roe["inputs"]["denominator_basis"] == "average"
    assert value(r, "return_on_assets") == pytest.approx(24_000 / 280_000 * 100, abs=0.01)
    assert value(r, "debt_to_equity") == pytest.approx(60_000 / 150_000, abs=0.0001)


def test_finance_kpis_stated_in_common_wordings():
    text = """H1 2027 TRADING UPDATE - Marrowfield Foods Group
Net sales were down 3.6% against the prior half, at $96.2 million.
Adj. EBITDA margin: 14.9%
ROE of 11.2% on a trailing basis.
Net debt / EBITDA        2.4x
D/E ratio                0.81x
Net debt: $41.0 million
"""
    r = run(FinanceBlockV2(), text)
    assert value(r, "revenue_growth") == -3.6
    assert value(r, "ebitda_margin") == 14.9
    assert value(r, "return_on_equity") == 11.2
    assert value(r, "net_debt_to_ebitda") == 2.4
    assert value(r, "debt_to_equity") == 0.81
    assert value(r, "total_debt") is None  # net debt is not gross debt
    assert value(r, "net_debt") == 41_000_000


FINANCE_AUDIT = """INDEPENDENT AUDITOR'S REPORT
To the members of Bramwell Coastal Holdings Ltd

Qualified opinion
We have audited the financial statements of Bramwell Coastal Holdings Ltd. In our opinion, except for the possible effects of the matter described in the Basis for qualified opinion section, the financial statements give a true and fair view.

Basis for qualified opinion
We were unable to observe the counting of physical inventories at 31 March 2027, carried at $6.4 million, and could not satisfy ourselves by alternative means.

Key audit matters
Valuation of investment property
The Group's investment property of $88.0 million is measured at fair value using unobservable inputs.

Recoverability of trade receivables
Receivables over 120 days past due increased to $3.1 million during the year.

Other matter - internal controls
In the course of our audit we identified a material weakness in controls over revenue cut-off.
"""


def test_finance_audit_conditions_become_structured_findings():
    r = run(FinanceBlockV2(), FINANCE_AUDIT)
    c = r["conclusion"]
    for flag in ("basis_for_modification", "scope_limitation", "key_audit_matters", "material_weakness"):
        assert flag in c["flags"], flag
    kams = [f for f in c["findings"] if f["category"] == "key_audit_matters"]
    assert [f["title"] for f in kams] == ["Valuation of investment property", "Recoverability of trade receivables"]
    assert any(f["category"] == "material_weakness" and "revenue cut-off" in f["statement"] for f in c["findings"])
    basis = next(f for f in c["findings"] if f["category"] == "basis_for_modification")
    assert basis["statement"].startswith("We were unable to observe")


def test_clean_audit_raises_no_weakness():
    text = ("INDEPENDENT AUDITOR'S REPORT\nOpinion\nIn our opinion the financial statements present fairly.\n"
            "During our audit we did not identify any material weakness in internal control.\n")
    assert "material_weakness" not in run(FinanceBlockV2(), text)["conclusion"]["flags"]
