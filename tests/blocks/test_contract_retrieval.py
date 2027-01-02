"""Contract retrieval tests - ported behavior from The_Fork.

Fixtures are the donor's own sanitized corpus (tests/test_cross_contract_fence.py
and tests/test_unnamed_contract_year_lock.py): DD-2022-175 vs DD-2023-118.
What is under test is the mechanism - which contract's rows win - not live numbers.
"""
from __future__ import annotations

import asyncio
import os

import pytest

os.environ.setdefault("ENV", "test")

from app.blocks import contract_retrieval as m
from app.blocks.contract_retrieval import (
    ContractRetrievalBlock,
    chunk_accepted_contract_amount_is_only_toy,
    chunk_has_real_accepted_contract_amount,
)

DD23_NAME = (
    "DD-2023-118_the client project II Infrastructure Package 1_"
    "Vol 1 - Conditions of Contract.pdf"
)
DD22_NAME = "DD-2022-175 - Volume 1 - Conditions of Contract.pdf"
DD22_SCHED_NAME = (
    "DD-2022-175 - the project Demolition and Site Clearance Works "
    "Package 1 Volume 4 Schedules.pdf"
)

A3 = "What is the Time for Completion for the whole of the Works?"
A5 = "What are the Delay Damages for the whole of the Works?"
LIVE_PREFIX = "Answer only from the client project documents. "
LIVE_A3 = LIVE_PREFIX + A3
LIVE_A5 = LIVE_PREFIX + A5

DD22_DELAY_CLAUSE = (
    "Volume 1 - Conditions of Contract. Sub-Clause 8.8 Delay Damages. If "
    "the Contractor fails to comply with Sub-Clause 8.2, the Contractor "
    "shall pay delay damages for the whole of the Works at the rate stated "
    "in the Contract Data for every calendar day which shall elapse between "
    "the relevant Time for Completion and the date stated in the Taking-Over "
    "Certificate, up to the maximum amount of delay damages stated in the "
    "Contract Data, being 10% of the Accepted Contract Amount."
)
DD23_UNSPLIT_TFC_LINE = (
    "1.1.75 Time for Completion for the whole of the Works 852 days"
)
DD23_UNSPLIT_DELAY_LINE = (
    "8.8 Delay Damages for the whole of the Works 0.1% of the "
    "Contract Price per calendar day"
)
DD22_SCHEDULE_548 = (
    "Schedule 5: Project Schedule. Overall duration for the completion "
    "of the Works is 548 days from the Commencement Date."
)
DD22_FILLED_TFC_548 = (
    "CONTRACT DATA particulars \u2014 filled-in amount / duration / "
    f"percentage [{DD22_NAME}].\n"
    "Particular Conditions Part A - Contract Data\n"
    "1.1.75 Time for Completion for the whole of the Works: 548 days"
)
DD22_FILLED_DELAY_CAP = (
    "CONTRACT DATA particulars \u2014 filled-in amount / duration / "
    f"percentage [{DD22_NAME}].\n"
    "Particular Conditions Part A - Contract Data\n"
    "8.8 Maximum amount of delay damages: 10% of the Accepted Contract Amount"
)


def _unsplit_particulars_chunk(line: str) -> str:
    return (
        "CONTRACT DATA particulars \u2014 filled-in amount / duration / "
        f"percentage [{DD23_NAME}].\n"
        "Particular Conditions Part A - Contract Data\n"
        f"{line}"
    )


def _ranked(*pairs):
    return list(pairs)


def _run(coro):
    return asyncio.run(coro)


# --- fence primitives (test_cross_contract_fence.py) -----------------------

def test_extract_contract_doc_ids():
    assert m.extract_contract_doc_ids(
        "Per the DD-2023-118 Infrastructure Package 1 executed contract, "
        "what is the Time for Completion for the whole of the Works?"
    ) == ["dd-2023-118"]
    assert m.extract_contract_doc_ids(DD23_NAME) == ["dd-2023-118"]
    assert m.extract_contract_doc_ids(DD22_NAME) == ["dd-2022-175"]
    assert m.extract_contract_doc_ids("What are the Delay Damages?") == []
    # Drawing codes are not PREFIX-YEAR-SEQ contract ids.
    assert m.extract_contract_doc_ids(
        "PK-INF-002-0000-FRM-DWG-LI-200-0001056-04"
    ) == []


def test_filename_match_rejects_other_year():
    # The upload filename is the authority.
    assert m.filename_matches_named_contracts(DD22_NAME, ["dd-2023-118"]) is False
    assert m.filename_matches_named_contracts(DD23_NAME, ["dd-2023-118"]) is True
    # An unresolved filename falls back to a contiguous id in chunk text...
    assert m.filename_matches_named_contracts(
        "", ["dd-2023-118"], chunk_text="see DD-2023-118 contract data",
    ) is True
    # ...but token soup ('dd' + '2023' + '118' scattered) is rejected.
    assert m.filename_matches_named_contracts(
        "", ["dd-2023-118"],
        chunk_text="the dd prefix, dated 2023, clause 118",
    ) is False
    assert m.filename_matches_named_contracts(DD22_NAME, []) is True


# --- election (test_unnamed_contract_year_lock.py) -------------------------

def test_election_picks_the_contract_owning_the_filled_row():
    """Rank 1 is another year's pointer; the row that answers is below it."""
    row = _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)
    elected = m.elect_answer_bearing_contract(
        A5, _ranked((DD22_NAME, DD22_DELAY_CLAUSE), (DD23_NAME, row)),
    )
    assert elected == "dd-2023-118"


def test_election_declines_when_no_filled_row_is_in_the_pool():
    assert m.elect_answer_bearing_contract(
        A5, _ranked((DD22_NAME, DD22_DELAY_CLAUSE)),
    ) is None


def test_election_declines_for_a_question_that_wants_no_particular():
    row = _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)
    assert m.elect_answer_bearing_contract(
        "Summarize drawing PK-INF-002-0000-FRM-DWG-LI-200-0001056-04",
        _ranked((DD23_NAME, row)),
    ) is None
    assert m.elect_answer_bearing_contract(
        "What does Accepted Contract Amount mean?", _ranked((DD23_NAME, row)),
    ) is None


def test_newer_year_owns_the_unnamed_ask_when_both_state_the_particular():
    dd23 = _unsplit_particulars_chunk(DD23_UNSPLIT_TFC_LINE)
    ranked = _ranked(
        (DD22_NAME, DD22_FILLED_TFC_548),
        (DD22_SCHED_NAME, DD22_SCHEDULE_548),
        (DD23_NAME, dd23),
    )
    assert m.elect_answer_bearing_contract(A3, ranked) == "dd-2023-118"
    assert m.elect_answer_bearing_contract(LIVE_A3, ranked) == "dd-2023-118"
    assert m.particulars_row_answers_asked_label(A3, DD22_FILLED_TFC_548)
    assert m.particulars_row_answers_asked_label(A3, dd23)
    assert not m.particulars_row_answers_asked_label(A3, DD22_SCHEDULE_548)


def test_newer_year_owns_delay_damages_when_both_years_state_a_rate():
    dd23d = _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)
    ranked = _ranked(
        (DD22_NAME, DD22_DELAY_CLAUSE),
        (DD22_NAME, DD22_FILLED_DELAY_CAP),
        (DD23_NAME, dd23d),
    )
    assert m.elect_answer_bearing_contract(A5, ranked) == "dd-2023-118"
    assert m.elect_answer_bearing_contract(LIVE_A5, ranked) == "dd-2023-118"


def test_a_delay_damages_cap_is_not_the_daily_rate():
    dd23d = _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)
    assert m.chunk_states_delay_damages_rate(dd23d)
    assert not m.chunk_states_delay_damages_rate(DD22_FILLED_DELAY_CAP)
    assert not m.chunk_states_delay_damages_rate(DD22_DELAY_CLAUSE)


# --- coverage honesty (coverage_honesty.py) --------------------------------

def test_forbidden_absence_claim_rewritten_on_partial_index():
    assert m.rewrite_forbidden_absence_claims(
        "The clause does not exist in this contract.", 2935, 6206,
    ) == "The clause not found in the 2935 indexed in this contract."


def test_absence_claim_untouched_at_full_coverage():
    assert m.rewrite_forbidden_absence_claims(
        "The clause does not exist.", 2935, 2935,
    ) == "The clause does not exist."


def test_coverage_line_stamped_once():
    out = m.apply_coverage_honesty("No such clause here.", coverage=(2935, 6206))
    assert "not found in the 2935 indexed" in out
    assert out.count("2935 of 6206 project documents indexed") == 1


def test_unknown_counts_leave_text_untouched():
    # No counts and no project -> the honesty layer does not invent numbers.
    assert m.apply_coverage_honesty("plain text") == "plain text"


# --- block envelope + refusal paths ----------------------------------------

def test_elect_block_action():
    b = ContractRetrievalBlock()
    row = _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)
    r = _run(b.process({
        "action": "elect", "query": A5,
        "ranked_docs": [(DD22_NAME, DD22_DELAY_CLAUSE), (DD23_NAME, row)],
    }))
    assert r["status"] == "ok"
    assert r["result"]["elected_contract"] == "dd-2023-118"


def test_elect_without_pool_is_refused():
    b = ContractRetrievalBlock()
    r = _run(b.process({"action": "elect", "query": A5}))
    assert r["status"] == "refused"
    assert "ranked" in r["error"]


def test_fence_without_pool_is_refused():
    b = ContractRetrievalBlock()
    r = _run(b.process({"action": "fence", "query": "DD-2023-118"}))
    assert r["status"] == "refused"


def test_fence_named_contract_fails_closed_to_empty():
    b = ContractRetrievalBlock()
    r = _run(b.process({
        "action": "fence",
        "query": "Per DD-2024-999, what are the Delay Damages?",
        "docs": [
            {"filename": DD22_NAME, "chunk_text": DD22_DELAY_CLAUSE},
            {"filename": DD23_NAME, "chunk_text": _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)},
        ],
    }))
    assert r["status"] == "refused"
    assert r["result"] is None


def test_fence_keeps_only_the_named_contract():
    b = ContractRetrievalBlock()
    r = _run(b.process({
        "action": "fence",
        "query": "Per the DD-2022-175 contract, what are the Delay Damages?",
        "docs": [
            {"filename": DD22_NAME, "chunk_text": DD22_DELAY_CLAUSE},
            {"filename": DD23_NAME, "chunk_text": _unsplit_particulars_chunk(DD23_UNSPLIT_DELAY_LINE)},
        ],
    }))
    assert r["status"] == "ok"
    assert len(r["result"]["kept"]) == 1
    assert DD22_NAME in str(r["result"]["kept"][0]["filename"])


def test_coverage_without_excerpts_is_a_named_validation_error():
    b = ContractRetrievalBlock()
    r = _run(b.process({"action": "coverage", "text": "does not exist"}))
    assert r["status"] == "error"
    assert r["error"] == "missing required field: excerpts"


def test_coverage_from_platform_excerpts_and_total():
    b = ContractRetrievalBlock()
    excerpts = [
        {"document_id": "d-1", "filename": "a.pdf", "snippet": "x", "score": 0.9},
        {"document_id": "d-2", "filename": "b.pdf", "snippet": "y", "score": 0.8},
    ]
    r = _run(b.process({
        "action": "coverage",
        "text": "does not exist",
        "excerpts": excerpts,
        "project_document_total": 5,
        "project_id": "p-1",
    }))
    assert r["status"] == "ok"
    assert r["result"]["partial"] is True
    assert "2 of 5 project documents indexed" in r["result"]["text"]


def test_owned_aca_classifiers_agree_on_real_and_toy_chunks():
    real = (
        "Accepted Contract Amount (excluding VAT): SAR 1,754,504.46 "
        "Sub-Clause 1.1.1 filled row"
    )
    toy = (
        "Sub-Clause 8.8: if the Accepted Contract Amount is "
        "SAR 10,000,000 (for example), the daily amount is SAR 10,000"
    )
    assert chunk_has_real_accepted_contract_amount(real) is True
    assert chunk_accepted_contract_amount_is_only_toy(toy) is True
    assert chunk_has_real_accepted_contract_amount(toy) is False


def test_unknown_action_is_error():
    b = ContractRetrievalBlock()
    r = _run(b.process({"action": "nonsense"}))
    assert r["status"] == "error"
    assert r["block_id"] == "contract_retrieval"


# --- an example is known by its words, never by its figure ------------------

# Two worlds: each its own contracts, currency and words for the same figures.
ROUND_WORLDS = [
    ("KR-2024-031", "MX-2021-007", "SAR", "The Accepted Contract Amount is {cur} {amount} including all taxes."),
    ("TQ-2025-004", "LB-2020-310", "AED", "Accepted Contract Amount: {cur} {amount}, as stated in the Letter of Acceptance."),
]
ROUND_FIGURES = ["10,000,000.00", "10,000.00", "25,000,000.00"]
POINTER = "Sub-Clause 8.8 Delay damages shall be paid for every day of delay, at the rate stated in the Contract Data."


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("amount", ROUND_FIGURES)
def test_a_contract_of_a_round_amount_is_elected(real, other, cur, words, amount):
    row = words.format(cur=cur, amount=amount)
    assert m.chunk_has_real_accepted_contract_amount(row) is True
    assert m.chunk_accepted_contract_amount_is_only_toy(row) is False
    ranked = iter([(f"{other} Conditions.pdf", POINTER), (f"{real} Letter of Acceptance.pdf", row)])
    assert m.elect_answer_bearing_contract(f"Calculate the delay damages per day in {cur}.", ranked) == real.lower()


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("cue", ["for example", "worked example:", "e.g."])
@pytest.mark.parametrize("amount", ["10,000,000.00", "3,750,000.00"])
def test_a_worked_example_is_known_by_its_words_at_any_figure(real, other, cur, words, cue, amount):
    example = f"Accepted Contract Amount, {cue} {cur} {amount}, gives the daily amount in the worked sum."
    assert m.chunk_accepted_contract_amount_is_only_toy(example) is True
    assert m.chunk_has_real_accepted_contract_amount(example) is False
    ranked = iter([(f"{other} Conditions.pdf", example)])
    assert m.elect_answer_bearing_contract(f"Calculate the delay damages per day in {cur}.", ranked) is None


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("beside", [
    "Sub-Clause 8.8 note: if the Accepted Contract Amount is {cur} 10,000,000.00 the daily amount is {cur} 10,000.00. "
    "1.1.1 Accepted Contract Amount excluding VAT: {cur} 47,250,000.00",
    "1.1.1 Accepted Contract Amount (lump sum, e.g. as accepted in the Letter of Acceptance), excluding VAT: {cur} 47,250,000.00",
    # Rows of a table taken from a PDF: split by line breaks, with no closing full stop.
    "Worked example: if the Accepted Contract Amount is {cur} 10,000,000.00 the daily amount is {cur} 10,000.00\n"
    "1.1.1 Accepted Contract Amount excluding VAT: {cur} 47,250,000.00",
    "For example the Accepted Contract Amount may be {cur} 3,750,000.00\r\n   \r\n1.1.1 Accepted Contract Amount excluding VAT:\t{cur} 47,250,000.00",
])
def test_an_example_in_another_sentence_or_aside_leaves_the_real_row_real(real, other, cur, words, beside):
    chunk = beside.format(cur=cur)
    assert m.chunk_has_real_accepted_contract_amount(chunk) is True
    ranked = iter([(f"{other} Conditions.pdf", POINTER), (f"{real} Contract Data.pdf", chunk)])
    assert m.elect_answer_bearing_contract(f"Calculate the delay damages per day in {cur}.", ranked) == real.lower()


@pytest.mark.parametrize("text", ["a  b\n\n c\t d", "  one\r\n two   three \n", "", "no break here"])
def test_the_text_with_its_line_breaks_kept_has_the_same_places(text):
    plain, kept = m._collapse_aca_ws(text), m._collapse_aca_ws(text, keep_breaks=True)
    assert len(plain) == len(kept) and kept.replace("\n", " ") == plain
    assert ("\n" in kept) is ("\n" in text.strip())


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("cue", ["for example", "worked example:"])
def test_an_example_on_one_line_with_its_figure_is_still_an_example(real, other, cur, words, cue):
    example = f"Notes\nAccepted Contract Amount, {cue} {cur} 3,750,000.00, gives the daily amount\nEnd of notes"
    assert m.chunk_accepted_contract_amount_is_only_toy(example) is True and m.chunk_has_real_accepted_contract_amount(example) is False


# --- a rule is known by its words, whatever project it is met in --------------

@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("label", [
    "1.1.1 Accepted Contract Amount (lump sum (fixed), e.g. as accepted in the Letter of Acceptance), excluding VAT: {cur} 47,250,000.00",
    "Accepted Contract Amount (for example the sum (lump) named in the Letter of Acceptance) excluding VAT: {cur} 47,250,000.00",
])
def test_an_example_in_an_aside_that_holds_an_aside_leaves_the_real_row_real(real, other, cur, words, label):
    chunk = label.format(cur=cur)
    assert m.chunk_has_real_accepted_contract_amount(chunk) is True and m.chunk_accepted_contract_amount_is_only_toy(chunk) is False
    ranked = iter([(f"{other} Conditions.pdf", POINTER), (f"{real} Form of Agreement.pdf", chunk)])
    assert m.elect_answer_bearing_contract(f"Calculate the delay damages per day in {cur}.", ranked) == real.lower()


TFC_ASK = "How many days is the Time for Completion?"


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("row", [
    "1.1.75 Time for Completion 730 days", "1.1.84 Time for Completion 730 days", "1.1.3.3 Time for Completion 410 days",
    "14.2 | Time for Completion | 365 days", "1.1.9: Time for Completion ..... 540 days",
])
def test_the_numbered_time_for_completion_row_is_known_at_any_clause_number(real, other, cur, words, row):
    assert m.chunk_states_time_for_completion(row) is True
    ranked = iter([(f"{other} Conditions.pdf", "8.2 The Contractor shall complete the whole of the Works within the Time for Completion."),
                   (f"{real} Contract Data.pdf", row)])
    assert m.elect_answer_bearing_contract(TFC_ASK, ranked) == real.lower()


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("text", [
    "1.1.75 Special Provisions. The Time for Completion is stated elsewhere; notices within 28 days and 730 days",
    "1.1.84 Special Provisions. The Time for Completion is stated elsewhere; notices within 28 days and 730 days",
])
def test_a_clause_number_alone_makes_no_time_for_completion_row(real, other, cur, words, text):
    ranked = iter([(f"{real} Conditions.pdf", text)])
    assert m.elect_answer_bearing_contract(TFC_ASK, ranked) is None


@pytest.mark.parametrize("name", ["Community hall", "Pump station", "Block C podium"])
def test_a_dated_schedule_row_is_a_programme_whatever_it_is_named(name):
    row = "1.1.1 Time for Completion for the whole of the Works 730 days"
    assert m.chunk_states_time_for_completion(row) is True
    assert m.chunk_states_time_for_completion(f"{row}\n{name} Jan-25 to Mar-26 permit issued") is False


# A sentence that names the clause and a number of days is not the row (a certifier's finds, 2 Jan).
NOT_THE_ROW = [
    "Notices are given under Sub-Clause 1.3. Time for Completion is not extended by the 45 days of mobilisation.",
    "We refer to Clause 8.2 - Time for Completion and record 37 days of delay to date.",
    "20.1 Time for Completion extended by 60 days under the Engineer's determination",
    "4.2 Time for Completion: 412 days elapsed, 318 days remaining",
    "Q 14.2 Time for Completion - bidders ask whether 400 days can be offered",
    "Issued 12.03.2025 Time for Completion report: 212 days elapsed",
    "2.3 | Time for Completion - Zone B | 01/03/2025 | 30/06/2026 | 450 days",
]
TFC_UNDER = "What is the time for completion under the contract?"


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("text", NOT_THE_ROW)
def test_a_sentence_that_names_the_clause_and_some_days_is_no_time_for_completion_row(real, other, cur, words, text):
    pointer = "The Works shall be completed within the period stated in the Contract Data."
    alone = iter([(f"{other} Volume 1 Conditions.pdf", pointer), (f"{real} Form of Agreement.pdf", text)])
    assert m.elect_answer_bearing_contract(TFC_UNDER, alone) is None
    # Beside a real row in another contract it does not take the pool from that row.
    row = "3.2 Time for Completion for the whole of the Works: 365 days"
    beside = iter([(f"{other} Volume 1 Conditions.pdf", row), (f"{real} Form of Agreement.pdf", text)])
    assert m.elect_answer_bearing_contract(TFC_UNDER, beside) == other.lower()


DNP_ASK = "What is the Defects Notification Period?"


@pytest.mark.parametrize("real, other, cur, words", ROUND_WORLDS)
@pytest.mark.parametrize("number", ["1.1.27", "1.1.30", "9.4"])
@pytest.mark.parametrize("row, found", [
    ("{n} | 365 days | Defects Notification Period", True),
    ("{n} Defects Notification Period: 12 months", True),
    ("{n} Delay Damages 45 days; the Defects Notification Period is stated elsewhere", False),
])
def test_the_numbered_defects_notification_row_is_known_at_any_clause_number(real, other, cur, words, number, row, found):
    ranked = iter([(f"{real} Contract Data.pdf", row.format(n=number))])
    assert m.elect_answer_bearing_contract(DNP_ASK, ranked) == (real.lower() if found else None)
