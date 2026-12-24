"""sandbox, code and library_container hold to the one rule: a caller's code runs apart, or here where the operator says so, or not at all."""

from __future__ import annotations

import asyncio
import os
import sys
import time

import pytest

from app.blocks.code import CodeBlock
from app.blocks.library_container import _FORMULA_CATALOGUE, LibraryContainerBlock
from app.blocks.sandbox import SandboxBlock

SETTINGS = ("SANDBOX_RUNNER_URL", "SANDBOX_ALLOW_IN_PROCESS")


@pytest.fixture(autouse=True)
def _nothing_is_set(monkeypatch, tmp_path):
    for name in SETTINGS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # the sandbox block keeps its audit file in the working folder


@pytest.fixture
def allowed(monkeypatch):
    monkeypatch.setenv("SANDBOX_ALLOW_IN_PROCESS", "1")


@pytest.fixture
def runner(monkeypatch):
    import httpx

    seen = {"sent": [], "status_code": 200, "answer": {"status": "ok", "result": 42, "stdout": "hi\n", "stderr": "", "exit_code": 0, "elapsed_ms": 3}}

    class _Reply:
        status_code = property(lambda self: seen["status_code"])

        def json(self):
            return seen["answer"]

    async def post(self, url, *, json=None, **_):
        seen["sent"].append(json)
        return _Reply()

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("SANDBOX_RUNNER_URL", "http://runner:8001")
    return seen


def _sandbox(config=None, **given):
    return asyncio.run(SandboxBlock(config=config).process({"action": "execute", **given}))


def _code(given, **params):
    return asyncio.run(CodeBlock().process(given, params))


def _evaluate(expression, variables=None, backend="sympy"):
    return asyncio.run(LibraryContainerBlock().process({"action": "evaluate", "backend": backend, "expression": expression, "variables": variables or {}}))


# ── nothing set: refused, with what to set, and nothing has run ──────────────


@pytest.mark.parametrize("level", [None, "none", "permissive", "strict", "isolated", "anything"])
@pytest.mark.parametrize("language,text", [("python", "result = 1"), ("javascript", "console.log(1)"), ("bash", "echo hello")])
def test_the_sandbox_refuses_at_every_level(level, language, text):
    out = _sandbox(code=text, language=language, **({"level": level} if level else {}))
    assert out["success"] is False and out["blocked"] is True and "SANDBOX_RUNNER_URL" in out["error"] and "result" not in out
    assert level == "isolated" or "SANDBOX_ALLOW_IN_PROCESS" in out["error"]


@pytest.mark.parametrize("language", ["python", "javascript"])
def test_the_code_block_refuses_and_writes_nothing(language, tmp_path):
    mark = tmp_path / "ran"
    out = _code(f"open({str(mark)!r}, 'w').write('x')", language=language)
    assert out["status"] == "error" and out["error_kind"] == "unavailable" and "SANDBOX_ALLOW_IN_PROCESS" in out["error"]
    assert not mark.exists() and out["lines_executed"] == 0


@pytest.mark.parametrize("backend,text", [
    ("sympy", "__import__('os').getcwd()"), ("sympy", "solve(x**2 - 4, x)"), ("sympy", "a.b"), ("sympy", "[1]"), ("sympy", "x + 1"), ("sympy", "'a' * 9"),
    ("sympy", "1 if 2 else 3"), ("sympy", "(lambda: 1)()"), ("sympy", "1" + "+1" * 200), ("sympy", "True + 1"),
    ("pint", "100 meter / 2 second"), ("pint", "().__class__.__base__.__subclasses__()"), ("pint", "9**9**9**9 m"),
])
def test_what_is_more_than_a_sum_is_refused_with_what_to_set(backend, text):
    started = time.monotonic()
    out = _evaluate(text, backend=backend)
    assert out["status"] == "error" and out["error_kind"] == "unavailable" and "SANDBOX_ALLOW_IN_PROCESS" in out["error"] and "result" not in out
    assert time.monotonic() - started < 5


@pytest.mark.parametrize("value", ["__import__('os').getcwd()", [1], {"a": 1}, True, None, float("nan"), "9**9**9 m"])
def test_a_named_value_that_is_no_figure_is_not_read_as_code(value):
    for backend in ("sympy", "pint"):
        assert _evaluate("a + 1", {"a": value}, backend)["status"] == "error"


# ── what stays, with nothing set ─────────────────────────────────────────────


@pytest.mark.parametrize("text,variables,answer", [
    ("2+3*4", {}, 14), ("2^3*4", {}, 32), ("-(7 - 2) / 4", {}, -1.25), ("7 // 2 + 7 % 4", {}, 6), (" 1.5e3 ", {}, 1500), (5, {}, 5), ("a * b ** 2", {"a": 3, "b": 2}, 12),
])
def test_a_plain_sum_is_worked_out(text, variables, answer):
    assert _evaluate(text, variables)["result"] == answer


@pytest.mark.parametrize("text", ["9**9**9", "1/0", "(-8)**(1/3)", "1e999", "10**308 * 10"])
def test_a_sum_without_a_finite_answer_is_an_error_at_once(text):
    started = time.monotonic()
    out = _evaluate(text)
    assert out["status"] == "error" and "SANDBOX" not in out["error"] and time.monotonic() - started < 2


def test_the_stores_own_formulas_go_on():
    worked = {f["name"]: _evaluate(f["expression"], f["sample_input"], f["backend"]) for f in _FORMULA_CATALOGUE}
    assert worked["earned_value_eac"]["result"] == pytest.approx(1_000_000 / 0.85)
    assert (worked["pipe_flow_velocity"]["magnitude"], worked["pipe_flow_velocity"]["unit"]) == (5.0, "meter / second")
    assert all(out["status"] == "success" or "not installed" in out["error"] for out in worked.values())


@pytest.mark.parametrize("given", [{"backend": 5}, {"backend": "perl"}, {"expression": "   "}, {"expression": ["1"]}, {"variables": [1]}, {"variables": {"a b": 1}}])
def test_a_wrong_type_is_an_error_and_no_crash(given):
    asked = {"action": "evaluate", "backend": "sympy", "expression": "1+1", **given}
    out = asyncio.run(LibraryContainerBlock().process(asked))
    assert out["status"] == "error" and out["error"]


def test_reading_code_needs_nothing_set():
    out = _code("import os\ndef f(): return os.system('x')", operation="analyze")
    assert out["valid"] is True and out["functions"] == ["f"] and any("os.system" in i for i in out["issues"])
    assert _code("a\0b", operation="analyze")["valid"] is False
    safe = asyncio.run(SandboxBlock().process({"action": "check_safety", "code": "eval('1')"}))
    assert safe["safe"] is False


# ── the operator allows it here ──────────────────────────────────────────────


def test_where_the_operator_allows_it_each_runs_here(allowed):
    out = _sandbox(code="print('a'); result = round(math.sqrt(n), 1)", inputs={"n": 42.25})
    assert (out["success"], out["result"], out["stdout"], out["sandboxed"]) == (True, 6.5, "a\n", False)
    ran = _code("import sys; print('hello'); sys.exit(3)")
    assert (ran["status"], ran["output"].strip(), ran["exit_code"]) == ("error", "hello", 3)
    assert _evaluate("solve(x**2 - 4, x)")["raw"] == "[-2, 2]"
    assert _evaluate("100 meter / t", {"t": "2 second"}, "pint")["magnitude"] == 50.0
    assert _evaluate("x + a", {"a": 1})["raw"] == "x + 1"


def test_isolated_code_never_runs_here(allowed):
    assert _sandbox(code="result = 1", level="isolated")["blocked"] is True


def test_a_program_gets_no_secret(allowed, monkeypatch):
    monkeypatch.setenv("SOMETHING_API_KEY", "not-for-the-code")
    assert _code("import os; print(os.environ.get('SOMETHING_API_KEY'))")["output"].strip() == "None"


@pytest.mark.parametrize("run", [
    lambda: _sandbox(code="result = 9**9**9", config={"max_cpu_time": 2}),
    lambda: _code("import subprocess, sys; subprocess.run([sys.executable, '-c', 'while True: pass'])", timeout=2),
])
def test_nothing_outlives_the_limit(allowed, run):
    started = time.monotonic()
    out = run()
    assert "timed out" in out["error"] and time.monotonic() - started < 40


@pytest.mark.skipif(sys.platform == "win32", reason="echo is no program of its own on Windows")
def test_a_command_gets_no_shell(allowed, tmp_path):
    out = _sandbox(code=f"echo hi; touch {tmp_path}/ran", language="bash")
    assert out["stdout"].startswith("hi; touch") and not (tmp_path / "ran").exists()


# ── the runner ───────────────────────────────────────────────────────────────


def test_the_runner_is_used_first(runner, allowed):
    assert _sandbox(code="result = math.pi")["result"] == 42 and _code("print('hi')")["output"] == "hi\n"
    assert [r["language"] for r in runner["sent"]] == ["python", "python"] and runner["sent"][0]["code"].startswith("import math\n")


@pytest.mark.parametrize("status_code,answer", [(503, {}), (200, []), (200, None)])
def test_a_runner_without_an_answer_is_a_refusal(runner, status_code, answer):
    runner.update(status_code=status_code, answer=answer)
    for out in (_sandbox(code="result = 1"), _code("print(1)")):
        assert "did not answer" in out["error"] and "SANDBOX_ALLOW_IN_PROCESS" in out["error"]


# ── requests that are no requests ────────────────────────────────────────────


@pytest.mark.parametrize("given", [{}, {"code": "  "}, {"code": 5}, {"code": "x=1", "language": 5}, {"code": "x=1", "language": "perl"}, {"code": "x=1", "policy": ["a"]},
                                   {"code": "x=1", "policy": "none such"}, {"code": "x=1", "inputs": [1]}])
def test_the_sandbox_refuses_what_it_cannot_read(allowed, given):
    assert _sandbox(**given)["error"]


@pytest.mark.parametrize("given", [None, "  ", 5, ["x"], {"code": 5}, {"code": "x=1", "language": 5}, {"code": "x=1", "timeout": "x"}, {"code": "x=1", "timeout": 10 ** 9}, {"code": "x=1", "operation": "lint"}])
def test_the_code_block_refuses_what_it_cannot_read(allowed, given):
    out = _code(given)
    assert out["status"] == "error" and out["error"] and "exit_code" not in out


@pytest.mark.parametrize("given", [{"name": "default"}, {"max_cpu_time": 10 ** 9}, {"max_cpu_time": "5"}, {"max_memory_mb": 0}, {"allowed_modules": "os"}])
def test_a_request_cannot_lift_the_limits_by_a_policy(given):
    assert asyncio.run(SandboxBlock().process({"action": "create_policy", "name": "mine", **given}))["error"]


def test_a_policy_with_another_module_does_not_open_the_jail(allowed):
    async def ask():
        block = SandboxBlock()
        assert (await block.process({"action": "create_policy", "name": "mine", "allowed_modules": ["os"]}))["created"] is True
        return await block.process({"action": "execute", "policy": "mine", "code": "result = os.getpid()"})
    out = asyncio.run(ask())
    assert out["success"] is False and "blocked" in out["error"] and os.getpid()
