"""Behavior tests for the audit_chain block (FinanceOps port).

Every assertion exercises tamper evidence: the full walk must catch a
tampered payload digest, a broken previous-hash link, and a doctored
chain hash — by name, per record.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import text

from app.blocks.audit_chain import AuditChainBlock, _hash_blob


@pytest.fixture()
def chain(tmp_path):
    return AuditChainBlock(None, {"database": f"sqlite:///{(tmp_path / 'audit.db').as_posix()}"})


def _rewrite(chain, number, **columns):
    """Change a stored record behind the block's back. It was in memory; it is in a database now."""
    with chain.trail().engine.begin() as db:
        for column, value in columns.items():
            assert db.execute(text(f"UPDATE audit_trail_entries SET {column} = :v WHERE number = :n"), {"v": value, "n": number}).rowcount == 1


async def _call(chain, action, tenant="t1", **data):
    envelope = await chain.execute({**data, "tenant_id": tenant}, {"action": action})
    return envelope["result"]


async def _record(chain, exec_id="e-1", payload=None, result=None):
    return await _call(
        chain, "record_evidence",
        action_execution_id=exec_id, action_type="journal_post",
        principal_id="u1", payload=payload or {"amount": 10},
        result=result or {"ok": True},
    )


@pytest.mark.asyncio
async def test_clean_chain_verifies(chain):
    await _record(chain, "e-1")
    await _record(chain, "e-2", payload={"amount": 20})
    verdict = await _call(chain, "verify_chain")
    assert verdict["status"] == "success"
    assert verdict["verified"] is True
    assert verdict["records_walked"] == 2
    assert verdict["violations"] == []


@pytest.mark.asyncio
async def test_tampered_payload_digest_is_detected(chain):
    await _record(chain, "e-1")
    second = (await _record(chain, "e-2", payload={"amount": 20}))["record"]
    assert second["payload_hash"] == _hash_blob({"amount": 20})
    _rewrite(chain, 2, details=json.dumps({"payload_hash": _hash_blob({"amount": 999999}), "result_hash": second["result_hash"]}))
    verdict = await _call(chain, "verify_chain")
    assert verdict["verified"] is False
    assert any("chain_hash mismatch" in v["error"] for v in verdict["violations"])
    assert any(v["record"] == second["id"] for v in verdict["violations"])


@pytest.mark.asyncio
async def test_broken_previous_link_is_detected(chain):
    await _record(chain, "e-1")
    await _record(chain, "e-2")
    _rewrite(chain, 2, previous_hash="0" * 64)
    verdict = await _call(chain, "verify_chain")
    assert verdict["verified"] is False
    assert any("previous_hash linkage broken" in v["error"] for v in verdict["violations"])


@pytest.mark.asyncio
async def test_doctored_chain_hash_is_detected(chain):
    await _record(chain, "e-1")
    _rewrite(chain, 1, hash="f" * 64)
    verdict = await _call(chain, "verify_chain")
    assert verdict["verified"] is False
    assert any("chain_hash mismatch" in v["error"] for v in verdict["violations"])


@pytest.mark.asyncio
async def test_missing_required_fields_are_refused(chain):
    result = await _call(chain, "record_evidence")
    assert result["status"] == "error"
    assert "missing" in result["error"]


@pytest.mark.asyncio
async def test_log_action_and_filters(chain):
    await _call(chain, "log_action", principal_id="u1", action_name="export", resource_type="report", resource_id="r-1", status="ok")
    envelope = await chain.execute(
        {"tenant_id": "t1", "action": "export"},
        {"action": "list_logs"},
    )
    logs = envelope["result"]
    assert logs["status"] == "success"
    assert len(logs["logs"]) == 1
    assert logs["logs"][0]["resource_id"] == "r-1"


@pytest.mark.asyncio
async def test_a_log_without_who_or_what_is_refused_and_leaves_nothing(chain):
    for data in ({}, {"principal_id": "u1"}, {"action_name": "export"}, {"principal_id": " ", "action_name": "export"}):
        assert (await _call(chain, "log_action", **data))["status"] == "error"
    assert (await _call(chain, "list_logs"))["logs"] == []
    assert (await _call(chain, "verify_chain"))["status"] == "error", "nothing recorded is not a verified chain"


@pytest.mark.asyncio
async def test_one_projects_records_are_verified_on_the_whole_chain(chain):
    """Asked for one project it walked that project's records alone, and called their untouched links broken."""
    for n, project in enumerate(("p1", "p2", "p1")):
        await _call(chain, "record_evidence", action_execution_id=f"e-{n}", action_type="post", principal_id="u1", project_id=project)
    verdict = await _call(chain, "verify_chain", project_id="p1")
    assert verdict["verified"] is True and verdict["records_walked"] == 3
    listed = await _call(chain, "list_evidence", project_id="p1", action_type="post")
    assert [e["action_execution_id"] for e in listed["evidence"]] == ["e-0", "e-2"]


@pytest.mark.asyncio
async def test_both_audit_blocks_write_one_chain(chain):
    from app.blocks.audit import AuditBlock

    await _record(chain, "e-1")
    audit = AuditBlock(None, {"database": chain.trail().engine})
    logged = await audit.process({"event": "login", "user_id": "u1", "tenant_id": "t1"})
    assert logged["entry"]["number"] == 2
    assert (await _call(chain, "verify_chain"))["records_walked"] == 2
    assert [e["action"] for e in (await _call(chain, "list_logs"))["logs"]] == ["login"]
