"""Tests for the workflow_scheduler block.

Exercise durable scheduling, idempotency-key dedup, fire-once semantics, the
bounded-retry-on-notify / write-once rule, no-model-in-path (a plain executor),
the spans/no_span convention and the one-trace-event-per-execution rule.
Gutting ``process`` to a plausible success turns these RED.
"""

import asyncio
import threading

from app.blocks.workflow_scheduler import WorkflowSchedulerBlock

PAST = "2020-01-01T00:00:00+00:00"
FUTURE = "2090-01-01T00:00:00+00:00"


def _result(block, input_data, params):
    return asyncio.run(block.execute(input_data, params))["result"]


def _schedule(block, idem="k1", trigger_at=PAST, payload_ref="ref-1"):
    return _result(
        block,
        {"trigger_at": trigger_at, "payload_ref": payload_ref, "idempotency_key": idem},
        {"action": "schedule"},
    )


# -- schedule --------------------------------------------------------------


def test_schedule_stores_durable_record_with_reference_only():
    block = WorkflowSchedulerBlock()
    res = _schedule(block)
    assert res["status"] == "ok"
    rec = res["data"]["schedule"]
    assert rec["state"] == "scheduled"
    assert rec["payload_ref"] == "ref-1"
    assert rec["idempotency_key"] == "k1"
    assert res["data"]["spans"][0]["kind"] == "schedule"


def test_schedule_suppresses_duplicate_idempotency_key():
    block = WorkflowSchedulerBlock()
    first = _schedule(block, idem="dup", payload_ref="a")
    second = _schedule(block, idem="dup", payload_ref="b")
    assert second["data"]["suppressed"] is True
    # the first schedule stands; the duplicate did not overwrite it
    assert second["data"]["schedule"]["schedule_id"] == first["data"]["schedule"]["schedule_id"]
    assert second["data"]["schedule"]["payload_ref"] == "a"


def test_schedule_rejects_bad_trigger_and_payload():
    block = WorkflowSchedulerBlock()
    assert _result(block, {"trigger_at": "nope", "payload_ref": "r", "idempotency_key": "k"}, {"action": "schedule"})["status"] == "failed"
    assert _result(block, {"trigger_at": PAST, "payload_ref": {"x": 1}, "idempotency_key": "k"}, {"action": "schedule"})["status"] == "failed"
    assert _result(block, {"trigger_at": PAST, "payload_ref": "r"}, {"action": "schedule"})["status"] == "failed"


# -- due -------------------------------------------------------------------


def test_due_lists_only_past_scheduled():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="past", trigger_at=PAST)
    _schedule(block, idem="future", trigger_at=FUTURE)
    res = _result(block, {"now": "2050-01-01T00:00:00+00:00"}, {"action": "due"})
    assert res["status"] == "ok"
    keys = {s["idempotency_key"] for s in res["data"]["due"]}
    assert keys == {"past"}


# -- fire ------------------------------------------------------------------


def test_fire_runs_executor_once_and_is_idempotent():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="k")
    calls = {"n": 0}
    block.wire_executor(lambda ref: calls.__setitem__("n", calls["n"] + 1) or {"ran": ref})
    first = _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    assert first["status"] == "ok"
    assert first["data"]["schedule"]["state"] == "fired"
    assert first["data"]["result"] == {"ran": "ref-1"}
    assert calls["n"] == 1
    # Re-firing is suppressed by the idempotency key; the executor is NOT re-run.
    again = _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    assert again["data"]["suppressed"] is True
    assert calls["n"] == 1


def test_fire_bounded_retry_on_notify_then_succeeds():
    block = WorkflowSchedulerBlock()  # default max_notify_retries=2 => up to 3 tries
    _schedule(block, idem="k")
    state = {"i": 0}

    def flaky(ref):
        state["i"] += 1
        if state["i"] < 2:
            raise RuntimeError("transient")
        return "ok"

    block.wire_executor(flaky)
    res = _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    assert res["status"] == "ok"
    assert res["data"]["schedule"]["attempts"] == 2


def test_fire_fails_after_bounded_attempts_are_exhausted():
    block = WorkflowSchedulerBlock(config={"max_notify_retries": 2})
    _schedule(block, idem="k")

    def boom(ref):
        raise RuntimeError("always")

    block.wire_executor(boom)
    res = _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    assert res["status"] == "failed"
    assert res["data"]["schedule"]["attempts"] == 3  # 1 try + 2 retries
    assert res["data"]["schedule"]["state"] == "failed"


def test_fire_refuses_when_not_due():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="k", trigger_at=FUTURE)
    block.wire_executor(lambda ref: "x")
    res = _result(block, {"idempotency_key": "k"}, {"action": "fire", "now": PAST})
    assert res["status"] == "refused"
    assert "not due" in res["reason"]


def test_fire_fails_closed_without_executor():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="k")
    res = _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    assert res["status"] == "failed"
    assert "executor" in res["reason"]


def test_one_trace_event_per_execution():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="k")
    block.wire_executor(lambda ref: "ok")
    before = len(block.trace_events())
    _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    after = len(block.trace_events())
    assert after - before == 1
    assert block.trace_events()[-1]["call"] == "fire"


# -- cancel ----------------------------------------------------------------


def test_cancel_prevents_fire():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="k")
    assert _result(block, {"idempotency_key": "k"}, {"action": "cancel"})["status"] == "ok"
    block.wire_executor(lambda ref: "x")
    res = _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    assert res["status"] == "refused"
    assert "cancelled" in res["reason"]


def test_cannot_cancel_after_fire():
    block = WorkflowSchedulerBlock()
    _schedule(block, idem="k")
    block.wire_executor(lambda ref: "x")
    _result(block, {"idempotency_key": "k"}, {"action": "fire"})
    res = _result(block, {"idempotency_key": "k"}, {"action": "cancel"})
    assert res["status"] == "refused"


def test_unknown_action_fails_closed():
    block = WorkflowSchedulerBlock()
    res = _result(block, {}, {"action": "frobnicate"})
    assert res["status"] == "failed"
    assert "unknown action" in res["reason"]


# -- kept in a file ---------------------------------------------------------


def _kept(tmp_path):
    return WorkflowSchedulerBlock(config={"store_path": str(tmp_path / "deep" / "jobs.db")})


def test_a_schedule_survives_a_restart_and_still_fires_once(tmp_path):
    first = _kept(tmp_path)
    assert _schedule(first)["data"]["durable"] is True
    first.close()

    ran = []
    second = _kept(tmp_path)
    second.wire_executor(lambda ref: ran.append(ref) or "sent")
    assert [s["idempotency_key"] for s in _result(second, {}, {"action": "due"})["data"]["due"]] == ["k1"]
    assert _schedule(second)["data"]["suppressed"] is True
    assert _result(second, {"idempotency_key": "k1"}, {"action": "fire"})["data"]["schedule"]["state"] == "fired"
    second.close()

    third = _kept(tmp_path)
    third.wire_executor(lambda ref: ran.append(ref))
    assert _result(third, {"schedule_id": "sch-1"}, {"action": "fire"})["data"]["suppressed"] is True
    assert ran == ["ref-1"]


def test_in_memory_it_says_it_is_not_durable():
    assert _schedule(WorkflowSchedulerBlock())["data"]["durable"] is False


def test_two_workers_do_not_run_the_same_schedule_twice(tmp_path):
    one, two = _kept(tmp_path), _kept(tmp_path)
    _schedule(one)
    ran, seen_by_two = [], []
    two.wire_executor(lambda ref: ran.append("two"))

    def slow(ref):
        ran.append("one")
        other = threading.Thread(target=lambda: seen_by_two.append(_result(two, {"idempotency_key": "k1"}, {"action": "fire"})["status"]))
        other.start()
        other.join()

    one.wire_executor(slow)
    _result(one, {"idempotency_key": "k1"}, {"action": "fire"})
    assert ran == ["one"] and seen_by_two == ["refused"]


def test_one_cut_off_while_it_ran_waits_for_a_person(tmp_path):
    class Killed(BaseException):
        pass

    def dies(ref):
        raise Killed

    first = _kept(tmp_path)
    _schedule(first)
    first.wire_executor(dies)
    try:
        _result(first, {"idempotency_key": "k1"}, {"action": "fire"})
    except Killed:
        pass
    first.close()

    second = _kept(tmp_path)
    second.wire_executor(lambda ref: "sent")
    assert second.schedules()[0]["state"] == "firing"
    assert _result(second, {"idempotency_key": "k1"}, {"action": "fire"})["status"] == "refused"
    again = _result(second, {"idempotency_key": "k1", "run_again": True}, {"action": "fire"})
    assert again["data"]["schedule"]["state"] == "fired"


def test_a_now_that_is_no_time_is_refused():
    block = WorkflowSchedulerBlock()
    _schedule(block)
    block.wire_executor(lambda ref: "sent")
    for bad in ("tomorrow", "", 5):
        assert _result(block, {"now": bad}, {"action": "due"})["status"] == "failed"
        assert _result(block, {"idempotency_key": "k1"}, {"action": "fire", "now": bad})["status"] == "failed"
    assert block.schedules()[0]["state"] == "scheduled"


def test_a_request_does_not_say_what_time_it_is_and_an_async_worker_is_awaited():
    block, ran = WorkflowSchedulerBlock(), []

    async def work(ref):
        ran.append(ref)
        return "sent"

    block.wire_executor(work)
    _schedule(block, idem="far", trigger_at=FUTURE)
    refused = _result(block, {"idempotency_key": "far", "now": "2999-01-01T00:00:00+00:00"}, {"action": "fire"})
    assert refused["status"] == "error" and "now" in refused["error"] and ran == []
    _schedule(block, idem="k1")
    res = _result(block, {"idempotency_key": "k1"}, {"action": "fire"})
    assert res["status"] == "ok" and res["data"]["result"] == "sent" and ran == ["ref-1"]


def _adapter(name):
    import importlib.util
    from pathlib import Path

    spec = importlib.util.spec_from_file_location("adapter_" + name, Path(__file__).resolve().parents[2] / "block_registry" / name / "block.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_adapter_finds_on_the_next_call_what_it_stored(tmp_path, monkeypatch):
    import pytest

    monkeypatch.delenv("DATA_DIR", raising=False)
    run = _adapter("workflow_scheduler").run
    job = {"trigger_at": PAST, "payload_ref": "visit:1", "idempotency_key": "k1"}
    with pytest.raises(RuntimeError, match="store_path"):
        run(action="schedule", input=job)
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    assert run(action="schedule", input=job)["status"] == "ok"
    assert len(run(action="due", input={})["data"]["due"]) == 1
    assert run(action="fire", input={"idempotency_key": "k1"}, executor=lambda ref: "did " + ref)["data"]["result"] == "did visit:1"
    assert run(action="due", input={})["data"]["due"] == []
