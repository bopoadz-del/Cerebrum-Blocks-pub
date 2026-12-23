"""A signed block that the Store's own list leaves out cannot be used by its name."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
FOUR = ("connector_messaging", "connector_sheet_write", "workflow_scheduler", "memory_thread")


def _run(name):
    spec = importlib.util.spec_from_file_location("adapter_" + name, ROOT / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.run


def test_every_listed_block_has_an_adapter_the_validator_admits():
    """Read as source: only what the validator's own scan says about the adapter counts here, not the signature."""
    import app.blocks as blocks
    from app.core.block_validation import BlockValidator

    validator, refused = BlockValidator(), {}
    for name in blocks._EXTENDED_BLOCK_DEFS:
        folder = ROOT / "block_registry" / name
        if folder.is_dir():
            reasons = [r for r in validator.validate_block(folder).reasons if r.startswith("implementation:")]
            if reasons:
                refused[name] = reasons
    assert refused == {}


@pytest.mark.parametrize("name,action", zip(FOUR, ("health",) * 4))
def test_the_four_answer_through_their_adapters(name, action, tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert _run(name)(action=action, input={})["status"] == "ok"


def test_messaging_sends_through_the_products_own_transport():
    sent = []
    answer = _run("connector_messaging")(
        action="send", input={"to": "+971500000001", "body": "Your visit is at 9"}, destination_allowlist=["+971500000001"],
        transport=lambda provider, request: sent.append(request) or {"message_id": "m-1"}, consent=lambda to, asked: True)
    assert answer["status"] == "ok" and answer["data"]["message_id"] == "m-1" and len(sent) == 1
    refused = _run("connector_messaging")(action="send", input={"to": "+971500000002", "body": "x"}, destination_allowlist=["+971500000001"])
    assert refused["status"] == "refused"


@pytest.mark.parametrize("response,status", [({"updatedCells": 1}, "ok"), (None, "failed"), ({}, "failed"), ({"error": "no access"}, "failed")])
def test_a_sheet_write_counts_only_when_the_provider_confirms_it(response, status):
    run, sheet = _run("connector_sheet_write"), "sheet-1"
    diff = run(action="diff", input={"target": sheet, "updates": [{"row_key": "r1", "column": "Hours", "value": 5, "type": "number"}]})["data"]
    answer = run(action="commit", input={k: diff[k] for k in ("target", "stage_id", "staged_updates")}, target_allowlist=[sheet],
                 transport=lambda provider, request: response, consent=lambda target, asked: True)
    assert answer["status"] == status, answer
