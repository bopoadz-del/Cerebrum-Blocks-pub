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


# -- a step's declared params are honoured; types checked only where data flows


def _probe_platform():
    from app.core.universal_base import UniversalBlock

    seen = []

    class Emit(UniversalBlock):
        name = "emit_probe"
        ui_schema = {"input": {"type": "json"}, "output": {"type": "json"}}

        async def process(self, input_data, params=None):
            return {"mode": "flowed", "value": 7}

    class Record(UniversalBlock):
        name = "record_probe"
        ui_schema = {"input": {"type": "json"}, "output": {"type": "json"}}

        async def process(self, input_data, params=None):
            seen.append((input_data, dict(params or {})))
            return {"input_mode": (input_data or {}).get("mode"),
                    "param_mode": (params or {}).get("mode")}

    class Text(UniversalBlock):
        name = "text_probe"
        ui_schema = {"input": {"type": "text"}, "output": {"type": "json"}}

        async def process(self, input_data, params=None):
            seen.append((input_data, dict(params or {})))
            return {"got": input_data}

    registry = {"emit_probe": Emit, "record_probe": Record, "text_probe": Text}
    orch = OrchestratorBlock()
    orch.set_platform(registry, {}, lambda cls: cls())
    return orch, seen


def test_step_params_win_over_flowed_data_in_input_and_params():
    orch, seen = _probe_platform()
    env = _exec({"steps": [{"block": "emit_probe"},
                           {"block": "record_probe", "params": {"mode": "declared"}}]},
                block=orch, persist_steps=False)
    assert env["status"] == "success", env
    assert env["result"]["final_output"] == {"input_mode": "declared", "param_mode": "declared"}
    data, params = seen[-1]
    assert data["value"] == 7  # the rest of the flowed data still arrives


def test_step_params_are_fields_of_an_absent_input():
    orch, seen = _probe_platform()
    env = _exec({"steps": [{"block": "record_probe", "params": {"mode": "only_params"}}]},
                block=orch, persist_steps=False)
    assert env["result"]["final_output"] == {"input_mode": "only_params",
                                             "param_mode": "only_params"}


def test_untyped_text_block_gets_the_text_itself_not_a_wrapper():
    orch, seen = _probe_platform()
    env = _exec({"steps": [{"block": "text_probe", "params": {"action": "x"}}],
                 "initial_input": "plain words"}, block=orch, persist_steps=False)
    assert env["result"]["final_output"] == {"got": "plain words"}
    assert seen[-1][1] == {"action": "x"}


def test_skills_step_with_action_in_params_and_text_input():
    """params={"action": "hints"} + the deliverable as text: answered, not
    'No deliverable or workflow specified'."""
    listed = _exec({"steps": [{"block": "skills", "params": {"action": "list"}}]})
    name = listed["result"]["final_output"]["deliverables"][0]["type"]
    env = _exec({"steps": [{"block": "skills", "params": {"action": "hints"}}],
                 "initial_input": name})
    assert env["status"] == "success", env
    assert env["result"]["final_output"]["deliverable"] == name
    env = _exec({"steps": [{"block": "skills", "params": {"action": "hints"}, "input": name}]})
    assert env["result"]["final_output"]["deliverable"] == name


def test_skills_step_params_override_what_flowed_from_the_previous_step():
    listed = _exec({"steps": [{"block": "skills", "params": {"action": "list"}}]})
    workflows = [w["type"] for w in listed["result"]["final_output"]["workflows"]]
    first, second = workflows[0], workflows[1]
    env = _exec({"steps": [
        {"block": "skills", "params": {"action": "workflow", "workflow": first}},
        {"block": "skills", "params": {"action": "workflow", "workflow": second}},
    ]}, fail_fast=False)
    assert env["result"]["final_output"]["workflow"] == second


def test_step_with_its_own_input_is_not_type_checked_against_the_previous_output():
    # emit_probe produces JSON and text_probe takes text, but the second step
    # names its own input: nothing flows, so the chain is valid.
    orch, _ = _probe_platform()
    env = _exec({"steps": [{"block": "emit_probe"},
                           {"block": "text_probe", "input": "own words"}]},
                block=orch, persist_steps=False)
    assert env["status"] == "success", env
    assert env["result"]["validation_errors"] == []
    assert env["result"]["final_output"] == {"got": "own words"}


def test_step_that_takes_no_input_is_not_type_checked():
    orch, seen = _probe_platform()
    env = _exec({"steps": [{"block": "emit_probe"},
                           {"block": "text_probe", "input": None, "params": {"k": 1}}]},
                block=orch, persist_steps=False)
    assert env["status"] == "success", env
    assert seen[-1][0] == {"k": 1}


def test_flowing_data_of_the_wrong_type_is_still_refused():
    orch, _ = _probe_platform()
    env = _exec({"steps": [{"block": "emit_probe"}, {"block": "text_probe"}]},
                block=orch, persist_steps=False)
    assert env["status"] == "error"
    assert env["result"]["error"] == "Chain validation failed"


def test_explicit_input_chain_passes_validation_with_fail_fast_on():
    env = _exec({"steps": [
        {"block": "skills", "params": {"action": "list"}},
        {"block": "config", "input": {"action": "get", "block": "chat"}},
    ]})
    assert env["status"] == "success", env
    assert env["result"]["validation_passed"] is True


# -- a step whose params fully set its work does not consume the previous output

_HOTEL_DOC = ("Northwind Harbour Hotel - monthly report\n"
              "Total revenue: $4.2 million\nOccupancy: 81.5%\n")


@pytest.mark.parametrize("second", [
    {"block": "vector", "params": {"action": "count"}},
    {"block": "skills", "params": {"action": "list"}},
    {"block": "queue", "params": {"action": "list"}},
    {"block": "config", "params": {"action": "get_all"}},
    {"block": "storage", "params": {"action": "list"}},
    {"block": "vector_search", "params": {"operation": "list_collections"}},
    {"block": "workflow", "params": {"action": "list"}},
    {"block": "notification", "params": {"action": "health"}},
])
def test_catalogue_step_after_a_differently_typed_output_is_a_valid_chain(second):
    # hotel_v2 produces HotelAnalysis; a list/catalogue/count action takes
    # no input payload, so nothing flows into it and its declared input type
    # is irrelevant.
    env = _exec({"steps": [{"block": "hotel_v2"}, second], "initial_input": _HOTEL_DOC},
                persist_steps=False)
    assert env["status"] == "success", env
    res = env["result"]
    assert res["validation_errors"] == []
    assert [r["success"] for r in res["results"]] == [True, True]


def test_step_whose_params_give_every_required_field_takes_none_of_the_flow():
    # legal_v2 produces LegalAnalysis; retail_v2 requires 'text', which the
    # step gives itself -- it analyses that text, not the flowed analysis.
    env = _exec({"steps": [
        {"block": "legal_v2"},
        {"block": "retail_v2", "params": {"text": "Store 12 weekly report\nNet sales: $9.9 million"}},
    ], "initial_input": "This Agreement is made between Alpha Ltd and Beta LLC."},
        persist_steps=False)
    assert env["status"] == "success", env
    assert env["result"]["final_output"]["financials"]["total_revenue"]["value"] == 9_900_000


@pytest.mark.parametrize("second", [
    {"block": "skills", "params": {"action": "hints"}},
    {"block": "image"},
    {"block": "retail_v2"},
])
def test_a_step_that_takes_the_previous_output_is_still_type_checked(second):
    env = _exec({"steps": [{"block": "legal_v2"}, second],
                 "initial_input": "This Agreement is made between Alpha Ltd and Beta LLC."},
                persist_steps=False)
    assert env["status"] == "error"
    assert env["result"]["error"] == "Chain validation failed"


def test_input_free_actions_are_declared_in_the_manifest():
    import json
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    from app.blocks import get_block

    for block_id in ("vector", "skills", "queue", "config", "storage", "vector_search",
                     "workflow", "notification", "monitoring", "auth", "event_bus",
                     "traffic_manager", "medical_ehr_connector"):
        manifest = json.loads((root / "block_registry" / block_id / "block.json").read_text())
        dispatch = next(i for i in manifest["inputs"] if i["name"] in ("action", "operation"))
        assert dispatch["input_free"] == list(get_block(block_id).INPUT_FREE_ACTIONS)
        assert set(dispatch["input_free"]) <= set(dispatch["options"])
