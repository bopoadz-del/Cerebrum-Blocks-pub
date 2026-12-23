"""Domain semantics of the v2 document blocks (hotel, aviation, finance,
medical) and the shared document reader.

Each test reads a document written for it (invented entities and figures,
varied layouts) and checks a result against the standard industry
definition of the quantity:

* computed metrics use the standard formula, period basis and denominator,
  and a value the document states wins over one computed from it;
* metrics stated in the usual wordings, abbreviations and layouts are read;
* extracted names stop at the end of the entity;
* clinical facts stated in prose are read, negations are respected, and
  units are converted before a calculator uses them;
* the conditions an audit or inspection report raises are returned as
  structured findings, not only as context text.
"""

import asyncio
import json
import logging

import pytest

from app.blocks.aviation_v2 import AviationBlockV2
from app.blocks.finance_v2 import FinanceBlockV2
from app.blocks.hotel_v2 import HotelBlockV2
from app.blocks.medical_v2 import MedicalBlockV2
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
# hotel: period-basis KPIs
# ---------------------------------------------------------------------------

HOTEL_MONTH = """Quayside Lantern Hotel - Monthly Operating Statement
Reporting period: 1 September 2027 to 30 September 2027
Keys: 240
Room nights sold: 5,616
Rooms revenue: $1,066,140
Food and beverage revenue: $388,200
Total operating revenue: $1,612,300
GOP: $580,428
"""


def test_hotel_kpis_use_available_room_nights_for_the_period():
    r = run(HotelBlockV2(), HOTEL_MONTH)
    available = 240 * 30
    assert value(r, "adr") == pytest.approx(1_066_140 / 5_616, abs=0.01)
    assert value(r, "occupancy_rate") == pytest.approx(5_616 / available * 100, abs=0.01)
    assert value(r, "revpar") == pytest.approx(1_066_140 / available, abs=0.01)
    assert value(r, "goppar") == pytest.approx(580_428 / available, abs=0.01)
    assert value(r, "trevpar") == pytest.approx(1_612_300 / available, abs=0.01)
    assert value(r, "gop_margin") == pytest.approx(580_428 / 1_612_300 * 100, abs=0.01)
    inputs = r["metrics"]["revpar"]["inputs"]
    assert inputs["available_room_nights"] == available and inputs["days"] == 30
    # "Room nights sold" is not a length of stay
    assert value(r, "length_of_stay") is None


def test_hotel_stated_kpis_win_and_adr_never_uses_total_revenue():
    text = HOTEL_MONTH + "RevPAR: $150.10\n"
    r = run(HotelBlockV2(), text)
    assert value(r, "revpar") == 150.10
    no_rooms_revenue = run(HotelBlockV2(), "Hotel Sundial\nRooms sold: 300\nTotal revenue: $90,000\n")
    assert value(no_rooms_revenue, "adr") is None


def test_hotel_night_audit_columns_and_guest_name():
    text = """DAILY REVENUE REPORT - Fenwick Harbour Hotel
Business date: 02/03/2027
                     Day          Month to date
Occ %                71.5%        68.2%
ADR                  $188.40      $181.95
RevPAR               $134.71      $124.09
Guest Name: Mrs. Talia Brennan-Hoyt  Room: 705
Confirmation No: 88412207
"""
    r = run(HotelBlockV2(), text, redact_pii=False)
    assert value(r, "occupancy_rate") == 71.5
    assert value(r, "adr") == 188.4
    guests = [e["value"] for e in r["entities"].get("guest_names", [])] if "entities" in r else []
    if guests:
        assert all("Room" not in g for g in guests)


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


# ---------------------------------------------------------------------------
# hotel inspection findings
# ---------------------------------------------------------------------------

def test_hotel_inspection_violations_are_findings():
    text = """FIRE AND LIFE SAFETY INSPECTION
Premises: Oakhollow Lodge Hotel
Inspector: Rafaela Monteiro

Violations cited
1. Major: Fire door on level 3 wedged open.
   Corrective action: Remove wedge and fit hold-open device linked to alarm.
2. Minor: Emergency lighting test log not signed for August.

Outcome: Re-inspection required.
"""
    r = run(HotelBlockV2(), text)
    findings = r["conclusion"]["findings"]
    assert [f.get("level") for f in findings] == ["major", "minor"]
    assert findings[0]["fields"]["corrective_action"].startswith("Remove wedge")
    assert "health_violation" in r["conclusion"]["flags"]
    clean = run(HotelBlockV2(), "FOOD SAFETY INSPECTION\nNo critical violations observed.\nOutcome: Pass.\n")
    assert "health_violation" not in clean["conclusion"]["flags"]


# ---------------------------------------------------------------------------
# medical: prose facts, negation, units, calculators
# ---------------------------------------------------------------------------

ED_NOTE = """EMERGENCY DEPARTMENT NOTE
Patient: Wilhelmina Strand    MRN: 77031946    DOB: 08/02/1955
Attending: Dr. Rashid Benali, MD

HPI: 72-year-old woman with a history of hypertension, type 2 diabetes mellitus and permanent atrial fibrillation presents with two days of dysuria and confusion. She is allergic to codeine, which causes vomiting, and reports a latex allergy (contact dermatitis). She takes metformin 500 mg twice daily and apixaban 2.5 mg twice daily. She quit smoking in 1998. No history of stroke, TIA or heart failure.

Vitals: T 38.9 C, pulse of 118, BP was 102/61, RR 22, SpO2 93% on room air. Weight 64 kg, height 158 cm.
Labs: creatinine 141 umol/L, lactate 2.8 mmol/L, glucose 14.2 mmol/L.

Assessment and Plan:
1. Urosepsis - start piperacillin-tazobactam 4.5 g IV every 8 hours.
2. Acute kidney injury - hold metformin.
"""


def test_medical_prose_facts_are_read():
    r = run(MedicalBlockV2(), ED_NOTE, redact_phi=False)
    allergies = {e["value"]: (e.get("metadata") or {}).get("reaction") for e in r["entities"]["allergies"]}
    assert allergies == {"codeine": "vomiting", "latex": "contact dermatitis"}
    dx = [e["value"].lower() for e in r["entities"]["diagnoses"]]
    assert "hypertension" in dx and "permanent atrial fibrillation" in dx
    assert "urosepsis" in dx and "acute kidney injury" in dx
    assert "stroke" not in dx and "heart failure" not in dx  # negated
    meds = {e["value"]: e.get("metadata") or {} for e in r["entities"]["medications"]}
    assert meds["piperacillin-tazobactam"]["dose"] == "4.5 g" and meds["piperacillin-tazobactam"]["route"] == "IV"
    assert value(r, "temperature", "clinical_metrics") == 38.9
    assert value(r, "heart_rate", "clinical_metrics") == 118
    assert r["clinical_metrics"]["blood_pressure"]["systolic"] == 102


def test_medical_calculators_convert_units_and_respect_negation():
    r = run(MedicalBlockV2(), ED_NOTE, redact_phi=False)
    assert value(r, "bmi", "clinical_metrics") == pytest.approx(64 / 1.58 ** 2, abs=0.01)
    egfr = r["clinical_metrics"]["egfr"]
    scr = 141 / 88.42
    expected = 142 * min(scr / 0.7, 1) ** -0.241 * max(scr / 0.7, 1) ** -1.2 * 0.9938 ** 72 * 1.012
    assert egfr["value"] == pytest.approx(expected, abs=0.05)
    assert egfr["inputs"]["gender"] == "female"
    # hypertension 1 + diabetes 1 + age 65-74 1 + female 1; stroke/TIA and
    # heart failure are negated
    assert value(r, "chads2_vasc", "clinical_metrics") == 4
    assert value(r, "wells_score", "clinical_metrics") is None
    assert value(r, "child_pugh", "clinical_metrics") is None


def test_medical_imperial_units_and_abbreviations():
    text = """Clinic note. 61 y/o M, non-smoker, with a prior MI and mild asthma. Paroxysmal AF.
BP 148/90, HR 76. He weighs 210 lbs; height 6'1".
Total cholesterol 6.1 mmol/L, HDL 0.9 mmol/L. Taking ramipril 10 mg daily.
"""
    r = run(MedicalBlockV2(), text)
    kg, m = 210 * 0.45359237, (6 * 12 + 1) * 0.0254
    assert value(r, "bmi", "clinical_metrics") == pytest.approx(kg / m ** 2, abs=0.05)
    # vascular disease (MI) 1, male, 61: "mild" is not MI, "asthma" no item
    assert value(r, "chads2_vasc", "clinical_metrics") == 1
    risk = r["clinical_metrics"]["cardiac_risk"]
    assert risk["inputs"]["cholesterol"] == pytest.approx(6.1 * 38.67, abs=0.01)
    assert risk["inputs"]["smoker"] is False and risk["inputs"]["bp_treated"] is True
    assert 0 < risk["value"] < 100


def test_medical_child_pugh_needs_all_five_parameters():
    text = ("Cirrhosis review. Total bilirubin 3.4 mg/dL, albumin 26 g/L, INR 2.0. "
            "Moderate ascites on ultrasound. Grade 1 hepatic encephalopathy on lactulose.")
    cp = run(MedicalBlockV2(), text)["clinical_metrics"]["child_pugh"]
    assert cp["value"] == 3 + 3 + 2 + 3 + 2 and cp["class"] == "C"
    partial = run(MedicalBlockV2(), "Bilirubin 1.1 mg/dL. Ascites noted.")["clinical_metrics"]["child_pugh"]
    assert partial["value"] is None


def test_medical_wells_scored_only_when_pe_is_assessed():
    text = ("Query PE. 48-year-old man, HR 112, with calf swelling of the left leg. "
            "Recent surgery 2 weeks ago. No hemoptysis. No history of malignancy.")
    wells = run(MedicalBlockV2(), text)["clinical_metrics"]["wells_score"]
    assert wells["value"] == 3.0 + 1.5 + 1.5
    assert "hemoptysis" not in wells["inputs"]["criteria_found"]


def test_medical_provider_and_facility_boundaries():
    text = ("Referred from Saltmarsh Valley Hospital.\nSeen by Dr. Ingrid Falk\nPatient: Coral Mbeki\n"
            "Copied to Tomasz Wrobel, NP")
    r = run(MedicalBlockV2(), text, redact_phi=False)
    providers = [e["value"] for e in r["entities"]["providers"]]
    assert "Ingrid Falk (MD/DO)" in providers and "Tomasz Wrobel (NP)" in providers
    assert not any("Patient" in p for p in providers)
    assert [e["value"] for e in r["entities"]["facilities"]] == ["Saltmarsh Valley Hospital"]


def test_medical_phi_stays_redacted_in_new_outputs():
    text = ED_NOTE + "\nRecheck: pulse was 96 bpm and Wilhelmina Strand was more settled.\n"
    r = run(MedicalBlockV2(), text)
    dumped = json.dumps(r)
    for phi in ("Wilhelmina", "Strand", "77031946", "08/02/1955"):
        assert phi not in dumped, phi
    audit = run(MedicalBlockV2(), "CLINICAL AUDIT\nFindings\n1. Major: Patient Odile Ferrand's chart lacked consent.\n")
    assert all(f["statement"] == "REDACTED" for f in audit["conclusion"]["findings"])
    assert "Ferrand" not in json.dumps(audit)
