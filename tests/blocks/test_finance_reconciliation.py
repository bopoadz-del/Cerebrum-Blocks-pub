"""Tests for finance_reconciliation's refusal of success-on-nothing.

The block must refuse to report a reconciliation of no data: both record sets
empty, or an explicitly empty group_by. A single empty side against a populated
one is a genuine result (all left-only / right-only) and is NOT refused. Normal
reconciliation and the Decimal control totals are unchanged.
"""

import asyncio

from app.blocks.finance_reconciliation import FinanceReconciliationBlock


def _run(block, data):
    return asyncio.run(block.execute(data, {}))["result"]


def test_both_empty_record_sets_are_refused():
    block = FinanceReconciliationBlock()
    res = _run(block, {"left_records": [], "right_records": [], "group_by": ["account"]})
    assert res["status"] == "validation_error"
    assert "no records to reconcile" in res["error"]


def test_explicit_empty_group_by_is_refused_not_defaulted():
    block = FinanceReconciliationBlock()
    res = _run(
        block,
        {"left_records": [{"account": "A", "amount": "1.00"}], "right_records": [], "group_by": []},
    )
    assert res["status"] == "validation_error"
    assert "group_by" in res["error"]


def test_one_empty_side_is_a_real_result_not_a_refusal():
    # left populated, right empty -> every group is left_only; a genuine finding.
    block = FinanceReconciliationBlock()
    res = _run(
        block,
        {"left_records": [{"account": "A", "amount": "100.00"}], "right_records": [], "group_by": ["account"]},
    )
    assert res["status"] == "success"
    assert res["reconciliation_status"] == "exceptions"
    assert res["summary"]["left_only_group_count"] == 1
    assert res["control_totals"]["left_total"] == "100.0000"


def test_normal_reconciliation_still_reconciles():
    block = FinanceReconciliationBlock()
    res = _run(
        block,
        {
            "left_records": [{"account": "A", "amount": "100.00"}, {"account": "A", "amount": "0.01"}],
            "right_records": [{"account": "A", "amount": "100.01"}],
            "group_by": ["account"],
        },
    )
    assert res["status"] == "success"
    assert res["reconciliation_status"] == "reconciled"
    assert res["control_totals"]["variance"] == "0.0000"


def test_absent_group_by_still_falls_back_to_config_default():
    block = FinanceReconciliationBlock()  # default group_by is non-empty
    res = _run(
        block,
        {"left_records": [{"entity_id": "e", "account_id": "a", "period": "p", "currency": "USD", "amount": "5.00"}],
         "right_records": []},
    )
    # group_by absent -> default used; a real (left-only) result, not a crash
    assert res["status"] == "success"


def test_bad_amount_still_refused():
    block = FinanceReconciliationBlock()
    res = _run(block, {"left_records": [{"account": "A", "amount": "abc"}], "right_records": [], "group_by": ["account"]})
    assert res["status"] == "validation_error"
