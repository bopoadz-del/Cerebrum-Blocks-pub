"""finance_reconciliation must refuse when neither side holds a real record.

Regression: two lists of content-free records ([{}]/[{}]) grouped to a single
blank key and answered "reconciled" — success on nothing by another shape.
"""
from __future__ import annotations

import asyncio

from app.blocks.finance_reconciliation import FinanceReconciliationBlock


def _run(c): return asyncio.run(c)
def _recon(r):  # read the block's own envelope
    res = r.get("result") if isinstance(r.get("result"), dict) else r
    return res.get("status"), res.get("reconciliation_status")


def test_both_lists_of_empty_records_refused():
    b = FinanceReconciliationBlock()
    s, recon = _recon(_run(b.execute({"left_records": [{}], "right_records": [{}]})))
    assert s == "validation_error", (s, recon)
    assert recon != "reconciled"


def test_records_without_group_fields_refused():
    b = FinanceReconciliationBlock()
    # amounts but none of the group_by fields -> no real group on either side
    inp = {"left_records": [{"amount": "100"}], "right_records": [{"amount": "100"}]}
    s, recon = _recon(_run(b.execute(inp)))
    assert s == "validation_error", (s, recon)


def test_both_empty_lists_still_refused():
    b = FinanceReconciliationBlock()
    s, _ = _recon(_run(b.execute({"left_records": [], "right_records": []})))
    assert s == "validation_error"


def test_real_reconcile_still_matches():
    b = FinanceReconciliationBlock()
    inp = {
        "left_records": [{"entity_id": "E", "account_id": "A", "period": "P", "currency": "USD", "amount": "100.00"}],
        "right_records": [{"entity_id": "E", "account_id": "A", "period": "P", "currency": "USD", "amount": "100.00"}],
    }
    s, recon = _recon(_run(b.execute(inp)))
    assert s == "success" and recon == "reconciled", (s, recon)


def test_real_variance_reports_exceptions():
    b = FinanceReconciliationBlock()
    inp = {
        "left_records": [{"entity_id": "E", "account_id": "A", "period": "P", "currency": "USD", "amount": "100.00"}],
        "right_records": [{"entity_id": "E", "account_id": "A", "period": "P", "currency": "USD", "amount": "95.00"}],
    }
    s, recon = _recon(_run(b.execute(inp)))
    assert s == "success" and recon == "exceptions", (s, recon)


def test_one_real_side_still_runs():
    b = FinanceReconciliationBlock()
    inp = {
        "left_records": [{"entity_id": "E", "account_id": "A", "period": "P", "currency": "USD", "amount": "100.00"}],
        "right_records": [],
    }
    s, recon = _recon(_run(b.execute(inp)))
    assert s == "success" and recon == "exceptions", (s, recon)
