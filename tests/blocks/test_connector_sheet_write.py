"""Tests for the connector_sheet_write block.

Exercise the pre-write diff / separate commit contract (G8), the typed-only
rule, the egress deny path with its audit row (G2), fail-closed refusals (G3),
the row-span stable locator and the trace convention (G1). Gutting ``process``
to a plausible success turns these RED (certify control-delete bar).
"""

import asyncio

import pytest

from app.blocks.connector_sheet_write import (
    ConnectorSheetWriteBlock,
    EGRESS_CLASS,
)

_UPDATES = [
    {"row_key": "r-1", "column": "status", "value": "done", "type": "string"},
    {"row_key": "r-1", "column": "qty", "value": 5, "type": "number"},
]


def _result(block, input_data, params):
    return asyncio.run(block.execute(input_data, params))["result"]


def _staged(block, target="sheetA", current=None):
    res = _result(
        block,
        {"target": target, "updates": _UPDATES, "current": current or {}},
        {"action": "diff"},
    )
    return res["data"]["stage_id"], res["data"]["staged_updates"]


# -- diff ------------------------------------------------------------------


def test_diff_previews_changes_and_writes_nothing():
    block = ConnectorSheetWriteBlock()
    res = _result(
        block,
        {"target": "sheetA", "updates": _UPDATES, "current": {"r-1/status": "open"}},
        {"action": "diff"},
    )
    assert res["status"] == "ok"
    assert res["data"]["stage_id"].startswith("stage:")
    status_change = next(c for c in res["data"]["changes"] if c["column"] == "status")
    assert status_change["old"] == "open"
    assert status_change["new"] == "done"
    assert status_change["changed"] is True
    # A diff writes no row.
    assert res["data"]["no_span"] == "no row was written"
    assert block.trace_events()[-1]["call"] == "diff"


def test_diff_refuses_untyped_write():
    block = ConnectorSheetWriteBlock()
    res = _result(
        block,
        {"target": "sheetA", "updates": [{"row_key": "r1", "column": "c", "value": "x"}]},
        {"action": "diff"},
    )
    assert res["status"] == "failed"
    assert "type" in res["reason"]


def test_diff_refuses_type_mismatch():
    block = ConnectorSheetWriteBlock()
    res = _result(
        block,
        {"target": "sheetA", "updates": [{"row_key": "r1", "column": "c", "value": 5, "type": "string"}]},
        {"action": "diff"},
    )
    assert res["status"] == "failed"
    assert "does not match" in res["reason"]


@pytest.mark.parametrize(
    "value,declared,ok",
    [
        ("text", "string", True),
        (3.5, "number", True),
        (True, "boolean", True),
        ("2026-12-23", "date", True),
        ("not-a-date", "date", False),
        (1, "boolean", False),
    ],
)
def test_typed_values_are_enforced(value, declared, ok):
    block = ConnectorSheetWriteBlock()
    res = _result(
        block,
        {"target": "sheetA", "updates": [{"row_key": "r1", "column": "c", "value": value, "type": declared}]},
        {"action": "diff"},
    )
    assert (res["status"] == "ok") is ok


# -- commit: diff-before-commit + egress gates -----------------------------


def test_commit_refuses_stale_stage():
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["sheetA"]})
    block.wire_consent_hook(lambda target, payload: True)
    block.wire_transport(lambda provider, request: {"ok": True})
    _, staged = _staged(block)
    res = _result(
        block,
        {"target": "sheetA", "stage_id": "stage:bogus", "staged_updates": staged},
        {"action": "commit"},
    )
    assert res["status"] == "refused"
    assert "stage_id" in res["reason"]


def test_commit_denied_by_empty_allowlist_writes_audit():
    block = ConnectorSheetWriteBlock()
    stage_id, staged = _staged(block)
    res = _result(
        block,
        {"target": "sheetA", "stage_id": stage_id, "staged_updates": staged},
        {"action": "commit"},
    )
    assert res["status"] == "refused"
    assert res["data"]["decision"] == "DENIED"
    audit = block.audit_records()
    assert len(audit) == 1 and audit[0]["action"] == "commit"
    assert audit[0]["target_fingerprint"].startswith("target:")
    assert "sheetA" not in str(audit[0])


def test_commit_refused_without_consent():
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["sheetA"]})
    stage_id, staged = _staged(block)
    res = _result(
        block,
        {"target": "sheetA", "stage_id": stage_id, "staged_updates": staged},
        {"action": "commit"},
    )
    assert res["status"] == "refused"
    assert "consent" in res["reason"]


def test_commit_fails_closed_without_transport():
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["sheetA"]})
    block.wire_consent_hook(lambda target, payload: True)
    stage_id, staged = _staged(block)
    res = _result(
        block,
        {"target": "sheetA", "stage_id": stage_id, "staged_updates": staged},
        {"action": "commit"},
    )
    assert res["status"] == "failed"
    assert "transport" in res["reason"]


def test_commit_happy_path_emits_row_span():
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["re:sheet.*"]})
    block.wire_consent_hook(lambda target, payload: True)
    captured = {}
    block.wire_transport(lambda provider, request: captured.update(request) or {"updatedCells": 2})
    stage_id, staged = _staged(block)
    res = _result(
        block,
        {"target": "sheetA", "stage_id": stage_id, "staged_updates": staged},
        {"action": "commit"},
    )
    assert res["status"] == "ok"
    assert res["data"]["written"] == 2
    assert res["data"]["rows"] == 1
    span = res["data"]["spans"][0]
    assert span["kind"] == "row"
    assert span["locator"] == "sheet:sheetA/row:r-1"
    # the transport received the typed cells, keyed by the stable row_key
    assert captured["data"][0]["row_key"] == "r-1"
    event = block.trace_events()[-1]
    assert event["egress_class"] == EGRESS_CLASS
    assert event["consent_decision"] == "granted"


def test_commit_rejects_free_text_staged_updates():
    # A commit cannot smuggle an untyped write past the typed gate.
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["sheetA"]})
    block.wire_consent_hook(lambda target, payload: True)
    block.wire_transport(lambda provider, request: {"ok": True})
    res = _result(
        block,
        {
            "target": "sheetA",
            "stage_id": "stage:whatever",
            "staged_updates": [{"row_key": "r1", "column": "c", "value": "free text"}],
        },
        {"action": "commit"},
    )
    assert res["status"] == "failed"


def test_unknown_provider_and_action_fail_closed():
    block = ConnectorSheetWriteBlock(config={"provider": "nonesuch"})
    res = _result(block, {"target": "s", "updates": _UPDATES}, {"action": "diff"})
    assert res["status"] == "failed"
    assert "unsupported provider" in res["reason"]

    block2 = ConnectorSheetWriteBlock()
    res2 = _result(block2, {}, {"action": "frobnicate"})
    assert res2["status"] == "failed"
    assert "unknown action" in res2["reason"]


def test_health_reports_wiring_without_writing():
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["sheetA"]})
    res = _result(block, {}, {"action": "health"})
    assert res["status"] == "ok"
    assert res["data"]["provider"] == "google_sheets"
    assert res["data"]["transport_wired"] is False
    assert res["data"]["allowlist_size"] == 1


def _commit(answer):
    block = ConnectorSheetWriteBlock(config={"target_allowlist": ["sheetA"]})
    block.wire_consent_hook(lambda target, payload: True)
    block.wire_transport(lambda provider, request: answer)
    stage_id, staged = _staged(block)
    return block, _result(block, {"target": "sheetA", "stage_id": stage_id, "staged_updates": staged}, {"action": "commit"})


@pytest.mark.parametrize("answer", [
    {"ok": False}, {"success": False}, {"status": "failed"}, {"status": "rejected by the owner"}, {"message": "try later"}, {"ok": "no"}, {"ok": 1}, {"ok": None},
    {"updatedCells": 0}, {"updatedCells": 1}, {"updatedCells": True}, {"updatedCells": "2"}, {"ok": True, "updatedCells": 1}, {"ok": False, "updatedCells": 2},
    {"ok": True, "error": "quota"}, {"ok": True, "errors": ["row r-1"]}, {}, None, [], "ok", True,
])
def test_what_is_not_a_confirmation_is_not_a_write(answer):
    """{"ok": False}, {"success": False} and a status in words were all answered "written": 2."""
    block, res = _commit(answer)
    assert res["status"] == "failed" and "did not confirm the write" in res["reason"]
    assert res["data"]["no_span"] == "no row was written" and "written" not in res["data"]
    assert block.trace_events()[-1]["result"] == "failed"


@pytest.mark.parametrize("answer", [{"ok": True}, {"updatedCells": 2}, {"ok": True, "updatedCells": 2, "error": None}, {"ok": True, "revision": 7}])
def test_a_confirmation_is_a_write(answer):
    _, res = _commit(answer)
    assert res["status"] == "ok" and res["data"]["written"] == 2 and res["data"]["provider_response"] == answer


@pytest.mark.parametrize("answer,fine", [
    ({"ok": True, "status": "partial"}, False), ({"ok": True, "status": "failed"}, False), ({"updatedCells": 2, "status": "Error"}, False), ({"ok": True, "state": "pending"}, False),
    ({"ok": True, "status": 207}, False), ({"ok": True, "status_code": "500"}, False), ({"ok": True, "success": False}, False), ({"ok": True, "failed": ["r-1"]}, False), ({"ok": True, "status": False}, False),
    ({"ok": True, "status": "OK"}, True), ({"updatedCells": 2, "status": 200}, True), ({"ok": True, "failed": [], "status": "completed"}, True), ({"ok": True, "status": None, "success": True}, True)])
def test_ok_beside_a_status_that_says_otherwise_is_no_written_sheet(answer, fine):
    from app.blocks.connector_sheet_write import _confirmed

    assert _confirmed(answer, 2) is fine
