"""The v2 domain blocks read what ordinary documents of their domain state.

Every document below is invented for this test (entities, people, codes and
figures), and the layouts vary on purpose: label/value lines, pipe tables,
space-aligned tables, prose, multi-line captions and signature blocks. The
blocks know none of these documents; each expectation is a value the
document itself states (or one computed from figures it states).
"""

import asyncio
import importlib.util
import json
import logging
import sys
from pathlib import Path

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

ROOT = Path(__file__).resolve().parents[2]
V2 = ("finance_v2", "hotel_v2", "retail_v2", "legal_v2", "medical_v2", "pharma_v2", "aviation_v2",
      "education_v2")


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
    return entry["value"]


def party(result, fragment):
    hits = [p for p in result["parties"] if fragment.lower() in p["name"].lower()]
    assert hits, (fragment, [p["name"] for p in result["parties"]])
    return hits[0]


# ---------------------------------------------------------------------------
# finance
# ---------------------------------------------------------------------------

UK_AUDIT = """INDEPENDENT AUDITOR'S REPORT
To the Members of Brackenridge Marine Supplies Limited

Qualified Opinion
We have audited the financial statements of Brackenridge Marine Supplies Limited (the "Company") for the year ended 30 June 2025.
In our opinion, except for the possible effects of the matter described in the Basis for Qualified Opinion section of our report, the accompanying financial statements give a true and fair view of the financial position of the Company as at 30 June 2025.

Basis for Qualified Opinion
The Company's inventories are carried in the statement of financial position at GBP 3,412,000. We were unable to observe the counting of physical inventories.

Material Uncertainty Related to Going Concern
We draw attention to Note 2, which indicates that the Company incurred a net loss of GBP 1.84 million during the year. These events indicate that a material uncertainty exists that may cast significant doubt on the Company's ability to continue as a going concern.

Summary of results (GBP '000)
Revenue                    18,604      21,330
Gross profit                4,915       6,120
Total assets               26,770      27,904
Total liabilities          19,215      18,402

Holloway Fenwick LLP
Chartered Accountants and Statutory Auditor
Company registration number 04417729
"""

US_10K = """REPORT OF INDEPENDENT REGISTERED PUBLIC ACCOUNTING FIRM

To the Stockholders and Board of Directors of Quillfeather Analytics, Inc.

Opinion on the Financial Statements
We have audited the accompanying consolidated balance sheets of Quillfeather Analytics, Inc. and subsidiaries (the "Company") as of December 31, 2025 and 2024. In our opinion, the consolidated financial statements present fairly, in all material respects, the financial position of the Company as of December 31, 2025, in conformity with accounting principles generally accepted in the United States of America.

Critical Audit Matters
Revenue recognition for multi-element arrangements, as described in Note 3.

/s/ Draycott & Mbeki LLP
We have served as the Company's auditor since 2019.

Common stock listed on NYSE: QFA   CUSIP 71943K106   ISIN US71943K1086 (also seen misprinted as US71943K1087)

CONSOLIDATED STATEMENTS OF OPERATIONS
(in millions, except per share data)

| Line item                     | 2025     | 2024     |
|-------------------------------|----------|----------|
| Total revenues                | $1,284.6 | $1,107.2 |
| Gross profit                  | 702.3    | 588.9    |
| Operating income              | 214.8    | 160.4    |
| Net income                    | 158.1    | 119.7    |
| Diluted earnings per share    | $2.41    | $1.83    |

Selected balance sheet data: total current assets were $903.5 million and total current liabilities were $412.0 million at year end. Stockholders' equity stood at $1.62 billion.
Operating margin improved to 16.7% from 14.5%.
"""

TRADE_CONFIRM = """TRADE CONFIRMATION - FIXED RATE NOTE PURCHASE
Trade Date: 02 December 2026
Settlement Date: 04 December 2026
Party A: Ostrava Meridian Bank AG (LEI 9845007QWLRT3MZBK615)
Party B: Calder Reach Pension Trust
Security: 4.125% Senior Notes due 2031
ISIN: XS2388176401
Notional Amount: EUR 25,000,000
Coupon: 4.125%
Settlement account IBAN GB29QWER60161331926819, SWIFT/BIC: QWERGB2L
"""


def test_uk_qualified_audit_report_with_going_concern():
    r = run(FinanceBlockV2(), UK_AUDIT)
    assert r["document_type"] == "audit_report"
    assert r["conclusion"]["category"] == "qualified"
    assert "except for the possible effects" in r["conclusion"]["statement"]
    assert "going_concern" in r["conclusion"]["flags"]
    # GBP '000 table: the document's scale is applied
    assert r["financials"]["revenue"] == 18_604_000
    assert r["financials"]["total_assets"] == 26_770_000
    assert r["financials"]["total_liabilities"] == 19_215_000
    # "a net loss of GBP 1.84 million" is a negative net income
    assert r["financials"]["net_income"] == -1_840_000
    assert metric(r, "gross_profit") == 4_915_000
    assert metric(r, "gross_margin") == pytest.approx(26.42, abs=0.01)
    assert r["metrics"]["gross_margin"]["source"] == "computed_from_document"
    assert r["identifiers"]["company_registration_number"] == ["04417729"]
    assert party(r, "Holloway Fenwick")["role"] == "statutory auditor"
    assert party(r, "Brackenridge Marine Supplies")["name"] == "Brackenridge Marine Supplies Limited"


def test_us_unmodified_opinion_pipe_table_and_prose():
    r = run(FinanceBlockV2(), US_10K)
    assert r["conclusion"]["category"] == "unmodified"
    assert r["conclusion"]["flags"] == ["key_audit_matters"]
    assert r["financials"]["revenue"] == pytest.approx(1_284_600_000)
    assert r["financials"]["net_income"] == pytest.approx(158_100_000)
    assert r["financials"]["equity"] == pytest.approx(1_620_000_000)
    assert metric(r, "earnings_per_share") == 2.41  # per-share data is not scaled
    assert metric(r, "operating_income") == pytest.approx(214_800_000)
    assert metric(r, "operating_margin") == 16.7
    assert metric(r, "current_ratio") == pytest.approx(903.5 / 412.0, abs=0.001)
    assert r["identifiers"]["isin"] == ["US71943K1086"]  # the misprint fails its check digit
    assert r["identifiers"]["cusip"] == ["71943K106"]
    assert r["identifiers"]["ticker"] == ["QFA"]
    assert party(r, "Quillfeather")["role"] == "stockholders"
    party(r, "Draycott & Mbeki LLP")


def test_trade_confirmation_identifiers_and_parties():
    r = run(FinanceBlockV2(), TRADE_CONFIRM)
    assert r["identifiers"]["isin"] == ["XS2388176401"]
    assert r["identifiers"]["lei"] == ["9845007QWLRT3MZBK615"]
    assert r["identifiers"]["iban"] == ["GB29QWER60161331926819"]
    assert r["identifiers"]["bic"] == ["QWERGB2L"]
    assert metric(r, "notional_amount") == 25_000_000
    assert r["metrics"]["notional_amount"]["currency"] == "EUR"
    assert metric(r, "interest_rate") == 4.125
    assert party(r, "Ostrava Meridian Bank")["role"] == "party a"
    assert party(r, "Calder Reach Pension Trust")["role"] == "party b"
    # no opinion is stated, none is invented (the declared field is still there)
    assert r["conclusion"]["stated"] is False
    assert r["conclusion"]["category"] is None and r["conclusion"]["statement"] is None


@pytest.mark.parametrize("wording, category", [
    ("Because of the significance of the matter described, we do not express an opinion on the financial "
     "statements.", "disclaimer"),
    ("In our opinion, because of the significance of the matter discussed, the financial statements do not "
     "present fairly the financial position of Tamberlin Corp.", "adverse"),
    ("In our opinion, the financial statements give a true and fair view of the state of affairs of the "
     "group as at 31 March 2026.", "unmodified"),
])
def test_standard_audit_opinion_wording_is_classified(wording, category):
    r = run(FinanceBlockV2(), "INDEPENDENT AUDITOR'S REPORT\n" + wording)
    assert r["conclusion"]["category"] == category


def test_boilerplate_going_concern_wording_is_not_a_going_concern_flag():
    text = ("INDEPENDENT AUDITOR'S REPORT\nIn our opinion, the financial statements present fairly, in all "
            "material respects, the financial position of Penrose Tiles Ltd.\nAs part of an audit we conclude "
            "on whether a material uncertainty exists related to events or conditions that may cast "
            "significant doubt on the Company's ability to continue as a going concern.")
    r = run(FinanceBlockV2(), text)
    assert r["conclusion"]["category"] == "unmodified"
    assert "going_concern" not in r["conclusion"]["flags"]


# ---------------------------------------------------------------------------
# pharma
# ---------------------------------------------------------------------------

COA = """CERTIFICATE OF ANALYSIS

Product Name: Velmorizine Hydrochloride Tablets 25 mg
NDC 61523-418-30
Batch No.: VZ25-0917
Manufacturing Date: 14 March 2026        Expiry Date: 13 March 2028
Manufactured by: Corvane Pharmaceuticals Ltd, Unit 7 Larkfield Estate
Batch size: 240,000 tablets

Test                     Specification            Result
Description              White round tablet       Conforms
Assay (HPLC)             95.0 - 105.0 %           99.2 %
Total impurities         NMT 1.0 %                0.34 %
Dissolution (Q=80%)      NLT 80% in 30 min        93 %
Water (KF)               NMT 3.0 %                1.8 %
Content uniformity (AV)  NMT 15.0                 4.1

Theoretical yield: 240,000 tablets
Actual yield: 231,360 tablets

Conclusion: The batch complies with the specifications and is approved for release.
Released by: Dr. Ingrid Solheim, Qualified Person
"""

EIR = """ESTABLISHMENT INSPECTION REPORT - SUMMARY
Firm: Wexcombe Sterile Fill LLC
FEI Number: 3009917264
Products covered: Ondravex Injection (NDA 214877), generic Pelacotide (ANDA 207551)
Inspection dates: 8-12 September 2026
Investigator: Ramona Quist

At the close of the inspection a Form FDA 483 listing three inspectional observations was issued to the firm's Site Director.
Observation 2 is a repeat observation concerning environmental monitoring excursions.
The firm reported an overall process yield of 88.5% for the three batches reviewed.
Based on the findings, the inspection was classified as Voluntary Action Indicated (VAI).
"""

OOS = """LABORATORY INVESTIGATION - BATCH QX-4471
| Parameter        | Specification    | Result   |
|------------------|------------------|----------|
| Assay            | 95.0 - 105.0 %   | 91.4 %   |
| Total impurities | NMT 0.5 %        | 0.61 %   |
The batch does not conform to the release specification and has been rejected.
Approved by: Lukas Brandvold
"""


def test_certificate_of_analysis_space_aligned_table():
    r = run(PharmaBlockV2(), COA)
    # the Result column is read, not the Specification column
    assert metric(r, "assay_purity") == 99.2
    assert metric(r, "impurity_profile") == 0.34
    assert metric(r, "dissolution_rate") == 93
    assert metric(r, "water_content") == 1.8
    assert metric(r, "content_uniformity") == 4.1
    assert metric(r, "batch_yield") == pytest.approx(96.4)
    assert r["metrics"]["batch_yield"]["source"] == "computed_from_document"
    assert r["metrics"]["batch_yield"]["inputs"] == {"theoretical_yield": 240000, "actual_yield": 231360}
    assert r["identifiers"]["ndc"] == ["61523-418-30"]
    assert r["identifiers"]["batch_number"] == ["VZ25-0917"]
    assert party(r, "Corvane Pharmaceuticals")["role"] == "manufactured by"
    assert party(r, "Ingrid Solheim")["role"] == "released by"
    assert r["conclusion"]["category"] == "conforms"
    dates = {f["label"]: f["value"] for f in r["key_figures"] if f["kind"] == "date"}
    assert dates == {"Manufacturing Date": "2026-03-14", "Expiry Date": "2028-03-13"}


def test_inspection_report_prose():
    r = run(PharmaBlockV2(), EIR)
    assert r["conclusion"]["category"] == "voluntary_action_indicated"
    assert "repeat_observation" in r["conclusion"]["flags"]
    assert r["identifiers"]["fei_number"] == ["3009917264"]
    assert r["identifiers"]["application_number"] == ["NDA 214877", "ANDA 207551"]
    assert metric(r, "batch_yield") == 88.5
    assert party(r, "Wexcombe Sterile Fill LLC")["role"] == "firm"
    assert party(r, "Ramona Quist")["role"] == "investigator"


def test_out_of_specification_result_is_not_read_as_conforming():
    r = run(PharmaBlockV2(), OOS)
    assert r["conclusion"]["category"] == "does_not_conform"
    assert metric(r, "assay_purity") == 91.4
    assert metric(r, "impurity_profile") == 0.61


# ---------------------------------------------------------------------------
# aviation
# ---------------------------------------------------------------------------

CRS = """CERTIFICATE OF RELEASE TO SERVICE / WORK ORDER SUMMARY

Operator: Halcyon Regional Airways
Aircraft Type: ATR 72-600        Registration: EI-HRQ        MSN 1487
Work Order No. WO-26-3381
Maintenance Organisation: Brightwater Aero Engineering Ltd (EASA Part-145 approval IE.145.0219)

Airframe total time: 21,644 FH      Total cycles: 24,910
Engine 1  ESN PCE-ED0731   Time since overhaul: 4,312 hours
P/N 3072986-01 replaced, S/N AX2299 fitted.
AD 2024-0187 complied with.

Fleet reliability (last 30 days)
| KPI                            | Target | Actual |
|--------------------------------|--------|--------|
| Technical dispatch reliability | 99.0%  | 98.6%  |
| On-time performance            | 85%    | 88.2%  |
| Fuel burn (kg/h)               | 750    | 732    |

Certifying staff: Mairead Kinsella, B1 licence IE.66.48812
Certifies that the work specified, except as otherwise specified, was carried out in accordance with Part-145 and in respect to that work the aircraft is considered ready for release to service.
"""

OPS_AUDIT = """Quality Audit Report QA-2026-118 - Line Station Audit
Auditee: Corbel Air Cargo Inc., registration N417QX operations

During the audit one Level 2 finding was raised concerning tool calibration records. No Level 1 findings were identified.
For the quarter, scheduled flights totalled 2,300 while 2,231 flights departed on time. Passenger load factor reached 84.6%.
Lead Auditor: Benedek Harsanyi
"""


def test_release_to_service_certificate():
    r = run(AviationBlockV2(), CRS)
    assert r["conclusion"]["category"] == "released_to_service"
    assert r["identifiers"]["aircraft_registration"] == ["EI-HRQ"]
    assert r["identifiers"]["msn"] == ["1487"]
    assert r["identifiers"]["esn"] == ["PCE-ED0731"]
    assert r["identifiers"]["part_number"] == ["3072986-01"]
    assert r["identifiers"]["airworthiness_directive"] == ["2024-0187"]
    assert "IE.145.0219" in r["identifiers"]["approval_reference"]
    assert r["identifiers"]["work_order_number"] == ["WO-26-3381"]
    assert metric(r, "dispatch_reliability") == 98.6  # the Actual column, not the Target
    assert metric(r, "on_time_performance") == 88.2
    assert metric(r, "total_time") == 21644
    assert metric(r, "total_cycles") == 24910
    assert metric(r, "time_since_overhaul") == 4312
    assert party(r, "Halcyon Regional Airways")["role"] == "operator"
    assert party(r, "Brightwater Aero Engineering")["role"] == "maintenance organisation"
    assert party(r, "Mairead Kinsella")["role"] == "certifying staff"
    assert not any(f["label"].startswith("Aircraft Type") for f in r["key_figures"])  # a model, not a quantity


def test_audit_report_findings_and_prose_figures():
    r = run(AviationBlockV2(), OPS_AUDIT)
    assert r["conclusion"]["category"] == "level_2_finding"  # "No Level 1 findings" is not a level 1 finding
    assert metric(r, "payload_utilization") == 84.6
    assert r["identifiers"]["aircraft_registration"] == ["N417QX"]
    assert party(r, "Benedek Harsanyi")["role"] == "lead auditor"
    party(r, "Corbel Air Cargo Inc.")


# ---------------------------------------------------------------------------
# education
# ---------------------------------------------------------------------------

TRANSCRIPT = """OFFICIAL ACADEMIC TRANSCRIPT
Institution: Thornbury Lakes University
Student Name: Aditya Vellanki          Student ID: TLU-2209481
Program: BSc Environmental Engineering    CIP Code: 14.1401
Transcript No. TR-88213

Fall 2025
Course      Title                          Credits   Grade
ENVE 301    Hydrology                       3.0       A-
ENVE 315    Water Treatment Design          4.0       B+
MATH 342    Numerical Methods               3.0       A

Credits attempted: 112      Credits earned: 106
Cumulative GPA: 3.47
The student is in good academic standing and was named to the Dean's List for Fall 2025.
"""

ACCREDITATION = """Dear President Okafor-Lind,

At its meeting on 19 June 2026 the Commission on Collegiate Standards acted to continue Fernhill College on Probation for failure to demonstrate compliance with the standard on financial resources.
The institution reported a total enrollment of 3,412 students and 201 full-time faculty. Its six-year graduation rate was 58% and the first-year retention rate stood at 71.5%.
A monitoring report is due by 1 March 2027. OPE ID 00488211.
Sincerely,
Dr. Henrietta Vasquez-Moll, President of the Commission
"""


def test_transcript_layout():
    r = run(EducationBlockV2(), TRANSCRIPT)
    assert metric(r, "gpa") == 3.47
    assert metric(r, "completion_rate") == pytest.approx(106 / 112 * 100, abs=0.01)
    assert r["identifiers"]["student_id"] == ["TLU-2209481"]
    assert r["identifiers"]["course_code"] == ["ENVE 301", "ENVE 315", "MATH 342"]
    assert r["identifiers"]["cip_code"] == ["14.1401"]
    assert r["conclusion"]["category"] == "good_standing"
    assert party(r, "Thornbury Lakes University")["role"] == "institution"
    assert party(r, "Aditya Vellanki")["name"] == "Aditya Vellanki"


def test_accreditation_action_letter():
    r = run(EducationBlockV2(), ACCREDITATION)
    assert r["conclusion"]["category"] == "probation"
    assert "monitoring_report" in r["conclusion"]["flags"]
    assert metric(r, "graduation_rate") == 58
    assert metric(r, "retention_rate") == 71.5
    assert metric(r, "total_enrollment") == 3412
    assert metric(r, "student_faculty_ratio") == pytest.approx(3412 / 201, abs=0.01)
    assert r["identifiers"]["ope_id"] == ["00488211"]


# ---------------------------------------------------------------------------
# retail
# ---------------------------------------------------------------------------

STORE_REPORT = """WEEKLY STORE PERFORMANCE - Store No. 0417 (Marlow Gate)
Retailer: Penhallow & Finch Stores Ltd
Week ending 8 November 2026        Currency: GBP

Net sales: £184,220
Cost of sales: £109,610
Footfall: 21,480    Transactions: 4,512
Units sold: 9,870   Units received: 12,400
Average transaction value £40.83
Like-for-like sales growth: +3.6%

Shrink for the period was 1.4% against a 1.0% target.
Top line: SKU 88-1034-BLU sold 412 units; barcode EAN 4006381333931 relabelled.
Supplier: Garrow Textiles GmbH   PO No. PO-55817
Stock audit result: Pass
"""

INVOICE = """INVOICE
Invoice Number: INV-77310
Order Number: SO-2026-55190

Bill To:
Tallis & Crane Home Goods Inc.

| SKU          | Description            | Qty | Unit Price | Amount    |
|--------------|------------------------|-----|------------|-----------|
| TC-LMP-0042  | Brass floor lamp       | 12  | $86.00     | $1,032.00 |
| TC-RUG-0918  | Wool runner 80x240     | 5   | $142.50    | $712.50   |

Subtotal: $1,744.50
Sales tax (8.25%): $143.92
Total due: $1,888.42

Your order has been shipped via ground freight. Tracking number 1Z84V9E30392058816.
"""


def test_store_kpi_report():
    r = run(RetailBlockV2(), STORE_REPORT)
    assert metric(r, "aov") == 40.83
    assert metric(r, "shrinkage") == 1.4
    assert metric(r, "like_for_like_growth") == 3.6
    assert metric(r, "conversion_rate") == pytest.approx(4512 / 21480 * 100, abs=0.01)
    assert metric(r, "sell_through_rate") == pytest.approx(9870 / 12400 * 100, abs=0.01)
    assert r["financials"]["total_revenue"]["value"] == 184_220
    assert r["financials"]["total_revenue"]["currency"] == "GBP"
    assert r["financials"]["cogs"]["value"] == 109_610
    assert r["identifiers"]["gtin"] == ["4006381333931"]
    assert r["identifiers"]["sku"] == ["88-1034-BLU"]
    assert r["identifiers"]["store_number"] == ["0417"]
    assert party(r, "Garrow Textiles GmbH")["role"] == "supplier"
    assert r["conclusion"]["category"] == "audit_passed"


def test_invoice_with_line_items():
    r = run(RetailBlockV2(), INVOICE)
    assert r["financials"]["total"]["value"] == pytest.approx(1888.42)
    assert r["financials"]["taxes"]["value"] == pytest.approx(143.92)
    assert r["identifiers"]["invoice_number"] == ["INV-77310"]
    assert r["identifiers"]["order_number"] == ["SO-2026-55190"]
    assert r["identifiers"]["tracking_number"] == ["1Z84V9E30392058816"]
    assert set(r["identifiers"]["sku"]) >= {"TC-LMP-0042", "TC-RUG-0918"} or any(
        f["label"] == "TC-LMP-0042" for f in r["key_figures"])
    assert party(r, "Tallis & Crane Home Goods")["role"] == "bill to"
    assert r["conclusion"]["category"] == "shipped"


# ---------------------------------------------------------------------------
# hotel
# ---------------------------------------------------------------------------

MONTHLY_REPORT = """MONTHLY OPERATING REPORT - OCTOBER 2026
Property: The Saltmarsh Grand Hotel, Port Wenlow (212 keys)
Management Company: Ardent Coast Hospitality LLC
Owner: Brindle Peak Capital Partners LP

| KPI          | Actual   | Budget   | Last Year |
|--------------|----------|----------|-----------|
| Occupancy    | 81.7%    | 79.0%    | 77.2%     |
| ADR          | $214.35  | $209.00  | $201.80   |
| RevPAR       | $175.13  | $165.11  | $155.79   |

Rooms revenue for the month reached $1,150,840, while food & beverage revenue totalled $412,300.
Total revenue: $1,689,215
Gross operating profit: $598,400   GOP margin: 35.4%
Cancellations: 146    Total bookings: 2,031
Brand standards audit result: Passed (score 91%).
"""

FOLIO = """GUEST FOLIO
Hotel Verenna Lakeside, Via del Porto 14
Guest Name: Maren Oyelaran
Confirmation Number: 88412-QXT     Folio No. F-30917     Room: 512
Arrival: 2026-10-03     Departure: 2026-10-06
Room nights sold: 3     Room revenue: EUR 657.00
City tax: EUR 21.00
Balance due: EUR 0.00
Your booking is confirmed.
"""


def test_monthly_operating_report():
    r = run(HotelBlockV2(), MONTHLY_REPORT)
    assert metric(r, "occupancy_rate") == 81.7  # Actual, not Budget or Last Year
    assert metric(r, "adr") == 214.35
    assert metric(r, "revpar") == 175.13
    assert metric(r, "gop_margin") == 35.4
    assert metric(r, "cancellation_rate") == pytest.approx(146 / 2031 * 100, abs=0.01)
    assert r["financials"]["room_revenue"] == 1_150_840
    assert r["financials"]["f_b_revenue"] == 412_300
    assert r["financials"]["total_revenue"] == 1_689_215
    assert party(r, "Ardent Coast Hospitality LLC")["role"] == "management company"
    assert party(r, "Brindle Peak Capital Partners LP")["role"] == "owner"
    assert r["conclusion"]["category"] == "passed"
    # 212 keys is not an available-room-night count: GOPPAR divides by the
    # room nights the 212 keys offer over the report's month (31 days of
    # October), never by the key count alone
    goppar = r["metrics"]["goppar"]
    assert goppar["value"] == pytest.approx(598_400 / (212 * 31), abs=0.01)
    assert goppar["inputs"]["keys"] == 212 and goppar["inputs"]["days"] == 31


def test_guest_folio():
    r = run(HotelBlockV2(), FOLIO)
    assert r["identifiers"]["confirmation_number"] == ["88412-QXT"]
    assert r["identifiers"]["folio_number"] == ["F-30917"]
    assert metric(r, "adr") == pytest.approx(219.0)  # 657.00 over 3 room nights
    assert metric(r, "length_of_stay") == 3
    assert r["financials"]["room_revenue"] == 657
    assert r["financials"]["taxes"] == 21
    assert r["conclusion"]["category"] == "confirmed"


# ---------------------------------------------------------------------------
# legal
# ---------------------------------------------------------------------------

COURT_ORDER = """UNITED STATES DISTRICT COURT
DISTRICT OF OREGON

KESTREL DYNAMICS, INC.,
                Plaintiff,
        v.
HALVORSEN MARITIME LLC,
                Defendant.

Case No. 3:25-cv-01182-SB

OPINION AND ORDER

Plaintiff alleges breach of the Vessel Services Agreement dated March 3, 2023, under which the contract price was Four Million Two Hundred Thousand Dollars ($4,200,000). Plaintiff seeks damages in the amount of $1,350,000 plus interest. See Celotex Corp. v. Catrett, 477 U.S. 317 (1986); 28 U.S.C. § 1332(a).

For the reasons stated below, Defendant's Motion for Summary Judgment (ECF No. 41) is GRANTED in part and DENIED in part.

IT IS SO ORDERED.
Hon. Marisol Ekwueme, United States District Judge
"""

SERVICES_AGREEMENT = """MASTER SERVICES AGREEMENT
Contract No. MSA-2026-014

This Master Services Agreement is made on 1 February 2026 by and between Orrin Bay Logistics Inc. ("Customer") and Halden Freight Ltd ("Supplier").

1. Fees. Customer shall pay Supplier total fees of USD 2,750,000 over the Term.
2. Term. The initial term of this Agreement is thirty-six (36) months.
3. Liability. Supplier's aggregate liability under this Agreement shall not exceed USD 500,000.
4. Late payments bear interest at 1.5% per month.
5. Governing law. This Agreement is governed by the laws of the State of New York.
"""

APPEAL = """IN THE COURT OF APPEAL
Varga Holdings Ltd v. Tessaro Construction plc
[2026] EWCA Civ 412

The appeal is allowed. The order of the judge below is reversed and the claim is remanded for reassessment of damages.
"""


def test_court_order_caption_and_disposition():
    r = run(LegalBlockV2(), COURT_ORDER)
    assert r["conclusion"]["category"] == "granted_in_part"
    assert "ECF No. 41" in r["conclusion"]["statement"]
    assert r["identifiers"]["case_number"] == ["3:25-cv-01182-SB"]
    assert r["identifiers"]["reporter_citation"] == ["477 U.S. 317"]
    assert r["identifiers"]["statute"] == ["28 U.S.C. § 1332(a)"]
    assert party(r, "KESTREL DYNAMICS")["role"] == "plaintiff"
    assert party(r, "HALVORSEN MARITIME")["role"] == "defendant"
    assert party(r, "Marisol Ekwueme")["role"] == "judge"
    assert not any("Celotex" in p["name"] for p in r["parties"])  # a cited case is not a party
    assert metric(r, "contract_value", "legal_analysis") == 4_200_000
    assert metric(r, "damages_awarded", "legal_analysis") == 1_350_000


def test_services_agreement_defined_parties_and_terms():
    r = run(LegalBlockV2(), SERVICES_AGREEMENT)
    assert party(r, "Orrin Bay Logistics")["role"] == "customer"
    assert party(r, "Halden Freight")["role"] == "supplier"
    assert metric(r, "contract_value", "legal_analysis") == 2_750_000
    assert metric(r, "liability_cap", "legal_analysis") == 500_000
    assert metric(r, "interest_rate", "legal_analysis") == 1.5
    assert metric(r, "term", "legal_analysis") == 36
    assert r["identifiers"]["contract_number"] == ["MSA-2026-014"]
    assert r["conclusion"]["stated"] is False and r["conclusion"]["category"] is None


def test_appellate_judgment():
    r = run(LegalBlockV2(), APPEAL)
    assert r["conclusion"]["category"] == "reversed"
    assert "remanded" in r["conclusion"]["flags"]
    assert r["identifiers"]["neutral_citation"] == ["[2026] EWCA Civ 412"]
    party(r, "Varga Holdings Ltd")
    party(r, "Tessaro Construction plc")


# ---------------------------------------------------------------------------
# medical
# ---------------------------------------------------------------------------

DISCHARGE = """DISCHARGE SUMMARY
Facility: Larchmont Valley Regional Hospital
Patient Name: Teodora Brixley        MRN: 00483921
DOB: 04/11/1958          Admission Date: 10/28/2026     Discharge Date: 11/02/2026
Attending Physician: Dr. Okonkwo Halvard, MD   NPI 1928374655
Payer: Cedarline Health Plan        Member ID: CHP-77120934

Diagnoses: Community-acquired pneumonia (J18.9); Type 2 diabetes mellitus (E11.9)
Vitals at discharge: Heart rate 78 bpm, SpO2 96% on room air, Temp 36.8 C, BP 128/76 mmHg
Labs:
| Test        | Result | Reference   |
|-------------|--------|-------------|
| HbA1c       | 8.1 %  | 4.0 - 5.6   |
| Creatinine  | 1.12   | 0.6 - 1.2   |
| eGFR        | 61     | >60         |
| WBC         | 9.4    | 4.0 - 11.0  |

Length of stay: 5 days
The patient was discharged home in stable condition. Follow-up with PCP in 1 week.
"""

PRIOR_AUTH = """UTILIZATION REVIEW DETERMINATION
Health plan: Orchard Mutual Health
Member ID: OMH-4410029
Prior Authorization No. PA-26-118842
Requested service: MRI lumbar spine without contrast, CPT 72148
Diagnosis code: M54.50
Ordering physician: Dr. Wendeline Achterberg

Your request for the service listed above has been denied. The documentation provided does not show six weeks of conservative therapy, so the service is not medically necessary under policy MP-412.
"""


def test_discharge_summary_with_phi_redacted_by_default():
    r = run(MedicalBlockV2(), DISCHARGE)
    assert metric(r, "hba1c", "clinical_metrics") == 8.1
    assert metric(r, "creatinine", "clinical_metrics") == 1.12
    assert metric(r, "egfr", "clinical_metrics") == 61
    assert metric(r, "heart_rate", "clinical_metrics") == 78
    assert metric(r, "oxygen_saturation", "clinical_metrics") == 96
    assert metric(r, "length_of_stay", "clinical_metrics") == 5
    assert r["identifiers"]["icd10"] == ["J18.9", "E11.9"]
    assert r["identifiers"]["npi"] == ["1928374655"]
    assert r["conclusion"]["category"] == "discharged_home"
    # PHI does not leave the block
    blob = json.dumps(r)
    for phi in ("Teodora", "Brixley", "00483921", "483921", "CHP-77120934", "1958", "10/28/2026"):
        assert phi not in blob, phi
    assert r["identifiers"]["mrn"][0]["value"] == "REDACTED"
    assert party(r, "Okonkwo Halvard")["role"] == "attending physician"
    assert party(r, "Larchmont Valley Regional Hospital")["role"] == "facility"


def test_discharge_summary_without_redaction_names_the_patient():
    r = run(MedicalBlockV2(), DISCHARGE, redact_phi=False)
    assert r["identifiers"]["mrn"] == ["00483921"]
    assert party(r, "Teodora Brixley")["role"] == "patient name"


def test_prior_authorization_denial():
    r = run(MedicalBlockV2(), PRIOR_AUTH, redact_phi=False)
    assert r["conclusion"]["category"] == "claim_denied"
    assert r["identifiers"]["cpt"] == ["72148"]
    assert r["identifiers"]["icd10"] == ["M54.50"]
    assert r["identifiers"]["prior_authorization"] == ["PA-26-118842"]
    assert party(r, "Wendeline Achterberg")["role"] == "ordering physician"
    assert party(r, "Orchard Mutual Health")["role"] == "health plan"


# ---------------------------------------------------------------------------
# contract: declared, generated, reachable through the Store adapter
# ---------------------------------------------------------------------------

FACT_FIELDS = {"key_figures": "array", "identifiers": "json", "parties": "array", "conclusion": "json"}


@pytest.mark.parametrize("block_id", V2)
def test_manifest_declares_the_extracted_fields(block_id):
    manifest = json.loads((ROOT / "block_registry" / block_id / "block.json").read_text())
    outputs = {o["name"]: o["type"] for o in manifest["outputs"]}
    for name, kind in FACT_FIELDS.items():
        assert outputs.get(name) == kind, (block_id, name, outputs.get(name))
    inputs = {i["name"] for i in manifest["inputs"]}
    assert "source" not in inputs and "metadata" not in inputs


def test_finance_manifest_declares_metrics():
    manifest = json.loads((ROOT / "block_registry" / "finance_v2" / "block.json").read_text())
    assert "metrics" in {o["name"] for o in manifest["outputs"]}


def test_store_adapter_runs_with_document_text(monkeypatch):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location("_pharma_store_adapter",
                                                  ROOT / "block_registry" / "pharma_v2" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    entry = next(getattr(module, n) for n in ("run", "execute", "main") if callable(getattr(module, n, None)))
    out = entry(input={"text": OOS})
    out = asyncio.run(out) if asyncio.iscoroutine(out) else out
    result = out.get("result", out)
    assert result["conclusion"]["category"] == "does_not_conform"
    assert result["metrics"]["assay_purity"]["value"] == 91.4


# ---------------------------------------------------------------------------
# the structural reader itself
# ---------------------------------------------------------------------------

@pytest.mark.parametrize("text, value, currency, kind", [
    ("$1,284.6", 1284.6, "USD", "currency"),
    ("(1,120)", -1120, None, "number"),
    ("EUR 25,000,000", 25_000_000, "EUR", "currency"),
    ("£3.2bn", 3.2e9, "GBP", "currency"),
    ("12.5%", 12.5, None, "percent"),
    ("4,312 hours", 4312, None, "duration"),
    ("Two Million Dollars ($2,000,000)", 2_000_000, "USD", "currency"),
])
def test_number_parsing(text, value, currency, kind):
    n = df.parse_number(text)
    assert n["value"] == pytest.approx(value)
    assert n["currency"] == currency
    assert df.kind_of(n) == kind


def test_codes_are_not_quantities():
    figures = df.extract_figures("Aircraft Type: ATR 72-600\nAD Number: 2024-0187\nPatient No: 4471209\n")
    assert figures == []


@pytest.mark.parametrize("validator, good, bad", [
    (df.isin_ok, "US71943K1086", "US71943K1087"),
    (df.lei_ok, "9845007QWLRT3MZBK615", "9845007QWLRT3MZBK614"),
    (df.cusip_ok, "71943K106", "71943K107"),
    (df.iban_ok, "GB29QWER60161331926819", "GB28QWER60161331926819"),
    (df.gtin_ok, "4006381333931", "4006381333932"),
    (df.npi_ok, "1928374655", "1928374656"),
    (df.cas_ok, "64817-23-8", "64817-23-7"),
])
def test_check_digits(validator, good, bad):
    assert validator(good)
    assert not validator(bad)
