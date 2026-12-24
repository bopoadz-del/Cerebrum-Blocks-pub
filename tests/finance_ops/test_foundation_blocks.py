"""The tree of codes behind a ledger: facts, and one approved mapping on a day."""

import pytest

from app.blocks.code_tree_check import CodeTreeCheckBlock


@pytest.mark.asyncio
async def test_code_tree_facts_on_a_loop_an_unmapped_account_and_a_missing_approver():
    out = await CodeTreeCheckBlock().process({
        "action": "check",
        "before": [{"code": "1000"}, {"code": "2000"}],
        "codes": [{"code": "1100", "parent": "2100"}, {"code": "2100", "parent": "1100"}],
        "mappings": [{"from": "1000", "to": "1100", "valid_from": "2026-01-01", "status": "approved"}],
    })
    assert out["is_tree"] is False
    assert {fact["fact"] for fact in out["facts"]} == {"loop", "old_code_unmapped", "mapping_approved_by_nobody"}


@pytest.mark.asyncio
async def test_mapping_resolution_requires_one_approved_effective_mapping():
    out = await CodeTreeCheckBlock().process({
        "action": "resolve", "code": "4000", "on": "2026-07-01",
        "mappings": [{"from": "4000", "to": "4100", "valid_from": "2026-01-01", "status": "proposed"}],
    })
    assert out["status"] == "error"
    assert "0 approved mappings" in out["error"]
