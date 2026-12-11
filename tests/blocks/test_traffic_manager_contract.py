"""traffic_manager: resolves its target standalone, propagates the target's
errors into the circuit breaker, fails over only to declared fallbacks, and
only queues where a worker will run the job."""

import asyncio
import sys

import pytest

from app.blocks.queue import QueueBlock
from app.blocks.rate_limiter import RateLimiterBlock
from app.blocks.traffic_manager import TrafficManagerBlock
from app.core import redis_infra


@pytest.fixture(autouse=True)
def standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)
    monkeypatch.delenv("REDIS_URL", raising=False)
    redis_infra.reset_for_tests()
    yield
    redis_infra.reset_for_tests()


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


def test_routes_to_a_sibling_block_standalone():
    env = _exec(TrafficManagerBlock(), {"source": "t", "target": "skills", "payload": {"action": "list"}})
    assert env["status"] == "success", env
    assert env["result"]["target"] == "skills"
    assert env["result"]["result"]["status"] == "success"
    assert env["result"]["governance"]["circuit"] == "closed"


def test_target_error_is_an_error_and_counts_toward_the_circuit():
    block = TrafficManagerBlock(None, {"circuit_threshold": 2})
    for _ in range(2):
        env = _exec(block, {"target": "config", "payload": {"action": "nope"}})
        assert env["status"] == "error"
        assert "failed" in env["result"]["error"]
    state = _exec(block, {"target": "config"}, operation="check_circuit")["result"]
    assert state["open"] is True and state["failures"] == 2
    env = _exec(block, {"target": "config", "payload": {"action": "get_all"}})
    assert env["status"] == "error"
    assert "circuit open" in env["result"]["error"]


def test_open_circuit_fails_over_to_declared_fallbacks():
    block = TrafficManagerBlock(None, {"circuit_threshold": 1})
    _exec(block, {"target": "config", "payload": {"action": "nope"}})
    env = _exec(block, {"target": "config", "fallbacks": ["skills"], "payload": {"action": "list"}})
    assert env["status"] == "success", env
    assert env["result"]["served_by"] == "skills"
    assert env["result"]["circuit"] == "open"


def test_reset_circuit():
    block = TrafficManagerBlock(None, {"circuit_threshold": 1})
    _exec(block, {"target": "config", "payload": {"action": "nope"}})
    _exec(block, {"target": "config"}, operation="reset_circuit")
    assert _exec(block, {"target": "config"}, operation="check_circuit")["result"]["open"] is False


def test_quota_exceeded_is_an_error():
    block = TrafficManagerBlock()
    block.wire("rate_limiter", RateLimiterBlock(None, {"default_limit": 1, "burst_allowance": 0}))
    assert _exec(block, {"source": "s", "target": "skills", "payload": {"action": "list"}})["status"] == "success"
    env = _exec(block, {"source": "s", "target": "skills", "payload": {"action": "list"}})
    assert env["status"] == "error"
    assert env["result"]["error"] == "quota exceeded"


def test_heavy_block_without_a_worker_runs_directly_and_says_so():
    block = TrafficManagerBlock(None, {"heavy_blocks": ["skills"]})
    env = _exec(block, {"target": "skills", "payload": {"action": "list"}})
    assert env["status"] == "success"
    assert "bypassed" in env["result"]["governance"]["queue"]


def test_heavy_block_with_a_running_worker_is_queued_and_actually_runs():
    async def scenario():
        queue = QueueBlock(None, {"backend": "memory"})
        await queue._legacy_initialize()  # starts the worker
        block = TrafficManagerBlock(None, {"heavy_blocks": ["skills"]})
        block.wire("queue", queue)
        env = await block.execute({"target": "skills", "payload": {"action": "list"}})
        assert env["result"]["status"] == "queued", env
        job_id = env["result"]["job_id"]
        for _ in range(50):
            status = (await queue.execute({"action": "status", "job_id": job_id}))["result"]
            if status["status"] in ("completed", "failed"):
                break
            await asyncio.sleep(0.05)
        queue._running = False
        return status

    assert asyncio.run(scenario())["status"] == "completed"


@pytest.mark.parametrize("payload,params", [
    ("skills", {}), (3, {}), ({}, {}), ({"target": 5}, {}),
    ({"target": "no_such_block_xyz"}, {}), ({"target": "traffic_manager"}, {}),
    ({"target": "skills", "fallbacks": "x"}, {}), ({}, {"operation": "explode"}),
    ({}, {"operation": "check_circuit"}), ({}, {"operation": "check_limit"}),
])
def test_refusals(payload, params):
    env = _exec(TrafficManagerBlock(), payload, **params)
    assert env["status"] == "error", env


def test_policy_switches_are_not_caller_settable():
    block = TrafficManagerBlock()
    block.wire("rate_limiter", RateLimiterBlock(None, {"default_limit": 1, "burst_allowance": 0}))
    _exec(block, {"source": "s", "target": "skills", "payload": {"action": "list"}})
    env = _exec(block, {"source": "s", "target": "skills", "payload": {"action": "list"}},
                rate_limit_enabled=False)
    assert env["status"] == "error"
