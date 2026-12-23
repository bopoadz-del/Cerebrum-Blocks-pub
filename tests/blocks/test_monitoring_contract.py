"""monitoring: refusals are errors; window_size, prediction_threshold and
track_providers are real per-call tunables; failover readiness is computed."""

import asyncio

import pytest

from app.blocks.monitoring import MonitoringBlock


def _run(coro):
    return asyncio.run(coro)


def _exec(block, input_data=None, **params):
    return _run(block.execute(input_data, params))


def _record(block, provider, latency, success=True, **params):
    return _exec(block, {"provider": provider, "latency_ms": latency, "success": success},
                 action="record_call", **params)


@pytest.mark.parametrize("payload", ["x", 3, [1]])
def test_non_object_input_is_refused(payload):
    env = _exec(MonitoringBlock(), payload, action="leaderboard")
    assert env["status"] == "error"
    assert "input must be an object" in env["result"]["error"]


def test_unknown_action_is_an_error():
    env = _exec(MonitoringBlock(), {}, action="explode")
    assert env["status"] == "error"
    assert "Unknown action" in env["result"]["error"]


@pytest.mark.parametrize("latency", ["fast", None, -5, True, float("nan")])
def test_non_numeric_or_negative_latency_is_refused(latency):
    block = MonitoringBlock()
    block.add_provider("p")
    env = _record(block, "p", latency)
    assert env["status"] == "error"
    assert "latency_ms" in env["result"]["error"]


def test_unknown_provider_is_an_error():
    env = _record(MonitoringBlock(), "ghost", 10)
    assert env["status"] == "error"


def test_track_providers_param_registers_providers():
    block = MonitoringBlock()
    env = _record(block, "alpha", 120, track_providers=["alpha", "beta"])
    assert env["status"] == "success", env
    assert set(block.providers) == {"alpha", "beta"}


def test_window_size_limits_the_scored_samples():
    block = MonitoringBlock()
    block.add_provider("p")
    for _ in range(5):
        _record(block, "p", 2000, success=False)
    for _ in range(5):
        _record(block, "p", 50, success=True)
    wide = _exec(block, {"provider": "p"}, action="provider_status")["result"]
    narrow = _exec(block, {"provider": "p"}, action="provider_status", window_size=5)["result"]
    assert narrow["reliability_score"] > wide["reliability_score"]
    assert narrow["metrics"]["error_history"] == [0] * 5


def test_prediction_threshold_is_honoured():
    block = MonitoringBlock()
    block.add_provider("p")
    for i in range(10):
        _record(block, "p", 100, success=(i % 5 != 0))  # 2 errors in 10 = 0.2
    loose = _exec(block, {}, action="predictive_failover")["result"]  # default 0.3
    strict = _exec(block, {}, action="predictive_failover", prediction_threshold=0.2)["result"]
    assert not [p for p in loose["predictions"] if p["prediction"] == "impending_failure"]
    assert [p for p in strict["predictions"] if p["prediction"] == "impending_failure"]


@pytest.mark.parametrize("bad", [{"window_size": 0}, {"prediction_threshold": 2},
                                 {"track_providers": 5}])
def test_bad_tunables_are_refused(bad):
    env = _exec(MonitoringBlock(), {}, action="leaderboard", **bad)
    assert env["status"] == "error"


def test_failover_readiness_is_computed():
    block = MonitoringBlock()
    report = _exec(block, {}, action="health_report")["result"]
    assert report["failover_readiness"] == "unavailable"
    block.add_provider("a")
    _record(block, "a", 50)
    assert _exec(block, {}, action="health_report")["result"]["failover_readiness"] == "no_fallback"
    block.add_provider("b")
    _record(block, "b", 60)
    assert _exec(block, {}, action="health_report")["result"]["failover_readiness"] == "ready"
    for _ in range(10):
        _record(block, "b", 5000, success=False)
    report = _exec(block, {}, action="health_report")["result"]
    assert report["failover_readiness"] == "no_fallback"
    assert report["usable_providers"] == ["a"]
