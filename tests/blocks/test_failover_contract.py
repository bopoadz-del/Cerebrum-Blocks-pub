"""failover: routing is reachable through the declared input (chain of
sibling blocks), latency is measured, the circuit breaker is real, and
refusals are error envelopes."""

import asyncio
import sys

import pytest

from app.blocks.failover import FailoverBlock


@pytest.fixture(autouse=True)
def standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


def test_fails_over_to_the_next_sibling_block():
    env = _exec(FailoverBlock(), {"chain": ["config", "skills"], "payload": {"action": "list"}})
    assert env["status"] == "success", env
    res = env["result"]
    assert res["used"] == "skills"
    assert res["failed_over"] is True
    assert [a["outcome"] for a in res["attempts"]] == ["failed", "success"]
    assert "Unknown action" in res["attempts"][0]["error"]
    assert all(a["latency_ms"] >= 0 for a in res["attempts"])
    assert res["result"]  # the answering block's own result


def test_primary_answers_when_healthy():
    env = _exec(FailoverBlock(), {"block": "skills", "chain": ["config"], "payload": {"action": "list"}})
    assert env["status"] == "success"
    assert env["result"]["used"] == "skills"
    assert env["result"]["chain"] == ["skills", "config"]
    assert env["result"]["failed_over"] is False


def test_unknown_block_in_chain_is_skipped_as_unavailable():
    env = _exec(FailoverBlock(), {"chain": ["no_such_block_xyz", "skills"], "payload": {"action": "list"}})
    assert env["status"] == "success"
    assert env["result"]["attempts"][0]["outcome"] == "unavailable"


def test_exhausted_chain_is_an_error():
    env = _exec(FailoverBlock(), {"chain": ["config", "vector"], "payload": {"action": "nope"}})
    assert env["status"] == "error"
    assert env["result"]["error"] == "failover_exhausted"
    assert len(env["result"]["attempts"]) == 2


def test_circuit_opens_after_threshold_and_is_skipped():
    block = FailoverBlock()
    for _ in range(2):
        _exec(block, {"chain": ["config", "skills"], "payload": {"action": "list"}},
              circuit_breaker_threshold=2)
    env = _exec(block, {"chain": ["config", "skills"], "payload": {"action": "list"}},
                circuit_breaker_threshold=2)
    first = env["result"]["attempts"][0]
    assert first["option"] == "config" and first["outcome"] == "skipped"
    assert first["reason"] == "circuit_open"
    assert "config" in block.health()["open_circuits"]


def test_circuit_recovers_after_recovery_timeout():
    block = FailoverBlock()
    _exec(block, {"chain": ["config", "skills"], "payload": {"action": "list"}},
          circuit_breaker_threshold=1, recovery_timeout=0)
    env = _exec(block, {"chain": ["config", "skills"], "payload": {"action": "list"}},
                circuit_breaker_threshold=1, recovery_timeout=0)
    assert env["result"]["attempts"][0]["outcome"] == "failed"  # tried again


def test_registered_python_executors_still_work():
    block = FailoverBlock()
    block.register_chain("svc", {"chain": ["a", "b"]})

    async def broken(payload):
        raise RuntimeError("down")

    async def ok(payload):
        return {"answer": payload["q"] * 2}

    block.register_executor("svc", "a", broken)
    block.register_executor("svc", "b", ok)
    env = _exec(block, {"block": "svc", "payload": {"q": 21}})
    assert env["status"] == "success"
    assert env["result"]["used"] == "b"
    assert env["result"]["result"] == {"answer": 42}


@pytest.mark.parametrize("payload", [
    "skills", 5, [1], {"block": 7}, {"block": ""}, {"block": "nothing_registered"},
    {}, {"chain": []}, {"chain": "skills"}, {"chain": ["skills", 3]},
    {"chain": ["skills"], "timeout_ms": -1}, {"chain": ["failover"]},
    {"chain": ["skills"], "params": "x"},
])
def test_refusals(payload):
    env = _exec(FailoverBlock(), payload)
    assert env["status"] == "error", env
    assert env["result"]["error"]


def test_health_check_interval_is_not_a_declared_setting():
    assert "health_check_interval" not in FailoverBlock.default_config
