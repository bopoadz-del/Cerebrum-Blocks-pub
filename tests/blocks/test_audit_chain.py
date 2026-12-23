"""Behavior tests for the audit_chain block (FinanceOps port).

Every assertion exercises tamper evidence: the full walk must catch a
tampered payload digest, a broken previous-hash link, and a doctored
chain hash — by name, per record.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text

from app.blocks.audit_chain import AuditChainBlock, _hash_blob

ROOT = Path(__file__).resolve().parents[2]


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
    await _call(chain, "log_action", principal_id="u1", action_name="import", resource_type="report", resource_id="r-2")
    logs = await _call(chain, "list_logs", action_name="export")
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
        await _call(chain, "record_evidence", action_execution_id=f"e-{n}", action_type="post", principal_id="u1", project_id=project, payload={"n": n})
    assert "no field 'project_id'" in (await _call(chain, "verify_chain", project_id="p1"))["error"], "it is the whole chain or nothing"
    verdict = await _call(chain, "verify_chain")
    assert verdict["verified"] is True and verdict["records_walked"] == 3
    listed = await _call(chain, "list_evidence", project_id="p1", action_type="post")
    assert [e["action_execution_id"] for e in listed["evidence"]] == ["e-0", "e-2"]


@pytest.mark.asyncio
async def test_both_audit_blocks_write_one_chain(chain):
    from app.blocks.audit import AuditBlock

    await _record(chain, "e-1")
    audit = AuditBlock(None, {"database": chain.trail().engine})
    logged = await audit.process({"event": "login"}, {"user_id": "u1", "tenant_id": "t1"})
    assert logged["entry"]["number"] == 2
    assert (await _call(chain, "verify_chain"))["records_walked"] == 2
    assert [e["action"] for e in (await _call(chain, "list_logs"))["logs"]] == ["login"]


@pytest.mark.asyncio
async def test_evidence_says_what_was_not_given(chain):
    """Without a payload the record held the hash of an empty one, as if the action had been given {}."""
    who = {"action_execution_id": "e-1", "action_type": "journal_post", "principal_id": "u1"}
    nothing = await _call(chain, "record_evidence", **who)
    assert nothing["status"] == "error" and "payload or result" in nothing["error"]
    given = (await _call(chain, "record_evidence", **who, payload={"amount": "10.00"}))["record"]
    assert given["payload_hash"] == _hash_blob({"amount": "10.00"}) and given["result_hash"] is None
    empty = (await _call(chain, "record_evidence", **who, result={}))["record"]
    assert empty["payload_hash"] is None and empty["result_hash"] == _hash_blob({})
    assert len((await _call(chain, "list_evidence"))["evidence"]) == 2 and (await _call(chain, "verify_chain"))["verified"] is True


@pytest.fixture(scope="module")
def alone(tmp_path_factory):
    """The two folders side by side in a product, asked in a process of their own that has nothing of the Store."""
    vendor = tmp_path_factory.mktemp("product") / "vendor"
    for name in ("audit", "audit_chain"):
        shutil.copytree(ROOT / "block_registry" / name, vendor / name, ignore=shutil.ignore_patterns("__pycache__"))
    return vendor


def _asked(vendor, *calls):
    ask = ("import json, sys; sys.path.insert(0, sys.argv[1]); from block import run; "
           "print(json.dumps([run(**call) for call in json.load(sys.stdin)])); assert not [m for m in sys.modules if m.split('.')[0] == 'app']")
    done = subprocess.run([sys.executable, "-I", "-c", ask, str(vendor / "audit_chain")], input=json.dumps(calls), capture_output=True,
                          text=True, cwd=vendor.parent, timeout=100, check=False)
    return json.loads(done.stdout) if done.returncode == 0 else done.stderr


@pytest.mark.parametrize("customer,sent,hashed", [
    ("yard", {"action_execution_id": "run-1", "action_type": "journal.post", "payload": {"total": "12.50"}}, ("payload_hash", {"total": "12.50"})),
    ("مدرسة", {"action_execution_id": "7", "action_type": "mark.write", "result": [1, None, "تم"]}, ("result_hash", [1, None, "تم"])),
])
def test_it_runs_beside_the_audit_block_without_the_store(alone, tmp_path, customer, sent, hashed):
    """It stopped at "No module named 'app'"."""
    program = {"database_url": f"sqlite:///{(tmp_path / 'a.db').as_posix()}", "tenant_id": customer}
    first, second, listed, proof = _asked(
        alone, *([{**program, "action": "record_evidence", "principal_id": "7", "input": sent}] * 2),
        {**program, "action": "list_evidence"}, {**program, "action": "verify_chain"})
    assert first["status"] == second["status"] == "success" and first["record"][hashed[0]] == _hash_blob(hashed[1])
    assert second["record"]["previous_hash"] == first["record"]["chain_hash"]
    assert listed["evidence"] == [first["record"], second["record"]] and proof["verified"] is True and proof["records_walked"] == 2


def test_without_the_audit_blocks_folder_it_says_what_is_missing(alone, tmp_path):
    shutil.copytree(alone / "audit_chain", tmp_path / "vendor" / "audit_chain")
    assert "put the audit block's folder at" in _asked(tmp_path / "vendor", {"action": "verify_chain"})
    card = json.loads((alone / "audit_chain" / "block.json").read_text("utf-8"))
    assert card["requires"] == ["audit"]


@pytest.mark.asyncio
@pytest.mark.parametrize("sent,said", [
    ({"payloads": {"a": 1}}, "no field 'payloads'"), ({"payload": {"a": 1}, "results": 5}, "no field 'results'"),
    ({"payload": None, "result": None}, "payload or result"), ({}, "payload or result"),
])
async def test_evidence_of_nothing_or_under_a_misspelt_name_is_refused(chain, sent, said):
    out = await _call(chain, "record_evidence", action_execution_id="e-1", action_type="post", principal_id="u1", **sent)
    assert out["status"] == "error" and said in out["error"]
    assert (await _call(chain, "list_evidence"))["evidence"] == []
