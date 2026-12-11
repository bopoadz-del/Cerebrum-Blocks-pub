"""skills: the action and its arguments are read from the input object too
(the Store adapter passes the caller's input separately from params)."""

import asyncio

import pytest

from app.blocks.skills import SkillsBlock


def _exec(input_data=None, **params):
    return asyncio.run(SkillsBlock().execute(input_data, params))


def test_action_in_input_object_is_honoured():
    via_input = _exec({"action": "list"})
    via_params = _exec(None, action="list")
    assert via_input["status"] == "success"
    assert via_input["result"] == via_params["result"]


def test_deliverable_in_input_object_is_honoured():
    listed = _exec(None, action="list")["result"]
    name = next(iter(listed["deliverables"])) if isinstance(listed.get("deliverables"), dict) \
        else listed["deliverables"][0]
    name = name if isinstance(name, str) else name.get("type") or name.get("name")
    env = _exec({"action": "validation", "deliverable": name})
    assert env["status"] == "success", env


@pytest.mark.parametrize("payload", [5, [1], {"deliverable": 3}, {"action": ["list"]}])
def test_malformed_input_is_refused(payload):
    assert _exec(payload)["status"] == "error"
