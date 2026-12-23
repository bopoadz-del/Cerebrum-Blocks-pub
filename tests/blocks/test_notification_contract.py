"""Notification contract: the MCP channel resolves sibling blocks standalone
and reports their refusal honestly; every action passes the block's own
output contract; the email channel's SMTP path actually delivers (stdlib,
TLS-enforced); malformed input is refused.
"""

import secrets
import sys
import time

import pytest

from app.blocks.notification import NotificationBlock
from tests.blocks.test_notification_delivery import smtp_sink  # noqa: F401  (fixture)


@pytest.fixture
def standalone(monkeypatch):
    """The Store container: the API server module is not loaded."""
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    for name in ("NOTIFY_WEBHOOK_URL", "NOTIFY_WEBHOOK_SECRET", "NOTIFY_WEBHOOK_ALLOW_PRIVATE",
                 "SMTP_URL", "NOTIFY_SMTP_TO", "NOTIFY_SMTP_FROM"):
        monkeypatch.delenv(name, raising=False)


def _block(**config):
    return NotificationBlock(None, {"smtp_retry_backoff": 0, **config})


@pytest.mark.asyncio
async def test_mcp_delivers_to_a_sibling_resolved_standalone(standalone):
    block = _block()
    env = await block.execute(
        {"channel": "mcp", "message": "store it", "block": "memory",
         "payload": {"key": "alert", "value": "P-101"}, "params": {"action": "set"}},
        {"action": "send"},
    )
    assert env["status"] == "success", env
    inner = env["result"]
    assert inner["sent"] is True and inner["block"] == "memory"
    assert inner["result"]["status"] == "success"
    memory = block.resolve_block("memory")
    got = await memory.execute({"key": "alert"}, {"action": "get"})
    assert got["result"]["value"] == "P-101"  # the call really landed


@pytest.mark.asyncio
async def test_mcp_reports_the_called_blocks_refusal(standalone):
    env = await _block().execute(
        {"channel": "mcp", "message": "x", "block": "memory", "params": {"action": "no_such_action"}},
        {"action": "send"},
    )
    assert env["status"] == "error"
    inner = env["result"]
    assert inner["sent"] is False
    assert "refused" in inner["error"]


@pytest.mark.parametrize("data, fragment", [
    ({"block": "no_such_block_xyz"}, "not found"),
    ({"block": "notification"}, "itself"),
    ({}, "block or tool name required"),
    ({"block": "memory", "params": "set"}, "params must be an object"),
])
@pytest.mark.asyncio
async def test_mcp_refusals(standalone, data, fragment):
    env = await _block().execute({"channel": "mcp", "message": "x", **data}, {"action": "send"})
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]
    assert env["result"]["sent"] is False


@pytest.mark.asyncio
async def test_health_and_outbox_pass_the_output_contract(standalone):
    block = _block()
    health = await block.execute(None, {"action": "health"})
    assert health["status"] == "success", health
    assert "mcp" in health["result"]["available_channels"]
    outbox = await block.execute(None, {"action": "outbox"})
    assert outbox["status"] == "success", outbox


@pytest.mark.asyncio
async def test_broadcast_to_outbox_only_is_not_an_error(standalone):
    env = await _block().execute(
        {"channels": ["webhook", "smtp"], "message": "hello"}, {"action": "broadcast"}
    )
    assert env["status"] == "success", env
    assert env["result"]["status"] == "partial"


@pytest.mark.asyncio
async def test_broadcast_with_a_failed_channel_is_an_error(standalone):
    env = await _block().execute(
        {"channels": ["webhook", "mcp"], "message": "hello", "block": "no_such_block_xyz"},
        {"action": "broadcast"},
    )
    assert env["status"] == "error"
    assert "mcp" in env["result"]["error"]


@pytest.mark.asyncio
async def test_email_over_smtp_host_is_delivered(standalone, smtp_sink):
    sink = smtp_sink()
    block = _block(smtp_host="127.0.0.1", smtp_port=sink.port, default_from_email="alerts@plant.test")
    env = await block.execute(
        {"channel": "email", "to": "ops@plant.test", "subject": "P-101", "message": "tripped"},
        {"action": "send"},
    )
    assert env["status"] == "success", env
    inner = env["result"]
    assert inner["channel"] == "email" and inner["sent"] is True
    assert inner["delivery"]["delivered"] is True
    for _ in range(50):
        if any(s["data"] for s in sink.sessions):
            break
        time.sleep(0.02)
    data = [s for s in sink.sessions if s["data"]][0]["data"].decode()
    assert "Subject: P-101" in data and "tripped" in data


@pytest.mark.asyncio
async def test_email_never_sends_credentials_without_tls(standalone, smtp_sink):
    sink = smtp_sink()
    password = secrets.token_hex(8)
    block = _block(smtp_host="127.0.0.1", smtp_port=sink.port, smtp_user="relay", smtp_pass=password)
    env = await block.execute(
        {"channel": "email", "to": "ops@plant.test", "message": "tripped"}, {"action": "send"}
    )
    assert env["status"] == "error"
    assert "without TLS" in env["result"]["error"]
    for _ in range(50):
        if sink.sessions:
            break
        time.sleep(0.02)
    transcript = b"".join(sink.sessions[0]["lines"]).decode().lower()
    assert "auth" not in transcript and password not in transcript


@pytest.mark.asyncio
async def test_email_without_any_transport_is_refused(standalone):
    env = await _block(smtp_host="", sendgrid_api_key="").execute(
        {"channel": "email", "to": "ops@plant.test", "message": "x"}, {"action": "send"}
    )
    assert env["status"] == "error"
    assert "not configured" in env["result"]["error"]


@pytest.mark.asyncio
async def test_slack_refuses_a_private_webhook_url(standalone):
    env = await _block().execute(
        {"channel": "slack", "message": "x", "webhook_url": "http://127.0.0.1:9/hook"},
        {"action": "send"},
    )
    assert env["status"] == "error"
    assert "unsafe" in env["result"]["error"]


@pytest.mark.parametrize("payload, params, fragment", [
    ({"channel": "webhook", "message": {"a": 1}}, {"action": "send"}, "message must be a string"),
    ({"channel": 5, "message": "x"}, {"action": "send"}, "channel required"),
    ({"channel": "pigeon", "message": "x"}, {"action": "send"}, "Unknown channel"),
    ({"channel": "webhook", "message": "x"}, {"action": "shout"}, "Unknown action"),
    ({"channels": "webhook", "message": "x"}, {"action": "broadcast"}, "channels required"),
    ({"limit": "all"}, {"action": "outbox"}, "limit must be a positive integer"),
])
@pytest.mark.asyncio
async def test_malformed_requests_are_refused(standalone, payload, params, fragment):
    env = await _block().execute(payload, params)
    assert env["status"] == "error"
    assert fragment in str(env["result"])


@pytest.mark.asyncio
async def test_non_object_input_is_refused(standalone):
    env = await _block().process([1, 2], {"action": "send"})
    assert env["status"] == "error"
