"""Smart orchestrator tests — routing and bad-input guards."""
from __future__ import annotations

import asyncio
import os

os.environ.setdefault("ENV", "test")

from app.blocks.smart_orchestrator import SmartOrchestratorBlock


def _run(coro):
    return asyncio.run(coro)


# ---------------------------------------------------------------------------
# Bad-input guards: an empty/blank message with no file signal previously
# returned status success with an empty action_queue — success on nothing.
# ---------------------------------------------------------------------------

def test_refuses_empty_payload():
    b = SmartOrchestratorBlock()
    assert _run(b.process({}))["status"] == "error"


def test_refuses_whitespace_message():
    b = SmartOrchestratorBlock()
    assert _run(b.process({"user_message": "   "}))["status"] == "error"


def test_refuses_non_dict_input():
    b = SmartOrchestratorBlock()
    assert _run(b.process(12345))["status"] == "error"
    assert _run(b.process(None))["status"] == "error"


def test_refuses_blank_string_input():
    b = SmartOrchestratorBlock()
    assert _run(b.process("   "))["status"] == "error"


def test_orchestrates_a_real_message():
    """does-its-job: a real multi-step request yields a non-empty action queue."""
    b = SmartOrchestratorBlock()
    r = _run(b.process({"user_message": "summarize this document and translate it to french"}))
    assert r["status"] == "success"
    assert isinstance(r.get("action_queue"), list) and len(r["action_queue"]) >= 1


def test_file_only_orchestration_still_allowed():
    """A file signal with no message is NOT refused (not success-on-nothing)."""
    b = SmartOrchestratorBlock()
    r = _run(b.process({"file_path": "report.pdf"}))
    # Either it routes file-based actions or reports no match — but it must not
    # be refused for lack of a message, since a file was provided.
    assert r.get("status") == "success"
