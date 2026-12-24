"""Code Block - runs a caller's Python or JavaScript, and reads Python without running it (``analyze``)

A program that came with a request runs in the separate runner at ``SANDBOX_RUNNER_URL`` (Python only, and only Python's
own library), or in a process of this machine where the operator has set ``SANDBOX_ALLOW_IN_PROCESS=1``. That process is
no jail: it reaches what the server can, without the server's secrets. With neither, it is refused (app/core/sandbox.py).
``analyze`` parses the text and runs nothing, so it needs neither.
"""

import ast
import asyncio
import logging
import os
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any, Dict

from app.core.one_call import NotOneCall, one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import UNAVAILABLE, error_kind
from app.core.sandbox import end_process, in_process_allowed, refusal, runner_url
from app.core.subprocess_env import scrubbed_env

logger = logging.getLogger(__name__)

_TIMEOUT = 10  # seconds
_MAX_OUTPUT = 10_000

_DANGEROUS_PATTERNS = [
    "os.system", "subprocess", "shutil.rmtree", "__import__",
    "open(", "os.remove", "os.unlink", "socket.connect",
]


#: What Python says of a text it cannot parse: a mistake in it, a null character, or nesting without end.
_NOT_PYTHON = (SyntaxError, ValueError, RecursionError, MemoryError)


def _syntax_check(code: str) -> str | None:
    try:
        ast.parse(code)
        return None
    except SyntaxError as e:
        return f"SyntaxError at line {e.lineno}: {e.msg}"
    except _NOT_PYTHON as e:
        return f"The code cannot be read as Python: {e or type(e).__name__}"


def _analyze(code: str) -> Dict:
    issues = []
    for pat in _DANGEROUS_PATTERNS:
        if pat in code:
            issues.append(f"Potentially unsafe: {pat}")

    try:
        tree = ast.parse(code)
    except _NOT_PYTHON as e:
        return {"valid": False, "error": str(e) or type(e).__name__, "error_kind": error_kind(e), "issues": issues}

    funcs = [
        node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    ]
    classes = [
        node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef)
    ]
    lines = code.splitlines()

    return {
        "valid": True,
        "lines": len(lines),
        "imports": _modules(tree),
        "functions": funcs,
        "classes": classes,
        "issues": issues,
    }


def _modules(tree: ast.AST) -> list[str]:
    """Every module an import line takes something from, once each: json and socket of ``import json, socket``, socket of
    ``from socket import create_connection``, .a and .b of ``from . import a, b``."""
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [name.name for name in node.names]
        elif isinstance(node, ast.ImportFrom):
            dots = "." * node.level
            found += [dots + node.module] if node.module else [dots + name.name for name in node.names]
    return list(dict.fromkeys(found))


def _run_python(code: str, timeout: int) -> Dict:
    syntax_err = _syntax_check(code)
    if syntax_err:
        return {"status": "error", "error": syntax_err, "output": "", "exit_code": 1}
    return _run_here([sys.executable], code, ".py", timeout)


def _run_node(code: str, timeout: int) -> Dict:
    node_bin = shutil.which("node")
    if not node_bin:
        return {"status": "error", "error": "Node.js not available on this server", "error_kind": UNAVAILABLE}
    return _run_here([node_bin], code, ".js", timeout)


def _run_here(command: list[str], code: str, suffix: str, timeout: int) -> Dict:
    """Run it in a process of this machine; it and all it started are ended at the time limit."""
    with tempfile.NamedTemporaryFile(mode="w", suffix=suffix, delete=False, encoding="utf-8", errors="replace") as f:
        f.write(code)
        tmpfile = f.name

    try:
        start = time.monotonic()
        proc = subprocess.Popen(
            [*command, tmpfile], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="utf-8", errors="replace", start_new_session=True,
            env=scrubbed_env({"PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"}),
        )
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            end_process(proc)
            proc.communicate()
            return {"status": "error", "error": f"Execution timed out after {timeout}s", "output": ""}
        return {
            "status": "success" if proc.returncode == 0 else "error",
            "output": stdout[:_MAX_OUTPUT],
            "output_cut_short": len(stdout) > _MAX_OUTPUT,
            "stderr": stderr[:2000] or None,
            "stderr_cut_short": len(stderr) > 2000,
            "exit_code": proc.returncode,
            "execution_time_ms": int((time.monotonic() - start) * 1000),
            "error": None if proc.returncode == 0 else stderr[-2000:].strip() or f"the program ended with exit code {proc.returncode}",
        }
    except OSError as e:
        return {"status": "error", "error": f"The program could not be started: {e}", "error_kind": error_kind(e), "output": ""}
    finally:
        try:
            os.unlink(tmpfile)
        except OSError:
            logger.warning("code: the temporary file %s could not be removed", tmpfile)


TAKES = ("code", "language", "operation", "timeout", "input_values")
#: Names of one field: the Store puts a bare text under ``text``, and every other block calls its operation an action.
SAME = (("code", "text", "input", "url"), ("operation", "action"))


class CodeBlock(UniversalBlock):
    """Python and JavaScript code execution with static analysis"""

    name = "code"
    version = "2.0"
    description = "Runs a caller's Python or JavaScript in the separate runner, or on this machine where the operator allows it; reads Python for issues without running it"
    layer = 3
    tags = ["domain", "code", "execution"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    ui_schema = {
        "input": {
            "type": "code",
            "accept": None,
            "placeholder": "Paste code to execute or describe code to analyze...",
            "multiline": True,
        },
        "output": {
            "type": "code",
            "fields": [
                {"name": "output", "type": "code", "label": "Result"},
                {"name": "language", "type": "text", "label": "Language"},
                {"name": "execution_time_ms", "type": "number", "label": "Time (ms)"},
            ],
        },
        "quick_actions": [
            {"icon": "🐍", "label": "Python", "prompt": "Write Python code to"},
            {"icon": "📜", "label": "JavaScript", "prompt": "Write JavaScript code to"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        if input_data is not None and not isinstance(input_data, (str, dict)):
            return {"status": "error", "error": f"The input must be code or a record, not {type(input_data).__name__}"}
        try:
            data = one_call({"code": input_data} if isinstance(input_data, str) else input_data, params, TAKES, SAME)
        except NotOneCall as exc:
            return {"status": "error", "error": str(exc)}
        code = data.get("code") or ""
        language = data.get("language") or "python"
        operation = data.get("operation") or "execute"
        timeout = data.get("timeout") or _TIMEOUT

        if not isinstance(code, str) or not code.strip():
            return {"status": "error", "operation": operation, "error": "No code provided"}
        if operation not in ("execute", "analyze"):
            return {"status": "error", "operation": operation, "error": f"Unknown operation: {operation!r}. Use: execute, analyze"}
        if not isinstance(language, str) or language.lower() not in ("python", "py", "javascript", "js", "node"):
            return {"status": "error", "operation": operation, "error": f"Unsupported language: {language!r}. Supported: python, javascript"}
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 1 <= timeout <= 30:
            return {"status": "error", "operation": operation, "error": "timeout must be a number of seconds from 1 to 30"}
        language, timeout = language.lower(), int(timeout)
        python = language in ("python", "py")

        if operation == "analyze":
            if not python:
                return {"status": "error", "operation": operation, "error": "analyze reads Python only"}
            return {"status": "success", "operation": operation, "language": language, **_analyze(code)}

        result = None
        url = runner_url()
        if python and url:
            values = data.get("input_values") or {}
            if not isinstance(values, dict):
                return {"status": "error", "operation": operation, "error": "input_values must be an object of name -> value"}
            result = await self._exec_via_runner(url, language="python", code=code, input_values=values, timeout_s=timeout)
        if result is None:
            if in_process_allowed():
                result = await asyncio.to_thread(_run_python if python else _run_node, code, timeout)
            else:
                why = refusal(runner_failed=bool(url)) if python else f"The runner takes no JavaScript. {refusal()}"
                result = {"status": "error", "error": why, "error_kind": UNAVAILABLE, "output": ""}

        return {
            **result,
            "language": language,
            "operation": operation,
            "lines_executed": 0 if result.get("error_kind") == UNAVAILABLE else len(code.splitlines()),
        }

    async def _exec_via_runner(
        self,
        url: str,
        *,
        language: str,
        code: str,
        input_values: Dict,
        timeout_s: int,
    ):
        """POST to the sandbox runner. Returns a dict matching this block's
        existing _run_python output shape on success, or None when the
        runner gave no answer."""
        try:
            import httpx
        except ImportError:
            logger.warning("httpx not installed; cannot use SANDBOX_RUNNER_URL")
            return None

        payload = {
            "language": language,
            "code": code,
            "input_values": input_values or {},
            "timeout_s": timeout_s,
        }
        try:
            async with httpx.AsyncClient(timeout=timeout_s + 5) as client:
                resp = await client.post(f"{url.rstrip('/')}/exec", json=payload)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, TypeError, ValueError) as e:
            logger.warning("code: the sandbox runner gave no answer (%s)", type(e).__name__)
            return None

        if resp.status_code != 200:
            logger.warning(
                "code: the sandbox runner answered HTTP %s",
                resp.status_code,
            )
            return None

        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            logger.warning("code: the sandbox runner answered no JSON record")
            return None

        # Translate runner shape -> code-block shape
        runner_status = data.get("status")
        left_out = data.get("result_left_out")
        return {
            "status": "success" if runner_status == "ok" else "error",
            "output": data.get("stdout", ""),
            "output_cut_short": data.get("stdout_cut_short"),  # None: a runner of before, which does not say
            "stderr": data.get("stderr") or None,
            "stderr_cut_short": data.get("stderr_cut_short"),
            "exit_code": data.get("exit_code"),
            "execution_time_ms": data.get("elapsed_ms", 0),
            "result": data.get("result"),
            **({"result_left_out": left_out} if left_out else {}),
            "error": (
                f"Execution timed out after {timeout_s}s"
                if data.get("timed_out") else
                (None if runner_status == "ok" else data.get("stderr") or "execution error")
            ),
        }
