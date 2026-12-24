"""Finance cluster: CoA lifecycle gate."""

from __future__ import annotations

import asyncio

from app.blocks.finance_coa_governance import FinanceCoAGovernanceBlock


def _run(block, **data):
    return asyncio.run(block.process(dict(data), params={}))


GOOD_ACCOUNTS = [
    {"account_id": "1000", "parent_id": None, "name": "Assets"},
    {"account_id": "1100", "parent_id": "1000", "name": "Cash"},
]

# -- CoA lifecycle ---------------------------------------------------------


def test_coa_lifecycle_draft_propose_approve_activates():
    block = FinanceCoAGovernanceBlock()
    draft = _run(
        block,
        operation="create_draft",
        coa_id="acme",
        requester="fp&a_manager",
        accounts=GOOD_ACCOUNTS,
    )
    assert draft["status"] == "success"
    assert draft["status_of_draft"] == "draft"
    assert draft["version"] == 1

    proposed = _run(block, operation="propose_activation", draft_id=draft["draft_id"])
    assert proposed["approval_required"] is True

    approved = _run(
        block,
        operation="approve_activation",
        draft_id=draft["draft_id"],
        approver="controller",
    )
    assert approved["status"] == "success"
    assert approved["version"] == 1

    state = _run(block, operation="state")
    assert state["active"]["acme"]["version"] == 1
    assert state["active"]["acme"]["approved_by"] == "controller"


def test_coa_self_approval_is_refused():
    block = FinanceCoAGovernanceBlock()
    draft = _run(
        block,
        operation="create_draft",
        coa_id="acme",
        requester="fp&a_manager",
        accounts=GOOD_ACCOUNTS,
    )
    _run(block, operation="propose_activation", draft_id=draft["draft_id"])
    out = _run(
        block,
        operation="approve_activation",
        draft_id=draft["draft_id"],
        approver="fp&a_manager",
    )
    assert out["status"] == "validation_error"
    assert "self_approval refused" in out["error"]


def test_coa_approval_without_proposal_is_refused():
    block = FinanceCoAGovernanceBlock()
    draft = _run(
        block,
        operation="create_draft",
        coa_id="acme",
        requester="fp&a_manager",
        accounts=GOOD_ACCOUNTS,
    )
    out = _run(
        block,
        operation="approve_activation",
        draft_id=draft["draft_id"],
        approver="controller",
    )
    assert out["status"] == "validation_error"
    assert "propose_activation first" in out["error"]


def test_coa_draft_with_broken_hierarchy_is_refused():
    block = FinanceCoAGovernanceBlock()
    out = _run(
        block,
        operation="create_draft",
        coa_id="acme",
        requester="fp&a_manager",
        accounts=[
            {"account_id": "1100", "parent_id": "9999", "name": "Orphan"},
        ],
    )
    assert out["status"] == "validation_error"
    assert "draft refused by validation" in out["error"]


def test_coa_versioning_archives_previous():
    block = FinanceCoAGovernanceBlock()
    d1 = _run(
        block,
        operation="create_draft",
        coa_id="acme",
        requester="fp&a_manager",
        accounts=GOOD_ACCOUNTS,
    )
    _run(block, operation="propose_activation", draft_id=d1["draft_id"])
    _run(
        block,
        operation="approve_activation",
        draft_id=d1["draft_id"],
        approver="controller",
    )
    d2 = _run(
        block,
        operation="create_draft",
        coa_id="acme",
        requester="fp&a_manager",
        accounts=GOOD_ACCOUNTS
        + [{"account_id": "1200", "parent_id": "1000", "name": "Receivables"}],
    )
    assert d2["version"] == 2
    _run(block, operation="propose_activation", draft_id=d2["draft_id"])
    approved = _run(
        block,
        operation="approve_activation",
        draft_id=d2["draft_id"],
        approver="cfo",
    )
    assert approved["archived_previous"] is True
    assert approved["previous_version"] == 1
