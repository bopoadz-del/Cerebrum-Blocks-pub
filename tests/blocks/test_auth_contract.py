"""auth: refusals are error envelopes; a minted key is persisted and usable."""

import asyncio
import json
import sys

import pytest

from app.blocks.auth import AuthBlock


def _run(coro):
    return asyncio.run(coro)


@pytest.fixture
def standalone(monkeypatch):
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


def _exec(block, input_data=None, **params):
    return _run(block.execute(input_data, params))


@pytest.mark.parametrize("action", ["explode", None, ""])
def test_unknown_or_missing_action_is_an_error(standalone, action):
    env = _exec(AuthBlock(), {"action": action} if action is not None else {})
    assert env["status"] == "error"
    assert "Unknown action" in env["result"]["error"]


@pytest.mark.parametrize("payload", ["cb_x", 7, [1], 2.5])
def test_non_object_input_is_refused(standalone, payload):
    env = _exec(AuthBlock(), payload, action="validate")
    assert env["status"] == "error"
    assert "input must be an object" in env["result"]["error"]


def test_unknown_role_is_refused(standalone):
    env = _exec(AuthBlock(), {"name": "n", "role": "emperor"}, action="create_key")
    assert env["status"] == "error"
    assert "Unknown role" in env["result"]["error"]


def test_created_key_validates_and_reports_usage_standalone(standalone):
    block = AuthBlock()
    env = _exec(block, {"name": "svc", "role": "pro", "owner": "team"}, action="create_key")
    assert env["status"] == "success", env
    key = env["result"]["api_key"]

    v = _exec(block, {"api_key": key}, action="validate")["result"]
    assert v["valid"] is True and v["role"] == "pro"

    _exec(block, {"api_key": key}, action="check_rate_limit")
    _exec(block, {"api_key": key}, action="check_rate_limit")
    usage = _exec(block, {"api_key": key}, action="get_usage")
    assert usage["status"] == "success"
    assert usage["result"]["current_window_requests"] == 2
    assert usage["result"]["remaining"] == usage["result"]["limit"] - 2

    listed = _exec(block, {"owner": "team"}, action="list_keys")["result"]
    # The key is shown once: a list names it by its digest and its first letters.
    assert [k["preview"] for k in listed["keys"]] == [key[:8] + "..."] and key not in str(listed)


@pytest.mark.parametrize(
    "action,payload",
    [
        ("revoke_key", {}),
        ("rotate_key", {}),
        ("get_usage", {}),
        ("check_permission", {"api_key": "cb_dev_key"}),
        ("validate", {"api_key": 12}),
    ],
)
def test_missing_or_bad_arguments_are_errors(standalone, action, payload):
    env = _exec(AuthBlock(), payload, action=action)
    assert env["status"] == "error", env


def test_master_key_is_not_caller_settable(standalone):
    block = AuthBlock()
    before = block.master_key
    _exec(block, {"api_key": "x"}, action="validate", master_key="attacker")
    assert block.config.get("master_key") != "attacker"
    assert block.master_key == before


@pytest.mark.parametrize("env", ["dev", "development", "local", "test", "testing", "production", ""])
@pytest.mark.parametrize("key", ["cb_dev_key", "cb_any_other_name"])
def test_a_key_the_store_does_not_hold_is_refused_in_every_env(standalone, monkeypatch, env, key):
    monkeypatch.setenv("ENV", env)
    monkeypatch.setenv("ENVIRONMENT", env)
    block = AuthBlock()
    told = _exec(block, {"api_key": key}, action="validate")["result"]
    assert told.get("valid") is False and "role" not in told, told
    allowed = _exec(block, {"api_key": key, "block": "chat"}, action="check_permission")
    assert allowed["status"] == "error" or allowed["result"].get("allowed") is False, allowed


@pytest.mark.parametrize("master", ["cb_master_one_secret_text", "zz-second-world-master"])
def test_health_shows_no_key_text(standalone, monkeypatch, master):
    block = AuthBlock()
    block.master_key = master
    shown = json.dumps(block.health())
    assert master[:4] not in shown and "preview" not in shown, shown
