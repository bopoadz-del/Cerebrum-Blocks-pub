"""UniversalBlock.execute contract shared by every block.

* A refusal is an error envelope: a result whose ``status`` is a failure
  status, or that carries an ``error`` without claiming success, must never
  reach a caller with envelope status ``success``.
* Declared configuration inputs (``default_config`` keys) supplied through
  ``params`` -- the only way the Store adapter can supply them -- are honoured
  for that call and do not leak into the next one.
* ``resolve_block`` finds sibling blocks from the Store registry when no
  platform is injected (standalone container) and defers to the platform's
  registry when one is.
"""

import asyncio
import sys

import pytest

from app.core.universal_base import (
    UniversalBlock,
    construct_block,
    result_is_refusal,
)


def _run(coro):
    return asyncio.run(coro)


class _Echo(UniversalBlock):
    name = "echo_probe"
    default_config = {"threshold": 1, "mode": "a", "api_base": "https://internal"}
    call_config_keys = ("threshold", "mode")

    async def process(self, input_data, params=None):
        if isinstance(input_data, dict) and "return" in input_data:
            return input_data["return"]
        return {
            "threshold": self.config.get("threshold"),
            "mode": self.config["mode"],
            "has_mode": "mode" in self.config,
        }


@pytest.mark.parametrize(
    "result",
    [
        {"error": "Unknown action: nope"},
        {"status": "error", "error": "x"},
        {"status": "ERROR", "detail": "y"},
        {"success": False, "error": "z"},
        # what blocks answer when they did not do it, each in its own words
        {"status": "refused", "reason": "work has started on A"},
        {"status": "Refused"},
        {"status": "failed", "reason": "no writer transport is wired", "coverage": None, "provenance": [], "evidence": [], "data": None},
        {"status": "failed", "answer": None, "error": "the sample could not be taken"},
        {"status": "unavailable", "reason": "SAP is not set up", "missing": ["SAP_USER"]},
        {"status": "unknown", "reason": "the service did not answer", "sent": None},
        {"block_id": "b", "status": "failed", "result": None, "error": "a loop: A, B"},
        {"run_id": "r7", "status": "failed", "success": False, "error": "pipeline failed: step one"},  # this call's own run
    ],
)
def test_refusal_results_produce_error_envelope(result):
    assert result_is_refusal(result)
    env = _run(_Echo().execute({"return": result}))
    assert env["status"] == "error"
    assert env["confidence"] == 0.0
    assert env["result"] == result


@pytest.mark.parametrize(
    "result",
    [
        {"answer": 1},
        {"success": True, "error": "a warning the block chose to report"},
        {"status": "ok", "error": None},
        {"status": "partial", "error": "one source unavailable"},
        {"job_id": "j1", "status": "failed"},  # a job's state is an answer
        {"job_id": "j1", "status": "failed", "error": "it ran out of memory"},
        {"run_id": "r7", "status": "unknown", "reason": "the worker has not reported"},
        {"block_id": "v", "status": "failed", "result": {"overall": "fail"}, "error": None},  # a verdict
        {"status": "partial", "reason": "2 of 3 rows had a price", "coverage": 0.67},
        {"device": "d1", "status": "unknown"},
        "plain text",
    ],
)
def test_non_refusals_stay_success(result):
    assert not result_is_refusal(result)
    env = _run(_Echo().execute({"return": result}))
    assert env["status"] == "success"


def test_declared_config_inputs_apply_per_call_via_params():
    block = _Echo()
    env = _run(block.execute({}, {"threshold": 7, "mode": "b"}))
    assert env["result"]["threshold"] == 7
    assert env["result"]["mode"] == "b"
    # The override is scoped to that call.
    env = _run(block.execute({}, {}))
    assert env["result"]["threshold"] == 1
    assert env["result"]["mode"] == "a"
    # Undeclared params never become config.
    env = _run(block.execute({}, {"not_declared": 3}))
    assert "not_declared" not in block.config


def test_config_keys_not_opted_in_are_never_caller_settable():
    class _Probe(_Echo):
        async def process(self, input_data, params=None):
            return {"api_base": self.config.get("api_base")}

    env = _run(_Probe().execute({}, {"api_base": "https://attacker.example"}))
    assert env["result"]["api_base"] == "https://internal"


def test_no_block_opts_secrets_or_locations_into_call_config():
    """Whole-roster guard: per-call config is for tunables only."""
    import re
    from app.blocks import BLOCK_REGISTRY, get_block

    risky = re.compile(
        r"(key|secret|token|pass|password|url|host|dir|directory|path|file|"
        r"redact|endpoint|base)$|^(master|api)_",
        re.I,
    )
    offenders = {}
    for name in list(BLOCK_REGISTRY.keys()):
        try:
            cls = get_block(name)
        except Exception:
            continue
        keys = getattr(cls, "call_config_keys", ()) or ()
        bad = [k for k in keys if risky.search(k)]
        if bad:
            offenders[name] = bad
    assert not offenders, offenders


def test_construct_block_falls_back_to_no_arg_constructor():
    class _NoArgs(UniversalBlock):
        name = "noargs_probe"

        def __init__(self):
            super().__init__()

        async def process(self, input_data, params=None):
            return {}

    assert isinstance(construct_block(_NoArgs), _NoArgs)
    assert isinstance(construct_block(_Echo, {"threshold": 3}), _Echo)
    assert construct_block(_Echo, {"threshold": 3}).config["threshold"] == 3


@pytest.fixture
def standalone(monkeypatch):
    """The Store container: the API server module is not loaded."""
    monkeypatch.delitem(sys.modules, "app.dependencies", raising=False)


def test_resolve_block_standalone_uses_store_registry(standalone):
    from app.blocks import get_block

    block = _Echo()
    storage = block.resolve_block("storage")
    assert storage is not None
    assert isinstance(storage, get_block("storage"))
    # One instance per caller, so consecutive calls share state.
    assert block.resolve_block("storage") is storage
    assert block.resolve_block("no_such_block_anywhere") is None
    assert block.resolve_block("") is None
    assert block.resolve_block(42) is None


def test_resolve_block_standalone_still_applies_the_tier_gate(standalone):
    from app.core import security

    t1 = security._in_request.set(True)
    t2 = security._current_auth.set({"tier": "standard", "user": "u"})
    try:
        with pytest.raises(Exception):
            _Echo().resolve_block("storage")  # restricted primitive
        assert _Echo().resolve_block("translate") is not None
    finally:
        security._current_auth.reset(t2)
        security._in_request.reset(t1)


def test_resolve_block_inside_server_uses_server_instances():
    import app.dependencies as deps

    inst = _Echo().resolve_block("translate")
    assert inst is deps.get_block_instance("translate")
    assert _Echo().resolve_block("no_such_block_anywhere") is None


def test_resolve_block_prefers_wired_dependency():
    block = _Echo()
    sentinel = object()
    block.wire("storage", sentinel)
    assert block.resolve_block("storage") is sentinel


def test_resolve_block_platform_registry_is_authoritative():
    created = []

    class _Fake:
        pass

    def create(cls):
        created.append(cls)
        return cls()

    block = _Echo()
    block._registry = {"fake": _Fake}
    block._instance_cache = {}
    block._create_block_fn = create
    inst = block.resolve_block("fake")
    assert isinstance(inst, _Fake)
    assert block._instance_cache["fake"] is inst
    assert block.resolve_block("fake") is inst
    assert created == [_Fake]
    # A name the platform did not register is not pulled in behind its back.
    assert block.resolve_block("storage") is None
