"""v2 domain blocks read the same facts whatever the document's layout.

* medical_v2: every labelled clinical list the block declares (allergies,
  diagnoses, medications, procedures, code status) is read when the document
  is one continuous paragraph with its labels mid-paragraph, as well as from
  line-based and sectioned layouts; every metric label it declares is read
  mid-paragraph ("...; HbA1c: 8.1%", "The NIBP was 132/84 mmHg", "The
  Framingham 10-year risk was estimated at 18%"); a medicine named only as an
  allergy is not a medication; PHI redaction still holds;
* the shared reader (app.core.document_facts) that does this: inline
  "Label:" lists, prose periods (partial date ranges, "31-day period",
  calendar years, halves), counts stated as events ("22 flights were
  cancelled", "the airline scheduled 2,150 departures", "3,312 departed on
  time"), strict prose reads of whole labels, the caller's name order, and
  prose blood pressures; the hotel block's occupancy from a prose report
  is computed through the same reader.

Every document is invented for this test (organisations, people, codes and
figures); none is known to the blocks.
"""

import asyncio
import json
import logging

import pytest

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


def values(result, kind):
    return [e["value"] for e in result["entities"][kind]]


def value(result, name, field="metrics"):
    entry = result[field].get(name) or {}
    return entry.get("value")


# ---------------------------------------------------------------------------
# medical_v2: labelled clinical facts in any layout
# ---------------------------------------------------------------------------

#: One patient's facts, written three ways.
_FACTS = {
    "Allergies": "amoxicillin (angioedema), latex and codeine",
    "Admitting Diagnosis": "community-acquired pneumonia (J18.9)",
    "Secondary diagnoses": "chronic kidney disease stage 3 (N18.3), atrial fibrillation (I48.91)",
    "Home medications": "apixaban 5 mg PO BID; levothyroxine 75 mcg PO daily",
    "Procedures performed": "CT chest without contrast; bronchoscopy",
    "Code status": "DNR/DNI",
}

PARAGRAPH = (
    "Ms Henrike Valdal (MRN: 66120457), a 71-year-old woman, presented to Ashgrove Regional Hospital with "
    "fever and productive cough and was admitted for intravenous antibiotics. Known allergies include "
    "amoxicillin (angioedema), latex and codeine. Her code status: DNR/DNI Admitting Diagnosis: "
    "community-acquired pneumonia (J18.9) Secondary diagnoses: chronic kidney disease stage 3 (N18.3), "
    "atrial fibrillation (I48.91). Home medications: apixaban 5 mg PO BID; levothyroxine 75 mcg PO daily. "
    "On admission BP was 104/62 mmHg, pulse 112 and SpO2 89% on room air. Procedures performed: CT chest "
    "without contrast; bronchoscopy. She was discharged home in stable condition on day 6."
)

LINES = "Discharge summary\nPatient: Henrike Valdal   MRN: 66120457\n" + "\n".join(
    f"{label}: {text}" for label, text in _FACTS.items()) + "\nBP 104/62 mmHg, HR 112 bpm, SpO2 89%\n"

SECTIONS = """DISCHARGE SUMMARY
Patient: Henrike Valdal   MRN: 66120457

ALLERGIES:
- amoxicillin (angioedema)
- latex
- codeine

ADMITTING DIAGNOSIS:
- community-acquired pneumonia (J18.9)

SECONDARY DIAGNOSES:
- chronic kidney disease stage 3 (N18.3)
- atrial fibrillation (I48.91)

HOME MEDICATIONS:
- apixaban 5 mg PO BID
- levothyroxine 75 mcg PO daily

PROCEDURES PERFORMED:
- CT chest without contrast
- bronchoscopy

CODE STATUS:
DNR/DNI

VITALS: BP 104/62 mmHg, HR 112 bpm, SpO2 89%
"""

EXPECTED = {
    "allergies": {"amoxicillin", "latex", "codeine"},
    "diagnoses": {"community-acquired pneumonia", "chronic kidney disease stage 3", "atrial fibrillation"},
    "medications": {"apixaban", "levothyroxine"},
    "procedures": {"CT chest without contrast", "bronchoscopy"},
    "code_status": {"DNR/DNI"},
}


@pytest.mark.parametrize("layout", ["paragraph", "lines", "sections"])
def test_every_labelled_clinical_fact_is_read_in_every_layout(layout):
    text = {"paragraph": PARAGRAPH, "lines": LINES, "sections": SECTIONS}[layout]
    r = run(MedicalBlockV2(), text)
    for kind, expected in EXPECTED.items():
        got = set(values(r, kind))
        assert expected <= got, (layout, kind, got)
    # the list stops at its own end: no next label or sentence in a value
    for kind in EXPECTED:
        for v in values(r, kind):
            assert ":" not in v and "." not in v.rstrip(".") and len(v) < 60, (layout, kind, v)
    allergies = {e["value"]: e for e in r["entities"]["allergies"]}
    assert allergies["amoxicillin"]["metadata"]["reaction"] == "angioedema"
    dx = {e["value"]: e["metadata"] for e in r["entities"]["diagnoses"]}
    assert dx["community-acquired pneumonia"]["icd10"] == ["J18.9"]
    assert dx["community-acquired pneumonia"]["rank"] == "admitting"
    assert dx["atrial fibrillation"]["rank"] == "secondary"
    meds = {e["value"]: e["metadata"] for e in r["entities"]["medications"]}
    assert (meds["apixaban"]["dose"], meds["apixaban"]["route"], meds["apixaban"]["frequency"]) == ("5 mg", "PO", "BID")
    assert meds["levothyroxine"]["dose"] == "75 mcg"
    assert value(r, "blood_pressure", "clinical_metrics") == "104/62"
    assert value(r, "oxygen_saturation", "clinical_metrics") == 89.0


def test_a_medicine_named_only_as_an_allergy_is_not_a_medication():
    r = run(MedicalBlockV2(), PARAGRAPH)
    assert "amoxicillin" not in {v.lower() for v in values(r, "medications")}
    # a medicine the patient takes is still read, prose or list
    r = run(MedicalBlockV2(), "Allergies: codeine (nausea). She takes amoxicillin 500 mg PO TID for sinusitis.")
    assert "amoxicillin" in values(r, "medications") and "codeine" not in values(r, "medications")
    r = run(MedicalBlockV2(), "For her seasonal allergies she takes cetirizine 10 mg daily.")
    assert "cetirizine" in values(r, "medications")


def test_paragraph_layout_keeps_phi_redacted():
    r = run(MedicalBlockV2(), PARAGRAPH)
    dumped = json.dumps(r)
    assert "Valdal" not in dumped and "66120457" not in dumped
    assert all(e["context"] == "" for kind in EXPECTED for e in r["entities"][kind])
    unredacted = run(MedicalBlockV2(), PARAGRAPH, redact_phi=False)
    assert any("Known allergies include" in e["context"] for e in unredacted["entities"]["allergies"])


_METRIC_VALUES = {"number": ("41.7", 41.7), "percent": ("37%", 37.0), "pressure": ("132/84 mmHg", "132/84"),
                  "duration": ("5 days", 5.0)}
_MID_PARAGRAPH = (
    "Reviewed on the ward round today and comfortable overnight; {label}: {value} per the chart, otherwise "
    "unremarkable.",
    "Reviewed on the ward round today and comfortable overnight. The {label} was {value} on review.",
    "Reviewed on the ward round today, {label} {value}, no new complaints.",
)


@pytest.mark.parametrize("name,label", [(name, label) for name, spec in MedicalBlockV2.FACT_METRICS.items()
                                        for label in spec["labels"]])
def test_every_declared_metric_label_is_read_mid_paragraph(name, label):
    kind = MedicalBlockV2.FACT_METRICS[name]["kind"]
    raw, expected = _METRIC_VALUES[kind]
    # abbreviations are written in capitals, as notes write them
    written = label.upper() if label.islower() and len(label) <= 3 else label
    for form in _MID_PARAGRAPH:
        r = run(MedicalBlockV2(), form.format(label=written, value=raw))
        assert value(r, name, "clinical_metrics") == expected, (form, written, r["clinical_metrics"].get(name))


def test_stated_scores_in_prose_are_the_documents_not_recomputed():
    text = ("Clinic review. Mr Okonkwo Bram is a 58-year-old man with diabetes. The Framingham 10-year risk was "
            "estimated at 18%. Total cholesterol 5.6 mmol/L, HDL 0.9 mmol/L. Creatinine measured 128 umol/L and "
            "fasting glucose came back at 7.8 mmol/L. The 5-minute Apgar was 9 in the birth record.")
    r = run(MedicalBlockV2(), text)
    risk = r["clinical_metrics"]["cardiac_risk"]
    assert (risk["value"], risk["source"]) == (18.0, "document")
    assert value(r, "creatinine", "clinical_metrics") == 128.0
    assert value(r, "glucose", "clinical_metrics") == 7.8
    assert value(r, "apgar", "clinical_metrics") == 9.0


def test_labelled_items_reads_labels_mid_paragraph():
    text = ("Seen today. Allergies: NKDA Code Status: Full Code Medications: metformin 500 mg BID. "
            "Lisinopril 10 mg daily. The patient was counselled.")
    items = df.labelled_items(text, ["medications"])
    assert [i["value"] for i in items] == ["metformin 500 mg BID", "Lisinopril 10 mg daily"]
    assert [i["value"] for i in df.labelled_items(text, ["allergies"])] == ["NKDA"]
    assert [i["value"] for i in df.labelled_items(text, ["code status"])] == ["Full Code"]
    # an unknown next field still ends the value; a known one is taken whole
    text = "Stable overnight. Allergies: penicillin, sulfa and latex Discharge Plan: home"
    assert [i["value"] for i in df.labelled_items(text, ["allergies"])] == ["penicillin", "sulfa", "latex"]
    text = "Stable. Allergies: latex Admitting Diagnosis: sepsis"
    assert [i["value"] for i in df.labelled_items(text, ["allergies"], ["diagnosis"])] == ["latex"]
    items = df.labelled_items(text, ["diagnosis"], ["allergies"])
    assert [(i["label"], i["value"]) for i in items] == [("Admitting diagnosis", "sepsis")] or \
        [(i["label"], i["value"]) for i in items] == [("Admitting Diagnosis", "sepsis")]


# ---------------------------------------------------------------------------
# the shared reader
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text,days", [
    ("Between 1 January and 31 March 2026 the fleet flew.", 90),
    ("Figures cover 1 to 30 April 2026.", 30),
    ("for the period from 1 March to 31 March 2026", 31),
    ("Activity from March 1 to March 31, 2026 was high.", 31),
    ("between 1 January 2026 and 30 June 2026", 181),
    ("Over the 31-day reporting period it flew.", 31),
    ("during the 28 days of February", 28),
    ("During calendar year 2025 the operator grew.", 365),
    ("Throughout 2024 the airline grew.", 366),
    ("Results for H1 2026 were strong.", 181),
    ("In March 2026, Kestrel flew more hours than last year.", 31),
])
def test_reporting_period_stated_in_prose(text, days):
    period = df.reporting_period(text)
    assert period is not None and period["days"] == days, (text, period)


def test_reporting_period_ignores_numbers_that_are_not_a_period():
    assert df.reporting_period("Rated 1 to 5 by 30 reviewers.") is None
    assert df.reporting_period("The engine was removed 31 days before the audit.") is None


def test_counts_stated_as_events_are_figures():
    figures = {(f["label"], f["value"]) for f in df.extract_figures(
        "Of the 4,410 scheduled flights, 22 were cancelled. The airline scheduled 2,150 departures and "
        "cancelled 31 flights. 3,312 departed on time. 3 were technical cancellations. The aircraft consumed "
        "3,724,000 kg of fuel.")}
    assert {("cancelled", 22.0), ("departures scheduled", 2150.0), ("flights cancelled", 31.0),
            ("departed on time", 3312.0), ("technical cancellations", 3.0), ("fuel consumed", 3724000.0)} <= figures


def test_a_participle_before_or_after_its_noun_names_the_same_figure():
    fig = [{"label": "departures scheduled", "value": 2150.0, "kind": "number", "source": "prose"}]
    assert df.find_metric(fig, ["scheduled departures"], "count", min_score=2) is fig[0]
    other = [{"label": "departures delayed", "value": 9.0, "kind": "number", "source": "prose"}]
    assert df.find_metric(other, ["scheduled departures"], "count", min_score=2) is None


def test_strict_prose_read_takes_the_whole_label_only():
    text = "There were 6 technical cancellations and 4,410 scheduled departures in total."
    assert df.find_near(text, ["cancellations"], "count", strict=True) is None
    assert df.find_near(text, ["scheduled departures"], "count", strict=True)["value"] == 4410.0
    text = "Scheduled departures for April 2026 totalled 4,410."
    assert df.find_near(text, ["scheduled departures"], "count", strict=True)["value"] == 4410.0
    assert df.find_near("The fleet burned 9,920,000 kg of fuel.", ["fleet"], "count", strict=True) is None


def test_find_near_tries_names_in_the_callers_order():
    text = "The fleet flew 5,320 block hours; 5,180 flight hours were logged as airborne time."
    assert df.find_near(text, ["block hours", "flight hours"])["value"] == 5320.0
    assert df.find_near(text, ["flight hours", "block hours"])["value"] == 5180.0
    # a name inside a longer one is still tried after it
    assert df.find_near("Total revenue of 90 and revenue of 40.", ["revenue", "total revenue"])["value"] == 90.0


def test_blood_pressure_stated_in_prose():
    fig = df.find_near("The arterial pressure was 132/84 mmHg on review.", ["arterial pressure"], "pressure")
    assert (fig["value"], fig["systolic"], fig["diastolic"]) == ("132/84", 132, 84)
    labels = {(f["label"], f["value"]) for f in df.extract_figures("Her blood pressure was 128/76 mmHg today.")}
    assert ("blood pressure", "128/76") in labels


def test_hotel_occupancy_from_a_prose_report():
    text = ("Monthly commentary. In February 2026 the Larkspur Harbour Hotel, which has 180 guest rooms, sold "
            "3,780 room nights and earned room revenue of AED 2,457,000.")
    r = run(HotelBlockV2(), text)
    assert value(r, "occupancy_rate") == round(3780 / (180 * 28) * 100, 2)
    assert value(r, "adr") == round(2457000 / 3780, 2)


def test_other_v2_blocks_compute_from_prose_inputs():
    from app.blocks.education_v2 import EducationBlockV2
    from app.blocks.retail_v2 import RetailBlockV2
    r = run(EducationBlockV2(), "Institutional outcomes brief. The fall 2019 entering cohort numbered 2,400 "
                                "first-time students. By August 2025, 1,632 students graduated.")
    entry = r["metrics"]["graduation_rate"]
    assert entry["inputs"] == {"graduated": 1632.0, "started": 2400.0}  # not the cohort's year
    assert entry["value"] == 68.0
    r = run(RetailBlockV2(), "Store trading update for March 2026. The Harbourside store sold 12,400 units against "
                             "15,500 units received from the distribution centre. Customers returned 620 units "
                             "during the month.")
    assert value(r, "sell_through_rate") == 80.0
    assert value(r, "return_rate") == 5.0


def test_a_year_before_a_name_is_not_a_count_of_it():
    assert df.find_near("The fall 2019 entering cohort numbered 2,400.", ["entering cohort"])["value"] == 2400.0
    assert df.find_near("The airline carried 2,019 passengers.", ["passengers"])["value"] == 2019.0
