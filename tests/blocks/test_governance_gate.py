"""Governance gate: nothing passes without an approval that somebody else gave."""
from __future__ import annotations

import asyncio
import importlib.util
import json
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

os.environ.setdefault("ENV", "test")

from app.blocks import governance_gate
from app.blocks.governance_gate import GovernanceGateBlock

ROOT = Path(__file__).resolve().parents[2]
WHAT = {"tenant_id": "t1", "action_type": "file_release", "target_id": "f1"}


@pytest.fixture(autouse=True)
def data_dir(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    return tmp_path


def adapter():
    spec = importlib.util.spec_from_file_location("adapter_governance_gate", ROOT / "block_registry" / "governance_gate" / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


def do(action, **words):
    """Through the adapter: a new block each time, as after a restart."""
    return adapter()(action=action, **{**WHAT, **words})


def no(action, says, **words):
    with pytest.raises(RuntimeError, match=says):
        do(action, **words)


@pytest.fixture
def clock(monkeypatch):
    at = {"now": 1000.0}
    monkeypatch.setattr(governance_gate, "_now", lambda: at["now"])
    return at


def _run(coro):
    return asyncio.run(coro)


def test_require_approved_refuses_without_request():
    b = GovernanceGateBlock()
    r = _run(b.process({"action": "require_approved", "tenant_id": "t1", "action_type": "budget_lock", "target_id": "b1"}))
    assert r["status"] == "refused"
    assert "approved request" in r["error"]


def test_full_approval_flow_then_allowed():
    b = GovernanceGateBlock()
    base = {"tenant_id": "t1", "action_type": "budget_lock", "target_id": "b1"}
    c = _run(b.process({"action": "create_request", **base, "requester_id": "alice"}))
    assert c["status"] == "ok"
    # self-approval refused
    s = _run(b.process({"action": "approve", **base, "approver_id": "alice"}))
    assert s["status"] == "error"
    assert "self-approval" in s["error"]
    # approver approves
    a = _run(b.process({"action": "approve", **base, "approver_id": "bob"}))
    assert a["status"] == "ok"
    # gate now passes
    r = _run(b.process({"action": "require_approved", **base}))
    assert r["status"] == "ok"
    assert r["result"]["approved"] is True


def test_pending_request_still_refuses():
    b = GovernanceGateBlock()
    base = {"tenant_id": "t1", "action_type": "scenario_publish", "target_id": "s1"}
    _run(b.process({"action": "create_request", **base, "requester_id": "alice"}))
    r = _run(b.process({"action": "require_approved", **base}))
    assert r["status"] == "refused"
    assert r["detail"]["status"] == "pending"


def test_duplicate_request_refused():
    b = GovernanceGateBlock()
    base = {"tenant_id": "t1", "action_type": "coa_activation", "target_id": "c1", "requester_id": "alice"}
    assert _run(b.process({"action": "create_request", **base}))["status"] == "ok"
    dup = _run(b.process({"action": "create_request", **base}))
    assert dup["status"] == "error"


def test_a_rejection_has_a_reason_and_is_the_end_of_that_request():
    do("create_request", requester_id="ann")
    no("reject", "reason", approver_id="ben")
    no("reject", "reason", approver_id="ben", reason="  ")
    no("reject", "of their own", approver_id="ann", reason="mine")
    told = do("reject", approver_id="ben", reason="the total is of last month")["request"]
    assert (told["status"], told["rejected_by"], told["reason"]) == ("rejected", "ben", "the total is of last month")
    no("require_approved", "rejected.*the total is of last month")
    no("approve", "is rejected; only a pending", approver_id="cem")
    no("reject", "is rejected; only a pending", approver_id="cem", reason="again")


def test_a_new_request_may_follow_and_the_newest_decides():
    first = do("create_request", requester_id="ann")["request"]["id"]
    do("approve", approver_id="ben")
    assert do("require_approved")["approved"] is True
    second = do("create_request", requester_id="ann")
    assert second["follows"] == {"request_id": first, "status": "approved"} and second["request"]["id"] != first
    no("require_approved", "pending")  # the earlier approval does not count any more
    no("approve", "not the newest", approver_id="ben", request_id=first)
    do("reject", approver_id="ben", reason="no")
    do("create_request", requester_id="ann")
    do("approve", approver_id="cem")
    assert do("require_approved")["request"]["approved_by"] == "cem"
    assert [r["status"] for r in do("list_requests")["requests"]] == ["approved", "rejected", "approved"]
    assert [r["reason"] for r in do("list_requests", status="rejected")["requests"]] == ["no"]


def test_an_approval_ends_when_its_time_is_over(clock):
    do("create_request", requester_id="ann", expires_in_seconds=60)
    clock["now"] = 1030.0
    do("approve", approver_id="ben")
    clock["now"] = 1059.9
    assert do("require_approved")["request"]["expires_at"] == 1060.0
    clock["now"] = 1060.0
    no("require_approved", "expired")
    do("create_request", requester_id="ann", expires_in_seconds="5")
    clock["now"] = 1066.0
    no("approve", "is expired", approver_id="ben")
    assert [(r["status"], r["was"]) for r in do("list_requests")["requests"]] == [("expired", "approved"), ("expired", "pending")]
    do("create_request", requester_id="ann")  # without a time it has no end
    clock["now"] = 9e9
    assert do("approve", approver_id="ben")["request"]["status"] == "approved"


@pytest.mark.parametrize("term,value", [("expires_in_seconds", 0), ("expires_in_seconds", "soon"), ("required_approvers", 0), ("required_approvers", 1.5),
                                        ("single_use", "yes"), ("expires_in_seconds", "1e999")])
def test_a_term_that_is_none_is_refused(term, value):
    no("create_request", term, requester_id="ann", **{term: value})
    assert do("list_requests")["requests"] == []


def test_a_single_use_is_used_up_by_one_of_many_at_once():
    do("create_request", requester_id="ann", single_use=True)
    do("approve", approver_id="ben")

    def passes(_):
        try:
            return do("require_approved")["approved"]
        except RuntimeError as refused:
            assert "used" in str(refused)
            return False

    with ThreadPoolExecutor(8) as many:
        assert sorted(many.map(passes, range(8))) == [False] * 7 + [True]
    do("create_request", requester_id="ann")
    no("require_approved", "pending")


def test_several_must_approve_each_another_and_never_the_one_who_asks():
    do("create_request", requester_id="Ann", required_approvers=2, details={"amount": "120.50", "currency": "KWD"})
    assert do("approve", approver_id="ben")["still_needed"] == 1
    no("require_approved", "pending")
    for again in ("ben", " BEN "):
        no("approve", "approved this request already", approver_id=again)
    for own in ("Ann", "ann ", "\uff21nn"):  # a space, a capital, a wide letter: still she
        no("approve", "self-approval", approver_id=own)
    told = do("approve", approver_id="cem")
    assert told["still_needed"] == 0 and [a["by"] for a in told["request"]["approvals"]] == ["ben", "cem"]
    assert do("require_approved")["request"]["details"] == {"amount": "120.50", "currency": "KWD"}


def test_the_products_terms_hold_and_the_gate_can_ask_for_more():
    asks = {"action": "create_request", "requester_id": "ann", **WHAT}
    block = GovernanceGateBlock(config={"required_approvers": 2})
    refused = asyncio.run(block.execute({**asks, "required_approvers": 1}))
    assert "set by the product" in refused["error"]
    assert asyncio.run(block.execute(asks))["result"]["request"]["required_approvers"] == 2
    do("create_request", requester_id="ann", target_id="f2")  # this one asked for one approver
    do("approve", approver_id="ben", target_id="f2")
    no("require_approved", "2 approvers; the request holds 1", target_id="f2", required_approvers=2)
    with pytest.raises(RuntimeError, match="beside the input"):
        adapter()(input={**asks, "target_id": "f3", "required_approvers": 1}, required_approvers=2)


def test_what_was_kept_before_there_were_terms_still_holds(data_dir):
    key = json.dumps(["t1", "file_release", "f1"])
    old = {"id": key, **WHAT, "requester_id": "ann", "status": "approved", "created_at": 1.0, "approved_by": "ben", "approved_at": 2.0}
    (data_dir / "kept").mkdir()
    db = sqlite3.connect(data_dir / "kept" / "governance_gate.db")
    db.execute("CREATE TABLE kept (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
    db.execute("INSERT INTO kept VALUES ('_requests', ?)", (json.dumps({key: old}),))
    db.commit()
    db.close()
    assert do("require_approved")["request"]["approved_by"] == "ben"
    assert do("require_approved", required_approvers=1)["approved"] is True
    assert do("create_request", requester_id="ann")["follows"]["request_id"] == key


@pytest.mark.parametrize("wrong", [None, "", " ", True, ["f1"], {"a": 1}])
def test_a_target_that_is_none_passes_nothing(wrong):
    for action, more in (("create_request", {"requester_id": "ann"}), ("approve", {"approver_id": "ben"}), ("require_approved", {})):
        with pytest.raises(RuntimeError, match="target_id"):
            adapter()(input={**WHAT, "target_id": wrong, "action": action, **more})
