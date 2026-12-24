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
from app.blocks.finance_v2 import FinanceBlockV2
from app.core import document_facts as df

ROOT = Path(__file__).resolve().parents[2]
V2 = ("finance_v2", "aviation_v2")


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
    spec = importlib.util.spec_from_file_location("_finance_store_adapter",
                                                  ROOT / "block_registry" / "finance_v2" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    entry = next(getattr(module, n) for n in ("run", "execute", "main") if callable(getattr(module, n, None)))
    out = entry(input={"text": UK_AUDIT})
    out = asyncio.run(out) if asyncio.iscoroutine(out) else out
    result = out.get("result", out)
    assert result["conclusion"]["category"] == "qualified"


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
