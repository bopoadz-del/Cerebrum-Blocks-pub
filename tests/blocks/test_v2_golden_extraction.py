"""Golden-batch extraction gaps of the v2 domain blocks, closed at the source.

* ``conclusion`` is declared by all eight blocks and is now always returned:
  ``stated`` says whether the document states one, and a conclusion stated in
  the document's own words ("Decision: ...", a "CONCLUSION" heading, a
  concluding sentence) is read even when no domain rule names it;
* audit conditions carry the passage behind them (emphasis of matter, going
  concern), not just a flag name;
* identifiers cited in running text (a lot, a deviation, a work order, a
  licence, an N-number, a course code), tax registrations in digit groups and
  rate codes are read;
* metrics in abbreviated or table-header form, per-unit values, blood
  pressure and troponin are read, and a cumulative GPA is preferred to a
  term GPA;
* a discharge summary's labelled clinical facts (allergies with reactions,
  coded diagnoses, the medication list, procedures, code status) are read,
  with PHI redaction still on by default.

Every document is invented for this test (organisations, people, codes and
figures); none is known to the blocks.
"""

import asyncio
import json
import logging

import pytest

from app.blocks.aviation_v2 import AviationBlockV2
from app.blocks.education_v2 import EducationBlockV2
from app.blocks.finance_v2 import FinanceBlockV2
from app.blocks.hotel_v2 import HotelBlockV2
from app.blocks.legal_v2 import LegalBlockV2
from app.blocks.medical_v2 import MedicalBlockV2
from app.blocks.pharma_v2 import PharmaBlockV2
from app.blocks.retail_v2 import RetailBlockV2
from app.core import document_facts as df

BLOCKS = {"finance_v2": FinanceBlockV2, "hotel_v2": HotelBlockV2, "retail_v2": RetailBlockV2,
          "legal_v2": LegalBlockV2, "medical_v2": MedicalBlockV2, "pharma_v2": PharmaBlockV2,
          "aviation_v2": AviationBlockV2, "education_v2": EducationBlockV2}


def run(block, text, **params):
    logging.disable(logging.WARNING)
    try:
        out = asyncio.run(block.execute({"text": text}, params))
    finally:
        logging.disable(logging.NOTSET)
    assert out["status"] == "success", out
    return out["result"]


def metric(result, name, field="metrics"):
    entry = result[field].get(name)
    assert entry is not None and entry.get("value") is not None, (name, result[field].get(name))
    return entry


def labels(result):
    return [f["label"] for f in result["key_figures"]]


FINANCE_AUDIT = """INDEPENDENT AUDITOR'S REPORT
To the Shareholders of Calderwood Industries plc

Opinion
We have audited the financial statements of Calderwood Industries plc (the "Company"), which comprise the statement of financial position as at 31 December 2024. In our opinion, the financial statements give a true and fair view of the financial position of the Company as at 31 December 2024.

Emphasis of Matter
We draw attention to Note 18 to the financial statements, which describes the uncertainty related to the outcome of the lawsuit filed against the Company by a former distributor. Our opinion is not modified in respect of this matter.

Material Uncertainty Related to Going Concern
We draw attention to Note 2, which indicates that the Company incurred a net loss of £3.4 million during the year ended 31 December 2024 and, as of that date, the Company's current liabilities exceeded its total assets by £1.1 million. These events or conditions indicate that a material uncertainty exists that may cast significant doubt on the Company's ability to continue as a going concern.

Hartley & Webb LLP, Chartered Accountants, Statutory Auditor
London, 28 March 2025
"""

PHARMA_BATCH = """Batch Manufacturing Record - Summary
Product: Cefuroxime Axetil 250 mg film-coated tablets
The granulation for lot CX-24-0581 was completed on 3 May 2024 and compression was performed on line 2.
Theoretical yield was 180,000 tablets and the actual yield was 176,400 tablets.
A deviation (DEV-2024-0112) was raised for a temperature excursion in the drying oven; impact assessment concluded no effect on product quality.
API lot used: CEF-API-7731 supplied by Nova Synthesis GmbH.
Shelf life: 24 months when stored below 25 °C.
Daily dose: 500 mg per day for 7 days.
"""

AVIATION_TECHLOG = """AIRCRAFT TECHNICAL LOG - MAINTENANCE RELEASE
Operator: Southern Cross Regional Airlines Pty Ltd
Aircraft: ATR 72-600   Registration: VH-FVQ   MSN: 1342
Engine 1 ESN: PCE-ED1234   Engine 2 ESN: PCE-ED1301

Total Time (TT): 18,452.6 hrs     Total Cycles: 21,904
Daily utilisation: 7.4 hrs/day
Fuel burn: 780 kg/hr

Work Order WO-88213: Replaced No. 2 main wheel assembly, P/N 3-1588-3, S/N B21447.
AD 2023-14-07 complied with. Deferred defect MEL 33-41-01 carried forward (cabin reading light row 12).

The aircraft VH-FVQ is considered ready for release to service.
Certifying Engineer: J. Pereira, licence AME-55120
"""

AVIATION_REPORT = """Fleet Reliability Report - Q2 2025

Fleet: 6 x A320-214 (VH-VNA, VH-VNB, VH-VNC, VH-VND, VH-VNE, VH-VNF)

Metric                       Q2 2025     Q1 2025
Dispatch reliability         99.12%      98.87%
OTP (D15)                    84.3%       81.0%
Utilization (hrs/day)        11.2        10.8
Cancellation rate            0.9%        1.4%
MTBUR (hrs)                  6,210       5,880

N512SW returned to service after an engine change on 14 April 2025.
"""

EDUCATION_TRANSCRIPT = """OFFICIAL ACADEMIC TRANSCRIPT
Riverbend State University - Office of the Registrar
Student Name: Priya Natarajan        Student ID: RSU-2019-04417
Program: Bachelor of Science in Computer Science

Fall 2022
Course     Title                               Credits   Grade
CS 301     Data Structures and Algorithms      4         A
MATH 240   Linear Algebra                      3         B+
CS-315     Operating Systems                   4         A-
ENG210     Technical Writing                   3         A

Term GPA: 3.78    Credits Attempted: 14    Credits Earned: 14
Cumulative GPA: 3.65

The student completed CS 499 (Senior Capstone) in Spring 2023 and is in good academic standing.
Degree conferred: Bachelor of Science, 15 May 2023
"""

EDUCATION_ACCRED = """Commission on Higher Education Accreditation
Action Letter - Lakeshore Community College (OPE ID 00412300)

At its meeting of 12 March 2025 the Commission acted to place Lakeshore Community College on Warning.
The institution has not demonstrated compliance with Standard 4 (financial resources).

Key indicators reported by the institution:
- Total enrollment: 8,412 students
- Full-time retention rate: 61%
- Six-year graduation rate: 34.5%
- Student-faculty ratio: 22:1
- Tuition: $185 per credit hour

A monitoring report is due 1 October 2025.
"""

HOTEL_FOLIO = """GUEST FOLIO
Harbourside Grand Hotel, 1 Pier Road, Sydney NSW 2000   ABN 51 824 753 556
Guest: Mr Daniel Okoro     Room: 1412     Confirmation No: HGH-7730215
Arrival: 10 Mar 2025   Departure: 13 Mar 2025   Nights: 3
Rate code: BAR-FLEX   Room rate: $229.00 per night

Date        Description             Amount
10/03/2025  Room charge             229.00
11/03/2025  Room charge             229.00
11/03/2025  Restaurant - dinner      86.40
12/03/2025  Room charge             229.00
12/03/2025  Minibar                  18.00
Total charges                       791.40
GST included                         71.95
Balance due                           0.00
"""

HOTEL_REPORT = """Harbourside Grand Hotel - Monthly Performance Report, March 2025
Prepared for: Meridian Hospitality Group

KPI            Actual     Budget     Last Year
Occupancy      81.4%      78.0%      76.2%
ADR            $214.50    $205.00    $198.30
RevPAR         $174.60    $159.90    $151.10
TRevPAR        $251.20    $240.00    $228.70
GOP Margin     38.2%      36.0%      35.1%

Rooms available: 9,300 room nights. Rooms sold: 7,570.
Room revenue: $1,623,765
F&B revenue: $598,300
Average length of stay was 2.6 nights.
Guest satisfaction score (GSS) stood at 87.5.
"""

MEDICAL_DISCHARGE = """DISCHARGE SUMMARY
St. Columba's Hospital, Department of Cardiology
Patient: Margaret Ellison     MRN: 00845521     DOB: 14/02/1951
Admission Date: 02/03/2025    Discharge Date: 07/03/2025
Attending Physician: Dr. Samuel Achebe

Principal Diagnosis: Acute anterior STEMI (I21.0)
Secondary Diagnoses: Type 2 diabetes mellitus (E11.9); Hypertension (I10)
Allergies: Penicillin (anaphylaxis); Sulfa drugs (rash)
Procedure: Primary PCI with drug-eluting stent to proximal LAD

Vital signs at discharge: BP 128/76 mmHg, HR 72 bpm, SpO2 97% on room air, Temp 36.8 C
Labs: Troponin I peak 42.6 ng/mL; HbA1c 7.9%; LDL 3.4 mmol/L; Creatinine 96 umol/L; eGFR 58 mL/min/1.73m2
Echo: LVEF 40%
Code status: Full code

Discharge Medications:
- Aspirin 100 mg PO daily
- Ticagrelor 90 mg PO twice daily
- Atorvastatin 80 mg PO nightly
- Metoprolol succinate 47.5 mg PO daily

Condition at discharge: stable. Discharged home with follow-up in cardiology clinic in 2 weeks.
"""


# ---------------------------------------------------------------------------
# conclusion: declared, so always returned
# ---------------------------------------------------------------------------

NO_CONCLUSION = """Monthly figures
Revenue: $1,240,500
Units shipped: 8,412
"""

# ``findings``: what the report raises, structured (empty when it raises nothing)
CONCLUSION_KEYS = {"stated", "category", "label", "statement", "source", "flags", "matters", "findings"}


@pytest.mark.parametrize("block_id", sorted(BLOCKS))
def test_conclusion_is_returned_even_when_the_document_states_none(block_id):
    r = run(BLOCKS[block_id](), NO_CONCLUSION)
    assert set(r["conclusion"]) == CONCLUSION_KEYS
    assert r["conclusion"]["stated"] is False
    assert r["conclusion"]["category"] is None and r["conclusion"]["statement"] is None
    assert r["conclusion"]["findings"] == []


STATED_CONCLUSIONS = {
    "hotel_v2": ("""FRANCHISE RENEWAL REVIEW - Harbourside Grand Hotel
Review date: 4 February 2026
Guest satisfaction score: 86.1
Decision: Franchise renewal approved subject to completion of the lobby refurbishment by 30 June 2026.
""", "conditional", "lobby refurbishment"),
    "retail_v2": ("""SUPPLIER ONBOARDING REVIEW
Supplier: Kestrel Home Textiles Ltd
Factory audit score: 64%
Recommendation: Do not approve the supplier until the open factory audit findings are closed.
""", "unfavourable", "Do not approve the supplier"),
    "legal_v2": ("""MEMORANDUM OF ADVICE
Re: Restrictive covenants in the employment contract of a regional sales manager

CONCLUSION
Having regard to the 24-month duration and the national geographic scope, the non-compete covenant is in our view unenforceable. The non-solicitation covenant is likely to be upheld.
""", "unfavourable", "non-compete covenant"),
    "pharma_v2": ("""STABILITY SUMMARY REPORT
Product: Lisinopril Tablets 20 mg
Storage condition: 25 °C / 60% RH, 24 months
Assay at 24 months: 98.1%

Conclusion: The long-term data support a shelf life of 24 months when stored below 25 °C.
""", "stated", "support a shelf life of 24 months"),
    "aviation_v2": ("""BIRD STRIKE INSPECTION REPORT
Aircraft: A320-214   Registration: G-EZWK
Inspection performed per AMM 05-51-14 following a reported strike on approach.
Outcome: No damage found on the radome, engine 1 fan or wing leading edges; aircraft serviceable.
""", "favourable", "aircraft serviceable"),
    "education_v2": ("""PROGRAMME REVIEW PANEL REPORT
Programme: MSc Data Science
Student-faculty ratio: 18:1

Decision
The panel recommends approval of the programme subject to the conditions below, for a period of two years.
""", "conditional", "recommends approval"),
}


@pytest.mark.parametrize("block_id", sorted(STATED_CONCLUSIONS))
def test_a_conclusion_in_the_documents_own_words_is_read(block_id):
    text, category, fragment = STATED_CONCLUSIONS[block_id]
    r = run(BLOCKS[block_id](), text)
    c = r["conclusion"]
    assert c["stated"] is True and c["source"] == "labelled", c
    assert c["category"] == category, c
    assert fragment in c["statement"], c


def test_domain_wording_still_wins_and_is_marked_stated():
    r = run(AviationBlockV2(), AVIATION_TECHLOG)
    assert r["conclusion"]["category"] == "released_to_service"
    assert r["conclusion"]["stated"] is True
    matter = r["conclusion"]["matters"][0]
    assert matter["flag"] == "deferred_defect" and "MEL 33-41-01" in matter["statement"]


def test_classify_conclusion_polarity_reads_negation_first():
    rules = ()
    assert df.classify_conclusion("Result: not approved pending CAPA closure.", rules)["category"] == "unfavourable"
    assert df.classify_conclusion("Overall result: PASS", rules)["category"] == "favourable"
    # a reading in a "Result:" line is not a conclusion
    assert df.classify_conclusion("Result: 99.4%", rules)["stated"] is False
    assert df.classify_conclusion("", rules)["stated"] is False


# ---------------------------------------------------------------------------
# finance: audit conditions with their passages; auditor; dates are not figures
# ---------------------------------------------------------------------------

def test_audit_report_flags_carry_the_matter_they_describe():
    r = run(FinanceBlockV2(), FINANCE_AUDIT)
    c = r["conclusion"]
    assert c["category"] == "unmodified" and c["stated"] is True
    assert set(c["flags"]) == {"going_concern", "emphasis_of_matter"}
    matters = {m["flag"]: m for m in c["matters"]}
    eom = matters["emphasis_of_matter"]
    assert eom["heading"] == "Emphasis of Matter"
    assert "Note 18" in eom["statement"]
    assert eom["subject"].startswith("the uncertainty related to the outcome of the lawsuit")
    gc = matters["going_concern"]
    assert "£3.4 million" in gc["subject"] and "exceeded its total assets by £1.1 million" in gc["subject"]


def test_emphasis_of_matter_is_read_from_its_standard_sentence_without_a_heading():
    text = ("INDEPENDENT AUDITOR'S REPORT\nIn our opinion, the financial statements give a true and fair view of "
            "the financial position of Brackwater Mills Ltd as at 30 June 2025.\nWe draw attention to Note 9, "
            "which describes the effects of a fire at the Leeds warehouse. Our opinion is not modified in "
            "respect of this matter.")
    r = run(FinanceBlockV2(), text)
    assert "emphasis_of_matter" in r["conclusion"]["flags"]
    assert r["conclusion"]["category"] == "unmodified"


def test_auditor_signature_with_qualifications_is_the_auditor():
    r = run(FinanceBlockV2(), FINANCE_AUDIT)
    roles = {p["name"]: p["role"] for p in r["parties"]}
    assert roles["Hartley & Webb LLP"] == "auditor"


def test_a_day_of_the_month_is_not_a_figure():
    r = run(FinanceBlockV2(), FINANCE_AUDIT)
    assert 31.0 not in [f["value"] for f in r["key_figures"]]
    accred = run(EducationBlockV2(), EDUCATION_ACCRED)
    assert "meeting" not in labels(accred)


def test_finance_entities_are_codes_not_capitalised_words():
    stmt = """Calderwood Industries plc
Operating profit (EBIT)  2,114
Basic EPS (pence)        (6.8)
The Company's ISIN is GB00B03MLX29 and its LEI is 213800D1EI4B9WTWWD28. It trades as LSE: CDW.
"""
    r = run(FinanceBlockV2(), stmt)
    assert [e["value"] for e in r["entities"]["isins"]] == ["GB00B03MLX29"]  # not a slice of the LEI
    assert [e["value"] for e in r["entities"]["tickers"]] == ["CDW"]  # not EBIT, EPS, LEI


# ---------------------------------------------------------------------------
# identifiers in running text
# ---------------------------------------------------------------------------

def test_pharma_batch_record_codes_in_prose():
    r = run(PharmaBlockV2(), PHARMA_BATCH)
    ids = r["identifiers"]
    assert ids["batch_number"] == ["CX-24-0581"]
    assert ids["deviation_number"] == ["DEV-2024-0112"]
    assert "CEF-API-7731" in ids["lot_number"]
    assert metric(r, "batch_yield")["value"] == 98.0
    assert "actual yield" in labels(r)


def test_aviation_codes_in_prose_and_us_marks():
    log = run(AviationBlockV2(), AVIATION_TECHLOG)["identifiers"]
    assert log["work_order_number"] == ["WO-88213"]
    assert log["licence_number"] == ["AME-55120"]
    assert log["mel_item"] == ["33-41-01"]
    report = run(AviationBlockV2(), AVIATION_REPORT)["identifiers"]
    assert "N512SW" in report["aircraft_registration"]
    assert "VH-VNF" in report["aircraft_registration"]


def test_n_number_validation():
    assert df.n_number_ok("N512SW") and df.n_number_ok("N9375G") and df.n_number_ok("N12345")
    assert not df.n_number_ok("N2")       # too short to be a mark
    assert not df.n_number_ok("N0123")    # no leading zero
    assert not df.n_number_ok("N123456")  # more than five characters
    assert not df.n_number_ok("N12IO")    # no I or O


def test_course_codes_cited_in_prose_join_the_family_the_table_lists():
    r = run(EducationBlockV2(), EDUCATION_TRANSCRIPT)
    assert r["identifiers"]["course_code"] == ["CS 301", "MATH 240", "CS-315", "ENG210", "CS 499"]
    assert df.extend_code_family("See also CS 1010 and BIO 210.", ["CS 301"]) == ["CS 301"]


def test_hotel_folio_registration_and_rate_code():
    r = run(HotelBlockV2(), HOTEL_FOLIO)
    assert r["identifiers"]["abn"] == ["51 824 753 556"]
    assert r["identifiers"]["rate_code"] == ["BAR-FLEX"]
    assert "ABN" not in labels(r) and "Room" not in labels(r)  # codes, not quantities
    adr = metric(r, "adr")
    assert adr["value"] == 229.0 and adr["per"] == "night"


def test_prose_identifier_reader_rejects_quantities_and_year_spans():
    ids = df.extract_identifiers("The batch 250000 tablets were packed. Policy 2024-25 renewals rose. "
                                 "Lot 7 was sampled. Ticket INC-40921 was closed.")
    assert ids == {"ticket_number": ["INC-40921"]}


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------

def test_cumulative_gpa_is_the_records_gpa():
    r = run(EducationBlockV2(), EDUCATION_TRANSCRIPT)
    gpa = metric(r, "gpa")
    assert gpa["value"] == 3.65 and gpa["label"] == "Cumulative GPA"
    # a record that states only a term GPA still answers with it
    term_only = run(EducationBlockV2(), "Student ID: RSU-2020-11873\nTerm GPA: 3.41\nCredits Earned: 15")
    assert metric(term_only, "gpa")["value"] == 3.41


def test_metric_names_in_table_headers_prefer_the_summary_row():
    text = """Quarterly rooms summary
Month       Occ. %     Avg. Daily Rate    RevPAR
January     72.4       $188.10            $136.18
February    75.9       $192.40            $146.03
March       81.0       $205.75            $166.66
Q1 total    76.5       $195.60            $149.63
"""
    r = run(HotelBlockV2(), text)
    assert metric(r, "adr")["value"] == 195.6
    assert metric(r, "occupancy_rate")["value"] == 76.5
    assert metric(r, "revpar")["value"] == 149.63


def test_hotel_report_abbreviated_kpis_and_named_score():
    r = run(HotelBlockV2(), HOTEL_REPORT)
    assert metric(r, "adr")["value"] == 214.5
    assert metric(r, "gop_margin")["value"] == 38.2
    assert metric(r, "guest_satisfaction")["value"] == 87.5
    assert "March" not in labels(r)  # "March 2025" is the period


def test_per_unit_values_are_read_with_their_unit():
    figures = {f["label"]: f for f in df.extract_figures(
        "Tuition: $185 per credit hour\nRoom rate: $229/night\nDaily utilisation: 7.4 hrs/day\n"
        "Glucose: 5.6 mmol/L")}
    assert figures["Tuition"]["per"] == "credit hour"
    assert figures["Room rate"]["value"] == 229.0 and figures["Room rate"]["per"] == "night"
    assert figures["Daily utilisation"]["per"] == "day"
    assert "per" not in figures["Glucose"]  # a concentration, not a rate


def test_aviation_utilisation_per_day_and_tables():
    r = run(AviationBlockV2(), AVIATION_TECHLOG)
    assert metric(r, "utilization_rate")["value"] == 7.4
    assert metric(r, "total_time")["value"] == 18452.6
    report = run(AviationBlockV2(), AVIATION_REPORT)
    assert metric(report, "dispatch_reliability")["value"] == 99.12
    assert metric(report, "on_time_performance")["value"] == 84.3


# ---------------------------------------------------------------------------
# medical: labelled clinical facts, PHI still redacted
# ---------------------------------------------------------------------------

def _entities(r, kind):
    return {e["value"]: e.get("metadata") or {} for e in r["entities"][kind]}


def test_discharge_summary_labelled_clinical_facts():
    r = run(MedicalBlockV2(), MEDICAL_DISCHARGE)
    allergies = _entities(r, "allergies")
    assert allergies["Penicillin"]["reaction"] == "anaphylaxis"
    assert allergies["Sulfa drugs"]["reaction"] == "rash"
    dx = _entities(r, "diagnoses")
    assert dx["Acute anterior STEMI"]["icd10"] == ["I21.0"] and dx["Acute anterior STEMI"]["rank"] == "principal"
    assert dx["Hypertension"]["icd10"] == ["I10"] and dx["Hypertension"]["rank"] == "secondary"
    meds = _entities(r, "medications")
    assert meds["Ticagrelor"] == {**meds["Ticagrelor"], "dose": "90 mg", "route": "PO", "frequency": "twice daily"}
    assert meds["Metoprolol succinate"]["dose"] == "47.5 mg"
    assert list(_entities(r, "procedures"))[0] == "Primary PCI with drug-eluting stent to proximal LAD"
    assert list(_entities(r, "code_status")) == ["Full code"]
    assert "I10" in r["identifiers"]["icd10"]


def test_discharge_summary_vitals_and_labs():
    r = run(MedicalBlockV2(), MEDICAL_DISCHARGE)
    bp = metric(r, "blood_pressure", "clinical_metrics")
    assert (bp["value"], bp["systolic"], bp["diastolic"], bp["unit"]) == ("128/76", 128, 76, "mmHg")
    assert metric(r, "troponin", "clinical_metrics")["value"] == 42.6
    assert metric(r, "temperature", "clinical_metrics")["value"] == 36.8
    assert metric(r, "ldl_cholesterol", "clinical_metrics")["value"] == 3.4


def test_phi_stays_redacted_by_default():
    r = run(MedicalBlockV2(), MEDICAL_DISCHARGE)
    dumped = json.dumps(r)
    for phi in ("Margaret Ellison", "00845521", "14/02/1951"):
        assert phi not in dumped, phi
    c = r["conclusion"]
    assert c["category"] == "discharged_home" and c["statement"] == "REDACTED"
    assert all(m["statement"] == "REDACTED" for m in c["matters"])
    unredacted = run(MedicalBlockV2(), MEDICAL_DISCHARGE, redact_phi=False)
    assert "follow-up in cardiology clinic" in unredacted["conclusion"]["statement"]


def test_labelled_items_reader():
    items = df.labelled_items("ALLERGIES:\n- Latex (urticaria)\n- Codeine\n\nPlan: review", ["allergies"])
    assert [(i["value"], i["details"]) for i in items] == [("Latex", ["urticaria"]), ("Codeine", [])]
    assert df.labelled_items("Home medications: none", ["medications"])[0]["value"] == "none"
