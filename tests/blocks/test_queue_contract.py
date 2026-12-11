"""queue: refusals are error envelopes, empty is an answer, backend is real."""

import asyncio

import pytest

from app.blocks.queue import QueueBlock
from app.core import redis_infra


@pytest.fixture(autouse=True)
def no_redis(monkeypatch):
    monkeypatch.delenv("REDIS_URL", raising=False)
    monkeypatch.delenv("QUEUE_VISIBILITY_TIMEOUT", raising=False)
    redis_infra.reset_for_tests()
    yield
    redis_infra.reset_for_tests()


def _exec(block, input_data=None, **params):
    return asyncio.run(block.execute(input_data, params))


@pytest.mark.parametrize("payload", ["job", 9, [1, 2], 1.5])
def test_non_object_input_is_refused_not_crashed(payload):
    env = _exec(QueueBlock(), payload, action="enqueue")
    assert env["status"] == "error"
    assert "input must be an object" in env["result"]["error"]


@pytest.mark.parametrize("action", ["bogus", None])
def test_unknown_action_is_an_error(action):
    env = _exec(QueueBlock(), {} if action is None else {"action": action})
    assert env["status"] == "error"
    assert "Unknown action" in env["result"]["error"]


@pytest.mark.parametrize("action", ["ack", "status"])
def test_job_id_is_required(action):
    env = _exec(QueueBlock(), {}, action=action)
    assert env["status"] == "error"


def test_unknown_job_is_an_error():
    for action in ("ack", "status"):
        env = _exec(QueueBlock(), {"job_id": "job_nope"}, action=action)
        assert env["status"] == "error"
        assert env["result"]["error"] == "job_not_found"


def test_dequeue_of_empty_queue_is_an_explicit_answer():
    env = _exec(QueueBlock(), {"queue": "q"}, action="dequeue")
    assert env["status"] == "success"
    assert env["result"]["empty"] is True
    assert env["result"]["queue"] == "q"


def test_round_trip_through_the_envelope():
    block = QueueBlock()
    job_id = _exec(block, {"job_type": "x", "payload": {"n": 1}}, action="enqueue")["result"]["job_id"]
    got = _exec(block, {}, action="dequeue")["result"]
    assert got["empty"] is False and got["id"] == job_id and got["payload"] == {"n": 1}
    assert _exec(block, {"job_id": job_id}, action="ack")["result"]["acked"] is True
    assert _exec(block, {"job_id": job_id}, action="status")["result"]["status"] == "completed"


def test_backend_memory_never_uses_redis(monkeypatch):
    monkeypatch.setenv("REDIS_URL", "redis://should-not-be-dialled:6379/0")
    block = QueueBlock(None, {"backend": "memory"})
    env = _exec(block, {"job_type": "x"}, action="enqueue")
    assert env["status"] == "success"
    assert env["result"]["backend"] == "memory"
    assert "redis" not in env["result"]


def test_backend_redis_without_redis_refuses_instead_of_falling_back():
    block = QueueBlock(None, {"backend": "redis"})
    env = _exec(block, {"job_type": "x"}, action="enqueue")
    assert env["status"] == "error"
    assert "redis" in env["result"]["error"].lower()


def test_unknown_backend_is_rejected():
    with pytest.raises(ValueError):
        QueueBlock(None, {"backend": "kafka"})


def test_max_workers_is_not_a_declared_setting():
    assert "max_workers" not in QueueBlock.default_config
