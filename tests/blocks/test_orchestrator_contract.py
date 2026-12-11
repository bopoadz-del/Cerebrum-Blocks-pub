"""orchestrator: resolves sibling blocks standalone, validates the chain's
shape, and reports a failed chain as a failure."""

import asyncio
import sys

import pytest

from app.blocks.orchestrator import OrchestratorBlock


@pytest.fixture(autouse=True)
def standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


def _exec(input_data=None, block=None, **params):
    return asyncio.run((block or OrchestratorBlock()).execute(input_data, params))


def test_runs_a_chain_of_sibling_blocks_standalone():
    env = _exec({"steps": [{"block": "skills", "params": {"action": "list"}}]})
    assert env["status"] == "success", env
    res = env["result"]
    assert res["steps_executed"] == 1
    assert res["results"][0]["success"] is True
    assert res["failed_steps"] == []


def test_step_input_overrides_the_previous_output():
    env = _exec({"steps": [
        {"block": "skills", "params": {"action": "list"}},
        {"block": "config", "input": {"action": "get", "block": "chat"}},
    ]}, fail_fast=False)
    assert env["status"] == "success", env
    assert env["result"]["final_output"]["max_tokens"]


def test_failed_step_fails_the_chain():
    env = _exec({"steps": [
        {"block": "config", "params": {"action": "explode"}},
        {"block": "skills", "params": {"action": "list"}},
    ]}, fail_fast=False)
    assert env["status"] == "error"
    assert env["result"]["failed_steps"] == [0]
    assert env["result"]["steps_executed"] == 1


def test_continue_on_error_reports_partial():
    env = _exec({"steps": [
        {"block": "config", "params": {"action": "explode"}},
        {"block": "skills", "input": {"action": "list"}},
    ]}, fail_fast=False, continue_on_error=True)
    assert env["status"] == "success"
    assert env["result"]["status"] == "partial"
    assert env["result"]["failed_steps"] == [0]
    assert env["result"]["steps_executed"] == 2


def test_unknown_block_fails_validation():
    env = _exec({"steps": [{"block": "no_such_block_xyz"}]})
    assert env["status"] == "error"
    assert env["result"]["error"] == "Chain validation failed"


def test_max_steps_can_be_lowered_not_raised():
    steps = [{"block": "skills", "params": {"action": "list"}}] * 3
    assert _exec({"steps": steps}, max_steps=2)["status"] == "error"
    block = OrchestratorBlock(None, {"max_steps": 2})
    assert _exec({"steps": steps}, block=block, max_steps=100)["status"] == "error"


@pytest.mark.parametrize("payload", [
    5, [1, 2], {}, {"steps": "skills"}, {"steps": []}, {"steps": ["skills"]},
    {"steps": [{"params": {}}]}, {"steps": [{"block": 3}]},
    {"steps": [{"block": "skills", "params": "x"}]},
    {"steps": [{"block": "orchestrator"}]},
])
def test_malformed_chains_are_refused(payload):
    env = _exec(payload)
    assert env["status"] == "error", env
    assert env["result"]["error"]


def test_no_help_success_without_steps():
    env = _exec(None)
    assert env["status"] == "error"


def test_with_traffic_manager_each_step_runs_exactly_once():
    from app.blocks.rate_limiter import RateLimiterBlock
    from app.blocks.traffic_manager import TrafficManagerBlock
    from app.core.universal_base import UniversalBlock

    calls = []

    class Counter(UniversalBlock):
        name = "counter_probe"

        async def process(self, input_data, params=None):
            calls.append(input_data)
            return {"count": len(calls)}

    registry = {"counter_probe": Counter, "rate_limiter": RateLimiterBlock}
    cache = {}
    create = lambda cls: cls()  # noqa: E731
    traffic = TrafficManagerBlock()
    traffic.set_platform(registry, cache, create)
    orch = OrchestratorBlock()
    orch.set_platform(registry, cache, create)
    orch.wire("traffic_manager", traffic)
    env = _exec({"steps": [{"block": "counter_probe"}]}, block=orch, persist_steps=False)
    assert env["status"] == "success", env
    assert len(calls) == 1
    assert env["result"]["final_output"] == {"count": 1}
