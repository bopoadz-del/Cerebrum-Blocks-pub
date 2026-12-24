"""Golden-batch extraction gaps of the v2 domain blocks, closed at the source.

* ``conclusion`` is declared by both blocks and is always returned:
  ``stated`` says whether the document states one, and a conclusion stated in
  the document's own words ("Decision: ...", a "CONCLUSION" heading, a
  concluding sentence) is read even when no domain rule names it;
* audit conditions carry the passage behind them (emphasis of matter, going
  concern), not just a flag name;
* identifiers cited in running text (a work order, a licence, an N-number)
  are read;
* metrics in abbreviated or table-header form and per-unit values are read.

Every document is invented for this test (organisations, people, codes and
figures); none is known to the blocks.
"""

import asyncio
import json
import logging

import pytest

from app.blocks.aviation_v2 import AviationBlockV2
from app.blocks.finance_v2 import FinanceBlockV2
from app.core import document_facts as df

BLOCKS = {"finance_v2": FinanceBlockV2, "aviation_v2": AviationBlockV2}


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
    "aviation_v2": ("""BIRD STRIKE INSPECTION REPORT
Aircraft: A320-214   Registration: G-EZWK
Inspection performed per AMM 05-51-14 following a reported strike on approach.
Outcome: No damage found on the radome, engine 1 fan or wing leading edges; aircraft serviceable.
""", "favourable", "aircraft serviceable"),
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


def test_prose_identifier_reader_rejects_quantities_and_year_spans():
    ids = df.extract_identifiers("The batch 250000 tablets were packed. Policy 2024-25 renewals rose. "
                                 "Lot 7 was sampled. Ticket INC-40921 was closed.")
    assert ids == {"ticket_number": ["INC-40921"]}


# ---------------------------------------------------------------------------
# metrics
# ---------------------------------------------------------------------------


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
# labelled items
# ---------------------------------------------------------------------------


def test_labelled_items_reader():
    items = df.labelled_items("ALLERGIES:\n- Latex (urticaria)\n- Codeine\n\nPlan: review", ["allergies"])
    assert [(i["value"], i["details"]) for i in items] == [("Latex", ["urticaria"]), ("Codeine", [])]
    assert df.labelled_items("Home medications: none", ["medications"])[0]["value"] == "none"
