"""event_bus and formula_executor_v2 contracts.

event_bus: defaults to its declared action,
refuses non-callable subscribers, and answers a request nobody can respond
to at once. formula_executor_v2: refuses non-text tasks and malformed
variables instead of stringifying them into a prompt or crashing.
"""

import asyncio

import pytest

from app.blocks.event_bus import EventBusBlock
from app.blocks.formula_executor_v2 import FormulaExecutorV2Block


@pytest.fixture(autouse=True)
def _the_operator_allows_code_here(monkeypatch):
    """Without this setting, or a runner, code that comes with a request is refused."""
    monkeypatch.delenv("SANDBOX_RUNNER_URL", raising=False)
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")


# ── event_bus ────────────────────────────────────────────────────────────────


@pytest.mark.asyncio
async def test_event_bus_defaults_to_publish():
    env = await EventBusBlock().execute({"topic": "chat.response", "payload": {"x": 1}}, {})
    assert env["status"] == "success", env
    assert env["result"]["published"] is True


@pytest.mark.asyncio
async def test_event_bus_delivers_to_an_in_process_subscriber():
    bus = EventBusBlock()
    seen = []
    await bus.execute({"topic": "jobs.*", "handler": seen.append}, {"action": "subscribe"})
    env = await bus.execute({"topic": "jobs.done", "payload": {"id": 7}}, {"action": "publish"})
    assert env["result"]["delivered"] == 1
    assert seen[0]["payload"] == {"id": 7}


@pytest.mark.asyncio
async def test_event_bus_request_with_a_responder_round_trips():
    bus = EventBusBlock()

    def responder(event):
        cid = event["payload"]["cid"]
        asyncio.get_event_loop().call_soon(
            lambda: asyncio.ensure_future(bus.execute({"correlation_id": cid, "response": {"ok": 1}},
                                                      {"action": "respond"})))

    await bus.execute({"topic": "request.pricing", "handler": responder}, {"action": "subscribe"})
    env = await bus.execute({"target_block": "pricing", "payload": {}, "timeout": 5}, {"action": "request"})
    assert env["status"] == "success", env
    assert env["result"]["response"] == {"ok": 1}


@pytest.mark.asyncio
async def test_event_bus_request_without_a_responder_fails_fast():
    loop = asyncio.get_event_loop()
    started = loop.time()
    env = await EventBusBlock().execute({"target_block": "pricing"}, {"action": "request"})
    assert env["status"] == "error"
    assert "no responder" in env["result"]["error"]
    assert loop.time() - started < 2


@pytest.mark.parametrize("payload, params, fragment", [
    ({"topic": "jobs", "handler": "http://hook"}, {"action": "subscribe"}, "callable"),
    ({"topic": 5}, {"action": "publish"}, "topic required"),
    ({"topic": "jobs.*"}, {"action": "publish"}, "concrete topic"),
    ({"target_block": "x", "timeout": -1}, {"action": "request"}, "timeout"),
    ({"correlation_id": 9}, {"action": "respond"}, "correlation_id"),
    ({}, {"action": "broadcast"}, "Unknown action"),
])
@pytest.mark.asyncio
async def test_event_bus_refusals(payload, params, fragment):
    env = await EventBusBlock().execute(payload, params)
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]


@pytest.mark.asyncio
async def test_event_bus_refuses_non_object_input():
    env = await EventBusBlock().execute([1, 2], {"action": "publish"})
    assert env["status"] == "error"


# ── formula_executor_v2 ──────────────────────────────────────────────────────


@pytest.mark.parametrize("payload, fragment", [
    ({"task": {"a": 1}}, "must be a string"),
    ([1, 2], "input must be"),
    (42, "input must be"),
    ({"task": "area", "variables": [10, 8]}, "variables must be an object"),
    ({"task": "area", "variables": {"length m": 10}}, "identifiers"),
    ({"task": "area", "session": {"code_cache": {}}}, "session"),
    ({"variables": {"a": 1}}, "No task"),
])
@pytest.mark.asyncio
async def test_formula_refuses_malformed_requests_without_calling_the_llm(payload, fragment):
    block = FormulaExecutorV2Block()
    calls = []

    async def llm(prompt):
        calls.append(prompt)
        return "result = 1"

    block._call_llm = llm
    env = await block.execute(payload, {})
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]
    assert calls == []


@pytest.mark.asyncio
async def test_formula_missing_key_is_not_retried(monkeypatch):
    monkeypatch.delenv("KIMI_API_KEY", raising=False)
    monkeypatch.delenv("MOONSHOT_API_KEY", raising=False)
    env = await FormulaExecutorV2Block().execute({"task": "area of a 10 by 8 slab"}, {})
    assert env["status"] == "error"
    assert env["result"]["attempts"] == 1
    assert env["result"]["error_kind"] == "unavailable"


@pytest.mark.asyncio
async def test_formula_runs_a_valid_request():
    block = FormulaExecutorV2Block()

    async def llm(prompt):
        return "result = length_m * width_m"

    block._call_llm = llm
    env = await block.execute({"task": "slab area", "variables": {"length_m": 10, "width_m": 8}}, {})
    assert env["status"] == "success", env
    assert env["result"]["result"] == 80
