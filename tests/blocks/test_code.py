"""Tests for Code Block."""

import asyncio
import importlib.util
import json as json_module
import sys
from pathlib import Path

import httpx
import pytest
from app.blocks import CodeBlock


@pytest.fixture
def code_block():
    return CodeBlock()


@pytest.mark.asyncio
async def test_code_block_execute_structure(code_block):
    """Test that Code block returns standardized JSON structure."""
    result = await code_block.execute(
        "print('hello')",
        {"operation": "execute", "language": "python"}
    )
    
    # Assert standardized keys
    assert "block" in result
    assert result["block"] == "code"
    assert "request_id" in result
    assert "status" in result
    assert "result" in result
    assert "confidence" in result
    assert "metadata" in result
    assert "source_id" in result
    assert "processing_time_ms" in result


@pytest.mark.asyncio
async def test_code_block_metadata(code_block):
    """Test Code block metadata."""
    assert code_block.name == "code"
    assert code_block.config.version == "2.0"
    assert "result" in code_block.config.supported_outputs
    assert "analysis" in code_block.config.supported_outputs
    assert code_block.config.requires_api_key == False


@pytest.mark.asyncio
async def test_code_block_analyze(code_block):
    """Test Code block analyze operation."""
    code = """
def hello():
    return "world"
"""
    result = await code_block.execute(
        code,
        {"operation": "analyze", "language": "python"}
    )
    
    assert result["block"] == "code"
    assert result["result"]["operation"] == "analyze"


@pytest.mark.asyncio
async def test_code_block_lint(code_block):
    """There is no lint operation: it ran the code instead. It is refused."""
    result = await code_block.execute(
        "x = 1; y = 2",
        {"operation": "lint", "language": "python"}
    )
    
    assert result["block"] == "code"
    assert result["result"]["operation"] == "lint"
    assert result["status"] == "error" and "Unknown operation" in result["result"]["error"]


def _modules_and_functions(code):
    out = asyncio.run(CodeBlock().process({"code": code}, {"operation": "analyze"}))
    assert out["status"] == "success" and out["valid"] is True
    return out["imports"], out["functions"]


@pytest.mark.parametrize("code,imports", [
    ("import json, socket\nsocket.socket()", ["json", "socket"]), ("import os, sys", ["os", "sys"]), ("import os.path as p, numpy as np", ["os.path", "numpy"]),
    ("from socket import create_connection, socket", ["socket"]), ("from os import system\nimport os", ["os"]), ("from . import a, b\nfrom ..c import d\nfrom .e import *", [".a", ".b", "..c", ".e"]),
    ("def f():\n  import ssl, http.client", ["ssl", "http.client"]), ("x = 1", []),
])
def test_analyze_names_every_module_of_every_import_line(code, imports):
    assert _modules_and_functions(code)[0] == imports


def test_analyze_names_async_functions_too():
    assert _modules_and_functions("async def fetch():\n  pass\ndef g(): pass\nclass A:\n  async def h(self): pass\n  def k(self): pass")[1] == ["fetch", "g", "h", "k"]


@pytest.fixture
def through_the_runner(monkeypatch):
    """The block and the runner's own code (sandbox-runner/server.py), with only the wire between them left out."""
    path = Path(__file__).resolve().parents[2] / "sandbox-runner" / "server.py"
    spec = importlib.util.spec_from_file_location("runner_beside_the_code_block", path)
    runner = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, runner)
    spec.loader.exec_module(runner)

    class Answer:
        status_code = 200

        def __init__(self, body):
            self.json = lambda: body

    async def post(_client, url, json):
        assert url == "http://runner/exec"
        return Answer(json_module.loads((await runner.exec_endpoint(runner.ExecRequest(**json))).model_dump_json()))

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("SANDBOX_RUNNER_URL", "http://runner")
    monkeypatch.delenv("SANDBOX_ALLOW_IN_PROCESS", raising=False)
    return lambda code: asyncio.run(CodeBlock().process({"code": code}, {"operation": "execute"}))


def test_a_long_output_through_the_runner_is_told_as_cut_and_keeps_its_result(through_the_runner):
    out = through_the_runner("print('b' * 300000)\nresult = 42")
    assert (out["status"], out["result"], out["output_cut_short"], out["stderr_cut_short"]) == ("success", 42, True, False)
    assert out["output"] == "b" * 262144
    out = through_the_runner("import sys\nprint('b' * 262144, end='')\nsys.stderr.write('e' * 262145)\nresult = {'n': [1, 2]}")
    assert (out["result"], out["output_cut_short"], out["output"], out["stderr_cut_short"]) == ({"n": [1, 2]}, False, "b" * 262144, True)


def test_a_result_too_long_for_the_runner_is_said_to_be_left_out(through_the_runner):
    out = through_the_runner("print('all done')\nresult = 'r' * 300000")
    assert out["result"] is None and out["output"] == "all done" and out["output_cut_short"] is False
    assert "300002 characters" in out["result_left_out"]  # with its two quotation marks
    assert "result_left_out" not in through_the_runner("result = None")


def test_a_runner_that_does_not_say_whether_it_cut_is_not_answered_for(monkeypatch):
    class Before:
        status_code = 200
        json = staticmethod(lambda: {"status": "ok", "stdout": "x", "stderr": "", "result": 1})

    async def post(_client, url, json):
        return Before()

    monkeypatch.setattr(httpx.AsyncClient, "post", post)
    monkeypatch.setenv("SANDBOX_RUNNER_URL", "http://runner")
    assert asyncio.run(CodeBlock().process("x = 1", {}))["output_cut_short"] is None
