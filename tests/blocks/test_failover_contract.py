"""failover: routing is reachable through the declared input (chain of
sibling blocks), latency is measured, the circuit breaker is real, and
refusals are error envelopes."""

import asyncio
import sys
import time

import pytest

from app.blocks.failover import FailoverBlock


@pytest.fixture(autouse=True)
def standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


def test_fails_over_to_the_next_sibling_block():
    env = _exec(FailoverBlock(), {"chain": ["config", "queue"], "payload": {"action": "list"}})
    assert env["status"] == "success", env
    res = env["result"]
    assert res["used"] == "queue"
    assert res["failed_over"] is True
    assert [a["outcome"] for a in res["attempts"]] == ["failed", "success"]
    assert "Unknown action" in res["attempts"][0]["error"]
    assert all(a["latency_ms"] >= 0 for a in res["attempts"])
    assert res["result"]  # the answering block's own result


def test_primary_answers_when_healthy():
    env = _exec(FailoverBlock(), {"block": "queue", "chain": ["config"], "payload": {"action": "list"}})
    assert env["status"] == "success"
    assert env["result"]["used"] == "queue"
    assert env["result"]["chain"] == ["queue", "config"]
    assert env["result"]["failed_over"] is False


def test_unknown_block_in_chain_is_skipped_as_unavailable():
    env = _exec(FailoverBlock(), {"chain": ["no_such_block_xyz", "queue"], "payload": {"action": "list"}})
    assert env["status"] == "success"
    assert env["result"]["attempts"][0]["outcome"] == "unavailable"


def test_exhausted_chain_is_an_error():
    env = _exec(FailoverBlock(), {"chain": ["config", "storage"], "payload": {"action": "nope"}})
    assert env["status"] == "error"
    assert env["result"]["error"] == "failover_exhausted"
    assert len(env["result"]["attempts"]) == 2


def test_circuit_opens_after_threshold_and_is_skipped():
    block = FailoverBlock()
    for _ in range(2):
        _exec(block, {"chain": ["config", "queue"], "payload": {"action": "list"}},
              circuit_breaker_threshold=2)
    env = _exec(block, {"chain": ["config", "queue"], "payload": {"action": "list"}},
                circuit_breaker_threshold=2)
    first = env["result"]["attempts"][0]
    assert first["option"] == "config" and first["outcome"] == "skipped"
    assert first["reason"] == "circuit_open"
    assert "config" in block.health()["open_circuits"]


def test_circuit_recovers_after_recovery_timeout():
    block = FailoverBlock()
    _exec(block, {"chain": ["config", "queue"], "payload": {"action": "list"}},
          circuit_breaker_threshold=1, recovery_timeout=0)
    time.sleep(0.05)  # a clock that ticks every 16 ms shows no time gone otherwise
    env = _exec(block, {"chain": ["config", "queue"], "payload": {"action": "list"}},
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
    "queue", 5, [1], {"block": 7}, {"block": ""}, {"block": "nothing_registered"},
    {}, {"chain": []}, {"chain": "queue"}, {"chain": ["queue", 3]},
    {"chain": ["queue"], "timeout_ms": -1}, {"chain": ["failover"]},
    {"chain": ["queue"], "params": "x"},
])
def test_refusals(payload):
    env = _exec(FailoverBlock(), payload)
    assert env["status"] == "error", env
    assert env["result"]["error"]


def test_health_check_interval_is_not_a_declared_setting():
    assert "health_check_interval" not in FailoverBlock.default_config


# -- usable from the declared contract alone ---------------------------------

import importlib.util
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _manifest_inputs():
    manifest = json.loads((ROOT / "block_registry" / "failover" / "block.json").read_text())
    return {i["name"]: i for i in manifest["inputs"]}


def test_manifest_declares_the_payload_fields_the_code_reads():
    inputs = _manifest_inputs()
    for name in ("block", "chain", "payload", "params", "timeout_ms"):
        assert name in inputs, name
    # One of block/chain is needed; neither alone is required.
    assert inputs["block"]["required_unless"] == ["chain"]
    assert inputs["chain"]["required_unless"] == ["block"]
    assert inputs["chain"]["type"] == "array"


def test_primary_alone_runs_without_a_chain():
    env = _exec(FailoverBlock(), {"block": "queue", "payload": {"action": "list"}})
    assert env["status"] == "success", env
    res = env["result"]
    assert res["used"] == "queue" and res["chain"] == ["queue"]
    assert res["fallbacks"] == [] and res["failed_over"] is False
    assert "jobs" in res["result"]


def test_primary_alone_that_fails_is_an_error_not_a_success():
    env = _exec(FailoverBlock(), {"block": "config", "payload": {"action": "nope"}})
    assert env["status"] == "error"
    assert env["result"]["error"] == "failover_exhausted"
    assert env["result"]["fallbacks"] == []


def test_store_adapter_with_only_declared_fields(monkeypatch):
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    spec = importlib.util.spec_from_file_location(
        "failover_adapter", ROOT / "block_registry" / "failover" / "block.py")
    adapter = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(adapter)
    out = adapter.run(input={"block": "queue", "payload": {"action": "list"}})
    assert out["used"] == "queue"
    out = adapter.run(block="config", chain=["queue"], payload={"action": "list"})
    assert out["used"] == "queue" and out["failed_over"] is True


def test_no_hollow_legacy_initialize():
    assert "_legacy_initialize" not in FailoverBlock.__dict__
