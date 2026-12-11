"""Workflow contract: standalone sibling resolution, malformed pipelines
refused before anything runs, and a pipeline that did not complete is never
a success envelope.

The Store runs the block alone (no API server, no platform injection), so the
steps' blocks must resolve through the block's own resolver.
"""

import sys

import pytest

from app.blocks.workflow import WorkflowBlock


@pytest.fixture
def standalone(monkeypatch):
    """The Store container: the API server module is not loaded."""
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


@pytest.fixture
def wf(standalone):
    return WorkflowBlock()


async def _run(wf, definition, **params):
    return await wf.execute(definition, {"action": "run", **params})


@pytest.mark.asyncio
async def test_steps_resolve_sibling_blocks_standalone_and_chain_values(wf):
    env = await _run(wf, {
        "pipeline_id": "mem-chain",
        "steps": [
            {"id": "put", "block": "memory", "input": {"key": "greeting", "value": {"text": "hi"}},
             "params": {"action": "set"}},
            {"id": "read", "block": "memory", "input": {"key": "greeting"}, "params": {"action": "get"}},
            {"id": "copy", "block": "memory",
             "input": {"key": "copy", "value": "{{steps.read.result.value}}"}, "params": {"action": "set"}},
            {"id": "check", "block": "memory", "input": {"key": "copy"}, "params": {"action": "get"}},
        ],
    })
    assert env["status"] == "success", env
    inner = env["result"]
    assert inner["status"] == "completed"
    assert [r["status"] for r in inner["results"]] == ["success"] * 4
    # A whole-string placeholder carries the object, not its str().
    assert inner["final_output"]["result"]["value"] == {"text": "hi"}
    # The steps shared one memory instance for the life of the workflow block.
    assert wf.resolve_block("memory") is wf.resolve_block("memory")


@pytest.mark.asyncio
async def test_a_failed_step_makes_the_envelope_an_error_and_stops_the_run(wf):
    env = await _run(wf, {
        "steps": [
            {"id": "ok", "block": "memory", "input": {"key": "a", "value": 1}, "params": {"action": "set"}},
            {"id": "bad", "block": "memory", "input": {}, "params": {"action": "no_such_action"}},
            {"id": "after", "block": "memory", "input": {"key": "b", "value": 2}, "params": {"action": "set"}},
        ],
    })
    assert env["status"] == "error"
    inner = env["result"]
    assert inner["status"] == "partial"
    assert "bad" in inner["error"]
    assert [r["status"] for r in inner["results"]] == ["success", "failed", "skipped"]


@pytest.mark.asyncio
async def test_continue_on_error_runs_the_rest_but_is_still_not_a_success(wf):
    env = await _run(wf, {
        "steps": [
            {"id": "bad", "block": "memory", "params": {"action": "no_such_action"},
             "continue_on_error": True},
            {"id": "ok", "block": "memory", "input": {"key": "b", "value": 2}, "params": {"action": "set"}},
        ],
    })
    assert env["status"] == "error"
    assert [r["status"] for r in env["result"]["results"]] == ["failed", "success"]


@pytest.mark.asyncio
async def test_unknown_block_is_caught_before_any_step_runs(wf):
    env = await _run(wf, {
        "steps": [
            {"id": "first", "block": "memory", "input": {"key": "x", "value": 1}, "params": {"action": "set"}},
            {"id": "typo", "block": "no_such_block_xyz"},
        ],
    })
    assert env["status"] == "error"
    inner = env["result"]
    assert inner["status"] == "failed"
    assert [r["status"] for r in inner["results"]] == ["skipped", "failed"]
    mem = wf.resolve_block("memory")
    got = await mem.execute({"key": "x"}, {"action": "get"})
    assert got["result"]["hit"] is False  # step one never ran


@pytest.mark.parametrize("definition, fragment", [
    ({"steps": [{"id": "s1", "input": {}}]}, "no block specified"),
    ({"steps": [{"id": "s1", "block": ""}]}, "no block specified"),
    ({"steps": "memory"}, "steps must be a list"),
    ({"steps": ["memory"]}, "must be an object"),
    ({"steps": []}, "No steps defined"),
    ({"steps": [{"id": "a", "block": "memory"}, {"id": "a", "block": "memory"}]}, "duplicate step id"),
    ({"steps": [{"block": "memory", "params": "set"}]}, "params must be an object"),
    ({"steps": [{"block": "memory"}], "timeout": 0}, "timeout must be a positive number"),
])
@pytest.mark.asyncio
async def test_malformed_pipelines_are_refused(wf, definition, fragment):
    env = await _run(wf, definition)
    assert env["status"] == "error"
    assert fragment in str(env["result"])
    assert wf._execution_history == []  # nothing ran


@pytest.mark.parametrize("payload", [["memory"], 42, "memory", True])
@pytest.mark.asyncio
async def test_non_object_input_is_refused(wf, payload):
    env = await wf.execute(payload, {"action": "run"})
    assert env["status"] == "error"
    assert wf._execution_history == []


@pytest.mark.asyncio
async def test_a_json_text_definition_is_accepted(wf):
    env = await wf.execute(
        '{"steps": [{"block": "memory", "input": {"key": "k", "value": 1}, "params": {"action": "set"}}]}',
        {"action": "run"},
    )
    assert env["status"] == "success", env


@pytest.mark.asyncio
async def test_an_unresolvable_reference_fails_the_step_instead_of_blanking_it(wf):
    env = await _run(wf, {
        "steps": [
            {"id": "s1", "block": "memory", "input": {"key": "k", "value": "{{steps.nope.result.value}}"},
             "params": {"action": "set"}},
        ],
    })
    assert env["status"] == "error"
    step = env["result"]["results"][0]
    assert step["status"] == "failed"
    assert "Interpolation error" in step["error"]


@pytest.mark.asyncio
async def test_unknown_action_is_refused(wf):
    env = await wf.execute({"steps": [{"block": "memory"}]}, {"action": "explode"})
    assert env["status"] == "error"
    assert "Unknown action" in env["result"]["error"]


@pytest.mark.asyncio
async def test_status_reports_real_state(wf):
    await _run(wf, {"pipeline_id": "p1", "steps": [
        {"block": "memory", "input": {"key": "k", "value": 1}, "params": {"action": "set"}}]})
    env = await wf.execute(None, {"action": "status"})
    assert env["status"] == "success"
    assert env["result"]["pipelines"] == 1
    assert env["result"]["runs_recorded"] == 1


@pytest.mark.asyncio
async def test_get_and_unschedule_refuse_missing_pipelines(wf):
    assert (await wf.execute("ghost", {"action": "get"}))["status"] == "error"
    assert (await wf.execute({"pipeline_id": "ghost"}, {"action": "unschedule"}))["status"] == "error"
    assert (await wf.execute({}, {"action": "get"}))["status"] == "error"


@pytest.mark.parametrize("trigger, fragment", [
    (None, "trigger object"),
    ({"cron": "0 9 * * 1"}, "Unsupported cron"),
    ({"interval_seconds": -5}, "positive number"),
    ({}, "cron or interval_seconds"),
])
@pytest.mark.asyncio
async def test_schedule_refuses_what_it_cannot_honour(wf, trigger, fragment):
    definition = {"pipeline_id": "sched", "steps": [{"block": "memory"}]}
    if trigger is not None:
        definition["trigger"] = trigger
    env = await wf.execute(definition, {"action": "schedule"})
    assert env["status"] == "error"
    assert fragment in env["result"]["error"]
    assert wf._scheduled_tasks == {}


@pytest.mark.asyncio
async def test_schedule_then_unschedule(wf):
    env = await wf.execute(
        {"pipeline_id": "tick", "trigger": {"interval_seconds": 3600},
         "steps": [{"block": "memory", "input": {"key": "t", "value": 1}, "params": {"action": "set"}}]},
        {"action": "schedule"},
    )
    assert env["status"] == "success", env
    assert "tick" in wf._scheduled_tasks
    env = await wf.execute({"pipeline_id": "tick"}, {"action": "unschedule"})
    assert env["status"] == "success"
    assert wf._scheduled_tasks == {}


def test_scheduler_switch_and_step_cap_are_not_caller_settable():
    assert set(WorkflowBlock.call_config_keys) == {"default_timeout"}
