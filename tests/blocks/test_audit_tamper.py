"""audit: a logged entry must be on the tamper-evident chain.

Regression: `log` wrote only to ledger["logs"] while verify_chain walked
ledger["evidence"], so a changed log entry was never caught and a log-only
tenant verified vacuously (records_walked=0, verified=True).
"""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from app.blocks.audit import AuditBlock


@pytest.fixture(autouse=True)
def _own_place(tmp_path, monkeypatch):
    """The entries were kept in memory; they are saved now, here in a folder of the test's own."""
    monkeypatch.setenv("DATA_DIR", str(tmp_path))


def _behind_its_back(b, tenant, number, change, **values):
    with b.trail().engine.begin() as db:
        done = db.execute(text(f"{change} WHERE tenant_id = :t AND number = :n"), {"t": tenant, "n": number, **values})
        assert done.rowcount == 1


def _run(coro):
    return asyncio.run(coro)


def _tenant():
    return f"t-{uuid.uuid4().hex[:8]}"


def _log(b, tenant, user_id, **data):
    """Who it was and for which customer are the program's words, beside the input."""
    return _run(b.process({**data}, {"action": "log", "tenant_id": tenant, "user_id": user_id}))


def _verify(b, tenant):
    return _run(b.process({}, {"action": "verify_chain", "tenant_id": tenant}))


def test_logged_entries_are_walked_not_vacuous():
    b, t = AuditBlock(), _tenant()
    _log(b, t, event="login", user_id="u1")
    _log(b, t, event="read", user_id="u1", resource_id="doc-9")
    v = _verify(b, t)
    assert v["verified"] is True, v
    assert v["records_walked"] == 2, v  # was 0 before the fix


def test_changed_log_entry_is_caught():
    b, t = AuditBlock(), _tenant()
    _log(b, t, event="login", user_id="u1")
    _log(b, t, event="transfer", user_id="u1", details={"amount": 100})
    assert _verify(b, t)["verified"] is True
    # Tamper: rewrite a stored log entry's content in place.
    _behind_its_back(b, t, 2, "UPDATE audit_trail_entries SET details = :d", d=json.dumps({"amount": 1_000_000}))
    v = _verify(b, t)
    assert v["verified"] is False, v
    assert any("content changed" in viol["error"] for viol in v["violations"]), v


def test_removed_log_entry_is_caught():
    b, t = AuditBlock(), _tenant()
    _log(b, t, event="login", user_id="u1")
    _log(b, t, event="delete", user_id="u1", resource_id="doc-9")
    assert _verify(b, t)["verified"] is True
    _behind_its_back(b, t, 2, "DELETE FROM audit_trail_entries")
    v = _verify(b, t)
    assert v["verified"] is False, v
    assert any("removed" in viol["error"] for viol in v["violations"]), v


def test_untampered_chain_still_verifies():
    b, t = AuditBlock(), _tenant()
    for i in range(5):
        _log(b, t, event=f"e{i}", user_id="u1")
    v = _verify(b, t)
    assert v["verified"] is True and v["records_walked"] == 5, v


def test_query_and_stats_still_work():
    b, t = AuditBlock(), _tenant()
    _log(b, t, event="login", user_id="u1", category="auth")
    _log(b, t, event="read", user_id="u1", category="data_access")
    q = _run(b.process({"category": "auth"}, {"action": "query", "tenant_id": t}))
    assert q["status"] == "success" and q["count"] == 1, q
    s = _run(b.process({}, {"action": "get_stats", "tenant_id": t}))
    assert s["log_count"] == s["entry_count"] == 2 and s["evidence_count"] == 0, s  # evidence_count said 2 when there was no evidence
