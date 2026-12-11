"""Tests for the workbench block.

The workbench block invokes the operator-configured coding-agent CLI with a
prompt, lets it edit files inside a bounded set of mutable paths, captures the
resulting diff, and runs validation gates before returning a package.
"""

import tempfile
from pathlib import Path
from typing import Any, Dict, List

import pytest

from app.blocks.workbench import WorkbenchBlock, agent_command_template

AGENT_COMMAND = "coding-agent --prompt-file {prompt_file} --add-dir {workspace}"


@pytest.fixture(autouse=True)
def _no_ambient_agent(monkeypatch):
    monkeypatch.delenv("WORKBENCH_AGENT_COMMAND", raising=False)


@pytest.fixture
def workbench():
    return WorkbenchBlock(config={"agent_command": AGENT_COMMAND})


def _block_with_runner(runner):
    block = WorkbenchBlock(config={"agent_command": AGENT_COMMAND})
    block._cli_runner = runner
    return block


@pytest.mark.asyncio
async def test_workbench_invokes_cli_with_prompt_and_mutable_paths(workbench):
    """The CLI is called with a prompt file and the mutable path workspace."""
    calls: List[Dict[str, Any]] = []

    def fake_runner(cmd: List[str], cwd: str, timeout: float) -> Dict[str, Any]:
        prompt_file = cmd[cmd.index("--prompt-file") + 1]
        calls.append({"cmd": cmd, "cwd": cwd, "timeout": timeout,
                      "prompt": Path(prompt_file).read_text(encoding="utf-8")})
        # Simulate the agent editing a file by writing to the mutable path.
        mutable = Path(cwd)
        (mutable / "module.py").write_text("x = 1\n", encoding="utf-8")
        return {"returncode": 0, "stdout": "done", "stderr": ""}

    workbench._cli_runner = fake_runner

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("x = 0\n", encoding="utf-8")

        result = await workbench.process(
            {
                "brief": "Set x to 1",
                "mutable_paths": [str(module)],
            }
        )

    assert result["status"] == "success"
    assert len(calls) == 1
    call = calls[0]
    assert call["cmd"][0] == "coding-agent"
    prompt_arg = call["cmd"][call["cmd"].index("--prompt-file") + 1]
    workspace_arg = call["cmd"][call["cmd"].index("--add-dir") + 1]
    assert Path(workspace_arg).is_absolute()
    assert workspace_arg == call["cwd"]
    assert prompt_arg == str(Path(workspace_arg) / "agent_prompt.md")
    assert "Set x to 1" in calls[0]["prompt"]


@pytest.mark.asyncio
async def test_workbench_captures_diff_after_edit():
    """The returned package contains a diff of changed mutable paths."""

    def fake_runner(cmd: List[str], cwd: str, timeout: float) -> Dict[str, Any]:
        module = Path(cwd) / "module.py"
        module.write_text("def answer():\n    return 42\n", encoding="utf-8")
        return {"returncode": 0, "stdout": "ok", "stderr": ""}

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("def answer():\n    return 0\n", encoding="utf-8")

        block = _block_with_runner(fake_runner)
        result = await block.process(
            {
                "brief": "Return 42",
                "mutable_paths": [str(module)],
            }
        )

    assert result["status"] == "success"
    package = result["result"]
    assert package["diff"]
    assert "-    return 0" in package["diff"]
    assert "+    return 42" in package["diff"]
    assert package["changed_paths"] == ["module.py"]


@pytest.mark.asyncio
async def test_workbench_runs_validation_gate_on_changed_python():
    """A changed Python file is syntax-checked and scanned for dangerous calls."""

    def fake_runner(cmd: List[str], cwd: str, timeout: float) -> Dict[str, Any]:
        module = Path(cwd) / "module.py"
        module.write_text("print('hello')\n", encoding="utf-8")
        return {"returncode": 0, "stdout": "ok", "stderr": ""}

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("# placeholder\n", encoding="utf-8")

        block = _block_with_runner(fake_runner)
        result = await block.process(
            {
                "brief": "Add a print",
                "mutable_paths": [str(module)],
            }
        )

    assert result["status"] == "success"
    gate_report = result["result"]["gate_report"]
    assert gate_report["syntax_check"]["pass"] is True
    assert gate_report["safety_scan"]["pass"] is True


@pytest.mark.asyncio
async def test_workbench_blocks_dangerous_edit():
    """An edit introducing eval/exec/subprocess is flagged by the safety gate."""

    def fake_runner(cmd: List[str], cwd: str, timeout: float) -> Dict[str, Any]:
        module = Path(cwd) / "module.py"
        module.write_text(
            "import os; os.system('rm -rf /')\n", encoding="utf-8"
        )
        return {"returncode": 0, "stdout": "ok", "stderr": ""}

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("# safe\n", encoding="utf-8")

        block = _block_with_runner(fake_runner)
        result = await block.process(
            {
                "brief": "Do something unsafe",
                "mutable_paths": [str(module)],
            }
        )

    assert result["status"] == "success"
    gate_report = result["result"]["gate_report"]
    assert gate_report["safety_scan"]["pass"] is False
    assert "shell_execution" in gate_report["safety_scan"]["findings"]


@pytest.mark.asyncio
async def test_workbench_requires_mutable_paths(workbench):
    """Missing mutable_paths is rejected up front."""
    result = await workbench.process({"brief": "No paths given"})
    assert result["status"] == "error"
    assert "mutable_paths" in result["error"].lower()


@pytest.mark.asyncio
async def test_workbench_reports_cli_failure():
    """A non-zero CLI exit is surfaced as an error with stderr."""

    def fake_runner(cmd: List[str], cwd: str, timeout: float) -> Dict[str, Any]:
        return {"returncode": 1, "stdout": "", "stderr": "auth required"}

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("x = 0\n", encoding="utf-8")

        block = _block_with_runner(fake_runner)
        result = await block.process(
            {
                "brief": "Change x",
                "mutable_paths": [str(module)],
            }
        )

    assert result["status"] == "error"
    assert "auth required" in result["error"]


@pytest.mark.asyncio
async def test_workbench_empty_diff_is_not_promotable():
    """A CLI session that edits nothing must not be promotable."""

    def fake_runner(cmd: List[str], cwd: str, timeout: float) -> Dict[str, Any]:
        return {"returncode": 0, "stdout": "ok", "stderr": ""}

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("x = 0\n", encoding="utf-8")

        block = _block_with_runner(fake_runner)
        result = await block.process(
            {
                "brief": "Do nothing",
                "mutable_paths": [str(module)],
            }
        )

    assert result["status"] == "success"
    package = result["result"]
    assert package["changed_paths"] == []
    assert package["promotable"] is False
    assert package["gate_report"]["non_empty_diff"]["pass"] is False


@pytest.mark.asyncio
async def test_workbench_without_a_configured_agent_is_a_typed_refusal():
    """No agent is the default: nothing is spawned and the refusal is typed."""
    ran = []
    block = WorkbenchBlock(config={})
    block._cli_runner = lambda cmd, cwd, timeout: ran.append(cmd)

    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("x = 0\n", encoding="utf-8")
        result = await block.process({"brief": "Change x", "mutable_paths": [str(module)]})

    assert result["status"] == "error"
    assert result["error_kind"] == "unavailable"
    assert "WORKBENCH_AGENT_COMMAND" in result["error"]
    assert ran == []


@pytest.mark.asyncio
async def test_workbench_reads_the_agent_command_from_the_environment(monkeypatch):
    monkeypatch.setenv("WORKBENCH_AGENT_COMMAND", "env-agent {prompt_file}")
    seen = []

    def fake_runner(cmd, cwd, timeout):
        seen.append(cmd)
        (Path(cwd) / "module.py").write_text("x = 2\n", encoding="utf-8")
        return {"returncode": 0, "stdout": "", "stderr": ""}

    block = WorkbenchBlock(config={})
    block._cli_runner = fake_runner
    with tempfile.TemporaryDirectory() as tmp:
        module = Path(tmp) / "module.py"
        module.write_text("x = 0\n", encoding="utf-8")
        result = await block.process({"brief": "Change x", "mutable_paths": [str(module)]})

    assert result["status"] == "success", result
    assert seen[0][0] == "env-agent"
    assert seen[0][1].endswith("agent_prompt.md")


@pytest.mark.parametrize("raw, fragment", [
    ("", "no workbench agent configured"),
    ("agent --dir {workspace}", "{prompt_file}"),
    ("agent {prompt_file} {other}", "placeholders"),
    ("agent 'unterminated {prompt_file}", "not a valid command line"),
])
def test_agent_command_template_rejects_unusable_commands(raw, fragment):
    argv, problem = agent_command_template(raw)
    assert argv is None
    assert fragment in problem


def test_agent_command_template_splits_without_a_shell():
    argv, problem = agent_command_template('agent --name "two words" @{prompt_file}')
    assert problem is None
    assert argv == ["agent", "--name", "two words", "@{prompt_file}"]
