"""Code that came with a request runs in the separate runner, or on this machine where the operator says so, or not at all."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import pathlib
import time

import pytest

from app.blocks.formula_executor import FormulaExecutorBlock
from app.blocks.formula_executor_v2 import FormulaExecutorV2Block
from app.core.sandbox import run_sandboxed

REPO = pathlib.Path(__file__).resolve().parents[1]
OUT_OF_THE_JAIL = "result = str(sp.sympify(\"__import__('os').getcwd()\"))"


@pytest.fixture(autouse=True)
def _nothing_is_set(monkeypatch):
    monkeypatch.delenv("SANDBOX_RUNNER_URL", raising=False)
    monkeypatch.delenv("SANDBOX_ALLOW_IN_PROCESS", raising=False)


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")


@pytest.fixture
def runner(monkeypatch):
    """A stand-in for the runner: what it was sent, and the answer it gives."""
    import httpx

    seen = {"sent": [], "status_code": 200, "answer": {"status": "ok", "result": 12.5, "stdout": "", "stderr": ""}}

    class _Reply:
        status_code = property(lambda self: seen["status_code"])

        def json(self):
            if isinstance(seen["answer"], Exception):
                raise seen["answer"]
            return seen["answer"]

    async def post(self, url, *, json=None, **_):
        seen["sent"].append({"url": url, **(json or {})})
        if seen["status_code"] is None:
            raise httpx.ConnectError("down")
        return _Reply()

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("SANDBOX_RUNNER_URL", "http://runner:8001/")
    return seen


def _custom(code, values=None, **more):
    return asyncio.run(FormulaExecutorBlock().process({"custom_code": code, "input_values": values or {}, **more}))


class _Written(FormulaExecutorV2Block):
    """The block with a stand-in for the model; it counts what it was asked."""

    def __init__(self, *codes):
        super().__init__()
        self.codes, self.asked = list(codes), 0

    async def _call_llm(self, prompt):
        self.asked += 1
        return self.codes.pop(0)


def _task(block, **variables):
    return asyncio.run(block.process({"task": "area", "variables": variables}))


@pytest.mark.parametrize("code", ["result = 1 + 1", OUT_OF_THE_JAIL, "result = str(np.loadtxt(__file__, dtype=str))"])
def test_with_nothing_set_a_callers_code_is_refused_and_the_answer_says_what_to_set(code):
    out = _custom(code)
    assert out["status"] == "error" and out["error_kind"] == "unavailable" and "execution_result" not in out
    assert "SANDBOX_RUNNER_URL" in out["error"] and "SANDBOX_ALLOW_IN_PROCESS" in out["error"]


def test_with_nothing_set_the_model_is_not_even_asked():
    block = _Written("result = a * b")
    out = _task(block, a=2, b=3)
    assert out["status"] == "error" and block.asked == 0 and out["error_kind"] == "unavailable"
    assert "SANDBOX_ALLOW_IN_PROCESS" in out["error"] and "grounding" in out


def test_the_jail_itself_is_off_until_the_operator_says_so(monkeypatch):
    assert run_sandboxed("result = 1").success is False
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "0")
    assert run_sandboxed("result = 1").success is False
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "true")
    assert run_sandboxed("result = 1").result == 1


@pytest.mark.parametrize("key", ["SANDBOX_ALLOW_IN_PROCESS", "allow_in_process", "level", "config"])
def test_a_request_cannot_give_itself_leave(key):
    assert _custom("result = 1", **{key: "1"})["status"] == "error"


def test_the_stores_own_formulas_need_nothing_set():
    sizes = {"length_m": 10, "width_m": 8, "thickness_m": "200 mm"}
    out = asyncio.run(FormulaExecutorBlock().process({"formula_key": "concrete_volume", "input_values": sizes}))
    assert out["result"]["volume_m3"] == 16.0


def test_where_the_operator_allows_it_the_code_runs_here(allowed):
    assert _custom("result = round(math.sqrt(a) + sum(rows), 3)", {"a": 16, "rows": [1, 2]})["execution_result"] == 7.0
    assert _custom("result = np.array([a, 2, 3])", {"a": 1})["execution_result"] == [1, 2, 3]
    block = _Written("result = a *", "result = a * b")
    out = _task(block, a=2, b=3)
    assert (out["status"], out["result"], out["attempts"]) == ("success", 6, 2)


@pytest.mark.parametrize("code", ["result = 9**9**9", "while True: pass"])
def test_nothing_outlives_the_time_limit(allowed, code):
    """One long power holds Python itself, so a thread could not be stopped: it went on for as long as the server did."""
    block = FormulaExecutorBlock(config={"timeout_seconds": 3})
    start = time.monotonic()
    out = asyncio.run(block.process({"custom_code": code, "input_values": {}}))
    assert out["status"] == "error" and "timed out" in out["error"]
    assert time.monotonic() - start < 15


def test_the_child_is_given_no_secret(allowed, monkeypatch):
    monkeypatch.setenv("SOMETHING_API_KEY", "not-for-the-code")
    out = _custom("result = str(sp.sympify(\"str(__import__('os').environ.get('SOMETHING_API_KEY'))\"))")
    assert "not-for-the-code" not in json.dumps(out)


def test_the_runner_is_used_when_it_is_set(runner):
    out = _custom("result = math.sqrt(a)", {"a": 156.25})
    assert (out["status"], out["execution_result"]) == ("success", 12.5)
    (sent,) = runner["sent"]
    assert sent["url"] == "http://runner:8001/exec" and sent["input_values"] == {"a": 156.25}
    assert "import math" in sent["code"]  # the name a caller may use without importing it
    assert _task(_Written("result = a"), a=1)["result"] == 12.5 and len(runner["sent"]) == 2


@pytest.mark.parametrize("status_code,answer", [(None, {}), (503, {}), (200, []), (200, ValueError("no JSON"))])
def test_a_runner_that_does_not_answer_is_a_refusal_and_not_a_run_here(runner, status_code, answer, monkeypatch):
    runner.update(status_code=status_code, answer=answer)
    out = _custom("result = 5 + 5")
    assert out["status"] == "error" and out["error_kind"] == "unavailable" and "did not answer" in out["error"]
    block = _Written("result = 5 + 5", "result = 5 + 5")
    assert _task(block)["error_kind"] == "unavailable" and block.asked == 1  # other code would not run either
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    assert _custom("result = 5 + 5")["execution_result"] == 10


def test_code_that_failed_in_the_runner_is_not_run_again_here(runner, monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")
    runner["answer"] = {"status": "error", "stderr": "NameError: b", "result": None}
    assert "NameError: b" in _custom("result = 5")["error"]
    runner["answer"] = {"status": "timeout", "timed_out": True}
    assert "timed out" in _custom("result = 5")["error"]


def test_a_value_that_cannot_be_passed_is_named_and_does_not_crash(allowed):
    block = _Written("result = 1", "result = 1")
    out = _task(block, a=float("nan"))
    assert out["status"] == "error" and "cannot be passed" in out["error"] and block.asked == 1


def test_the_runner_takes_true_false_and_nothing_as_values(tmp_path):
    """They were written into the code as true, false and null, which Python does not know."""
    spec = importlib.util.spec_from_file_location("runner_server", REPO / "sandbox-runner" / "server.py")
    server = importlib.util.module_from_spec(spec)
    import sys
    sys.modules["runner_server"] = server
    try:
        spec.loader.exec_module(server)
        written = {}

        async def spawn(*, argv, **_):
            written["code"] = pathlib.Path(argv[-1]).read_text(encoding="utf-8")

        server._spawn = spawn
        asked = server.ExecRequest(code="answer = [yes, no, none, name]", input_values={"yes": True, "no": False, "none": None, "name": "a\"'\n"})
        asyncio.run(server._run_python(asked, tmp_path, 0.0))
    finally:
        del sys.modules["runner_server"]
    names = {}
    exec(written["code"], names)  # noqa: S102 - the code this test wrote
    assert names["answer"] == [True, False, None, "a\"'\n"]
