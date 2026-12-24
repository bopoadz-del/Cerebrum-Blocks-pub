"""Foundation tests for the FinanceOps Store kit."""

import pytest

from app.blocks.finance_coa_governance import FinanceCoAGovernanceBlock


@pytest.mark.asyncio
async def test_coa_validation_detects_cycle_unmapped_and_missing_approver():
    out = await FinanceCoAGovernanceBlock().process({
        "operation": "validate",
        "current_accounts": [{"account_id": "1000"}, {"account_id": "2000"}],
        "proposed_accounts": [
            {"account_id": "1100", "parent_id": "2100"},
            {"account_id": "2100", "parent_id": "1100"},
        ],
        "mappings": [{
            "old_account_id": "1000", "new_account_id": "1100",
            "effective_from": "2026-01-01", "status": "approved",
        }],
    })
    assert out["status"] == "validation_error"
    codes = {issue["code"] for issue in out["issues"]}
    assert {"account_hierarchy_cycle", "active_account_unmapped", "approved_mapping_missing_approver"} <= codes


@pytest.mark.asyncio
async def test_coa_impact_analysis_traces_dependencies():
    out = await FinanceCoAGovernanceBlock().process({
        "operation": "impact_analysis",
        "changed_account_ids": ["4000"],
        "dependencies": [
            {"dependency_id": "board-pack", "type": "report", "account_ids": ["4000"]},
            {"dependency_id": "cash-model", "type": "model", "account_ids": ["1000"]},
        ],
    })
    assert out["status"] == "success"
    assert out["impact_count"] == 1
    assert out["impacted_dependencies"][0]["dependency_id"] == "board-pack"


@pytest.mark.asyncio
async def test_mapping_resolution_requires_one_approved_effective_mapping():
    out = await FinanceCoAGovernanceBlock().process({
        "operation": "resolve_mapping", "old_account_id": "4000", "as_of": "2026-07-01",
        "mappings": [{"old_account_id": "4000", "new_account_id": "4100", "effective_from": "2026-01-01", "status": "proposed"}],
    })
    assert out["status"] == "dependency_required"
    assert out["candidate_count"] == 0
