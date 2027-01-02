"""A setting is read when it is used: an empty or wrong one never breaks the import, and a change is seen."""
from __future__ import annotations

import asyncio
import importlib
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
SETTINGS = {"SMTP_PORT": "", "MAX_PIPELINE_STEPS": "", "WORKFLOW_STEP_TIMEOUT": ""}


@pytest.mark.parametrize("value", ["", "   ", "five"])
def test_an_empty_or_wrong_setting_does_not_break_the_import(value):
    env = {**__import__('os').environ, "ENV": "test", **{k: value for k in SETTINGS}}
    code = "import app.blocks.notification, app.blocks.workflow; print('imported')"
    done = subprocess.run([sys.executable, "-c", code], cwd=ROOT, env=env, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0 and "imported" in done.stdout, done.stderr[-2000:]


def _pipeline(n):
    return {"action": "run", "pipeline": {"steps": [{"id": f"s{i}", "block": "noop"} for i in range(n)]}}


@pytest.mark.parametrize("cap, steps, refused", [("2", 3, True), ("5", 3, False)])
def test_the_step_cap_is_read_at_use(monkeypatch, cap, steps, refused):
    from app.blocks.workflow import WorkflowBlock

    block = WorkflowBlock()
    monkeypatch.setenv("MAX_PIPELINE_STEPS", cap)  # after the block is made: it is read when used
    errors = block._check_definition(_pipeline(steps)["pipeline"], 10)
    assert any(f"Max {cap} steps" in e for e in errors) is refused, errors


@pytest.mark.parametrize("given", ["", None])
def test_an_empty_setting_is_the_fallback(monkeypatch, given):
    from app.blocks.workflow import WorkflowBlock

    if given is None:
        monkeypatch.delenv("WORKFLOW_STEP_TIMEOUT", raising=False)
    else:
        monkeypatch.setenv("WORKFLOW_STEP_TIMEOUT", given)
    assert WorkflowBlock()._whole("default_timeout", "WORKFLOW_STEP_TIMEOUT", 60) == 60


def test_a_wrong_number_is_refused_at_use(monkeypatch):
    from app.blocks.workflow import WorkflowBlock

    monkeypatch.setenv("MAX_PIPELINE_STEPS", "many")
    with pytest.raises(ValueError, match="MAX_PIPELINE_STEPS"):
        WorkflowBlock()._whole("max_pipeline_steps", "MAX_PIPELINE_STEPS", 20)


@pytest.mark.parametrize("port", ["twenty-five", "2 5"])
def test_a_wrong_smtp_port_is_told_when_mail_is_sent(monkeypatch, port):
    from app.blocks.notification import NotificationBlock

    monkeypatch.setenv("SMTP_PORT", port)
    monkeypatch.delenv("SENDGRID_API_KEY", raising=False)
    block = NotificationBlock(config={"smtp_host": "mail.invalid", "sendgrid_api_key": ""})
    told = asyncio.run(block._send_email({"to": "a@b.test", "message": "hi"}))
    assert told["sent"] is False and "SMTP port is no number" in told["error"], told


@pytest.mark.parametrize("given, refused", [(0.5, False), (2.5, False), (True, True), ("30", True)])
def test_a_callers_timeout_is_checked_as_given(monkeypatch, given, refused):
    from app.blocks.workflow import WorkflowBlock

    monkeypatch.delenv("WORKFLOW_STEP_TIMEOUT", raising=False)
    block = WorkflowBlock(config={"default_timeout": given})
    timeout = block._whole("default_timeout", "WORKFLOW_STEP_TIMEOUT", 60)
    assert timeout is given
    said = block._check_definition({"steps": [{"block": "memory"}]}, timeout)
    assert ("timeout must be a positive number of seconds" in said) is refused


@pytest.mark.parametrize("given", ["", None])
def test_an_empty_smtp_port_sends_on_587(monkeypatch, given):
    from app.blocks.notification import NotificationBlock

    if given is None:
        monkeypatch.delenv("SMTP_PORT", raising=False)
    else:
        monkeypatch.setenv("SMTP_PORT", given)
    block = NotificationBlock(config={"smtp_host": "mail.invalid", "sendgrid_api_key": "", "smtp_port": None})
    seen = {}

    async def smtp_send(channel, data, **how):
        seen.update(how)
        return {"status": "success", "sent": True}

    monkeypatch.setattr(block, "_smtp_send", smtp_send)
    told = asyncio.run(block._send_email({"to": "a@b.test", "message": "hi"}))
    assert told["sent"] is True and seen["port"] == 587 and seen["scheme"] == "smtp", (told, seen)


@pytest.mark.parametrize("given", ["", None])
def test_an_empty_step_cap_is_twenty(monkeypatch, given):
    from app.blocks.workflow import WorkflowBlock

    if given is None:
        monkeypatch.delenv("MAX_PIPELINE_STEPS", raising=False)
    else:
        monkeypatch.setenv("MAX_PIPELINE_STEPS", given)
    block = WorkflowBlock()
    assert block._whole("max_pipeline_steps", "MAX_PIPELINE_STEPS", 20) == 20
    assert not block._check_definition(_pipeline(20)["pipeline"], 10)
    assert any("Max 20 steps" in e for e in block._check_definition(_pipeline(21)["pipeline"], 10))
