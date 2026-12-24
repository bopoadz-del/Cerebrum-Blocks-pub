"""Sandbox Block - runs a caller's code where it may run, and reads code for risky calls before that

Code runs in the separate runner at ``SANDBOX_RUNNER_URL`` (Python and one bash command; Python's own library only), or
on this machine where the operator has set ``SANDBOX_ALLOW_IN_PROCESS=1``. The second is no isolation: such code can
reach what the server can, though it is given none of the server's secrets and is ended at the time limit. With neither
it is refused, whatever the level. ``level: isolated`` takes the runner only, also where the setting is on.
See app/core/sandbox.py.
"""
from app.core.kept import kept
from app.core.one_call import NotOneCall, one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import UNAVAILABLE
from app.core.sandbox import NOT_RUN, end_process, in_process_allowed, refusal, run_here, runner_url
from app.core.subprocess_env import scrubbed_env
from typing import Dict, Any, Optional
import asyncio
import logging
import tempfile
import os
import re
import shlex
import shutil
import time
from dataclasses import dataclass
from enum import Enum

logger = logging.getLogger(__name__)


class SandboxLevel(Enum):
    """The levels a caller may name. Only ``isolated`` differs: it takes the runner and nothing else."""
    NONE = "none"
    PERMISSIVE = "permissive"
    STRICT = "strict"
    ISOLATED = "isolated"


@dataclass
class SandboxPolicy:
    """Sandbox policy configuration"""
    max_memory_mb: int = 512
    max_cpu_time: int = 5  # seconds
    allowed_modules: list = None
    
    def __post_init__(self):
        if self.allowed_modules is None:
            self.allowed_modules = ["math", "random", "datetime", "json", "re"]


class TimeoutException(Exception):
    pass


class _Policies:
    """The policies callers made. Their file is held only while it is read or written, never while code runs."""

    name = "sandbox"
    keeps = ("made",)

    def __init__(self, config: Any):
        self.config = config
        self.made: Dict[str, SandboxPolicy] = {}


class SandboxBlock(UniversalBlock):
    """
    Runs a caller's code in the separate runner, or on this machine where the operator allows it.

    The check before it (``check_safety``) looks for names of risky calls in the text. It catches the careless; code
    can be written to pass it, so it is not what keeps the server safe. The time limit always holds. The memory limit
    holds for Python on this machine where the system has one (not Windows). Nothing here blocks the network or the disk:
    the runner's container does that.
    """
    name = "sandbox"
    version = "1.0.0"
    requires = ["memory", "config"]
    layer = 1  # Security layer
    tags = ["security", "isolation", "sandbox", "enterprise"]
    default_config = {
        "default_level": "strict",
        "max_memory_mb": 512,
        "max_cpu_time": 5,
        "allowed_modules": ["math", "random", "datetime", "json", "re", "string", "collections"],
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': '{"code": "print(1+1)", "language": "python"}', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['execute', 'validate_code', 'create_policy', 'get_stats', 'check_safety'], 'default': 'execute'}, {'name': 'default_level', 'type': 'text', 'label': 'Default Level', 'default': 'strict'}, {'name': 'max_memory_mb', 'type': 'number', 'label': 'Max Memory Mb', 'default': 512}, {'name': 'max_cpu_time', 'type': 'number', 'label': 'Max Cpu Time', 'default': 5}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._own = _Policies(self.config)
        self.active_sessions: Dict[str, Dict] = {}
        self.execution_count = 0
        self.blocked_count = 0
        
        self._default = SandboxPolicy(
            max_memory_mb=self.config.get("max_memory_mb", 512),
            max_cpu_time=self.config.get("max_cpu_time", 5),
            allowed_modules=self.config.get("allowed_modules", [])
        )

    @property
    def policies(self) -> Dict[str, SandboxPolicy]:
        """The one the program configured, and those callers made."""
        return {**self._own.made, "default": self._default}

    async def _legacy_initialize(self) -> bool:
        self.initialized = True
        return True
    
    #: What each action takes.
    FIELDS = {
        "execute": ("code", "language", "inputs", "policy", "level"), "validate_code": ("code", "language"),
        "create_policy": ("name", "max_memory_mb", "max_cpu_time", "allowed_modules"), "wrap_block": ("block_name", "policy"),
        "get_stats": (), "check_safety": ("code", "language"),
    }
    server_words = ()  # a word it does not know is refused, the server's too
    takes = ("action", *dict.fromkeys(name for names in FIELDS.values() for name in names))

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Handle sandbox actions"""
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            input_data = one_call(input_data, params, self.takes)
        except NotOneCall as exc:
            return {"error": str(exc)}
        action = input_data.pop("action", None)
        strange = [name for name in input_data if name not in self.FIELDS.get(action, input_data)] if isinstance(action, str) else []
        if strange:
            return {"error": f"{action} does not take {', '.join(sorted(strange))}"}

        if action == "execute":
            return await self._execute_sandboxed(input_data)
        elif action == "validate_code":
            return await self._validate_code(input_data)
        elif action == "create_policy":
            async with kept(self._own) as in_a_file:
                made = self._create_policy(input_data)
            if made.get("created") and not in_a_file:
                made["kept"] = "in memory only: gone when this program ends or the block is made anew; set DATA_DIR to keep it"
            return made
        elif action == "wrap_block":
            return await self._wrap_block(input_data)
        elif action == "get_stats":
            async with kept(self._own):
                return self._get_stats(input_data)
        elif action == "check_safety":
            return await self._check_safety(input_data)
            
        return {"error": f"Unknown action: {action}"}
    
    async def _execute_sandboxed(self, data: Dict) -> Dict:
        """Run Python, JavaScript or one bash command where a caller's code may run."""
        code = data.get("code")
        language = data.get("language") or "python"
        inputs = data.get("inputs") or {}

        if not isinstance(code, str) or not code.strip():
            return {"error": "No code provided"}
        if not isinstance(inputs, dict):
            return {"error": "inputs must be an object of name -> value"}
        policy_name = data.get("policy") or "default"
        async with kept(self._own):
            known = self.policies
        policy = known.get(policy_name) if isinstance(policy_name, str) else None
        if policy is None:
            return {"error": f"Unknown policy: {policy_name!r}"}
        runs = {"python": self._execute_python, "javascript": self._execute_javascript, "bash": self._execute_bash}
        if not isinstance(language, str) or language not in runs:
            return {"error": f"Unsupported language: {language}"}
        self.execution_count += 1

        # isolated is a limit: where the operator's setting or the call says it, the other cannot take it away
        levels = {str(said or "").strip().lower() for said in (data.get("level"), self.config.get("default_level"))}
        safety_check = await self._check_safety({"code": code, "language": language})
        if not safety_check.get("safe"):
            self.blocked_count += 1
            return {
                "error": "Code failed safety check",
                "violations": safety_check.get("violations", []),
                "blocked": True
            }

        try:
            out = await runs[language](code, policy, inputs, isolated=SandboxLevel.ISOLATED.value in levels)
        except TimeoutException:
            return {"error": "Execution timeout", "killed": True}
        except Exception as e:
            return {"error": f"Execution failed: {str(e)}"}
        if out.get("blocked"):
            self.blocked_count += 1
        return out

    async def _by_runner(self, language: str, code: str, policy: SandboxPolicy, inputs: Dict, isolated: bool) -> Optional[Dict]:
        """The runner's answer; or a refusal, when this code may not run here either; or None: run it here."""
        url = runner_url()
        if url:
            via = await self._exec_via_runner(url, language=language, code=code, input_values=inputs, timeout_s=policy.max_cpu_time)
            if via is not None:
                return via
        if isolated:
            why = ("sandbox runner unavailable — refused (no in-process fallback for isolated code)" if url else
                   "isolated execution requires SANDBOX_RUNNER_URL — no in-process fallback for untrusted code")
        elif in_process_allowed():
            return None
        else:
            why = refusal(runner_failed=bool(url))
        return {"success": False, "error": why, "error_kind": UNAVAILABLE, "blocked": True}

    async def _execute_python(self, code: str, policy: SandboxPolicy, inputs: Dict, isolated: bool = False) -> Dict:
        """Run Python. The policy's modules may be used by name without importing them."""
        named = [m for m in policy.allowed_modules or [] if isinstance(m, str) and m.isidentifier() and re.search(rf"\b{m}\b", code)]
        if named:
            code = f"import {', '.join(named)}\n{code}"
        via = await self._by_runner("python", code, policy, inputs, isolated)
        if via is not None:
            return via

        started = time.time()
        run = await run_here(code, inputs, policy.max_cpu_time, policy.max_memory_mb or None)
        if run.error_type == NOT_RUN:
            return {"success": False, "error": run.error, "error_kind": UNAVAILABLE, "blocked": True}
        return {
            "success": run.success,
            "result": run.result,
            "stdout": run.stdout,
            "stderr": "",
            "error": run.error,
            "execution_time": round(time.time() - started, 3),
            "sandboxed": False,
        }

    async def _execute_javascript(self, code: str, policy: SandboxPolicy, inputs: Dict, isolated: bool = False) -> Dict:
        """Run JavaScript with Node.js. The runner takes none, and refuses it."""
        via = await self._by_runner("javascript", code, policy, inputs, isolated)
        if via is not None:
            return via
        node = shutil.which("node")
        if not node:
            return {"success": False, "error": "Node.js is not installed on this machine", "error_kind": UNAVAILABLE}
        with tempfile.NamedTemporaryFile(mode='w', suffix='.js', delete=False, encoding="utf-8") as f:
            f.write(code)
            temp_path = f.name
        try:
            return await self._run_command([node, temp_path], policy)
        finally:
            os.unlink(temp_path)

    async def _run_command(self, command: list, policy: SandboxPolicy) -> Dict:
        """A command on this machine, without the server's secrets; it and all it started are ended at the time limit."""
        proc = await asyncio.create_subprocess_exec(
            *command, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE,
            env=scrubbed_env(), start_new_session=True,
        )
        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=policy.max_cpu_time)
        except asyncio.TimeoutError:
            end_process(proc)
            await proc.wait()
            raise TimeoutException() from None
        return {
            "success": proc.returncode == 0,
            "stdout": stdout.decode("utf-8", errors="replace"),
            "stderr": stderr.decode("utf-8", errors="replace"),
            "returncode": proc.returncode,
            "sandboxed": False,
        }

    _SHELL_ALLOWLIST = {"echo", "cat", "ls", "pwd", "wc", "head", "tail", "grep", "find", "mkdir", "touch", "cp", "mv", "chmod", "python", "pytest"}

    def _audit_shell(self, code: str, allowed: bool, result: dict = None):
        import datetime, pathlib
        log_dir = pathlib.Path("logs")
        log_dir.mkdir(exist_ok=True)
        with open(log_dir / "shell_audit.log", "a") as f:
            ts = datetime.datetime.now(datetime.timezone.utc).isoformat()
            status = "ALLOWED" if allowed else "BLOCKED"
            rc = result.get("returncode", "N/A") if result else "N/A"
            f.write(f"{ts} | SANDBOX | {status} | {code!r} | {rc}\n")

    async def _execute_bash(self, code: str, policy: SandboxPolicy, inputs: Dict, isolated: bool = False) -> Dict:
        """Run one command of the allowlist. It gets no shell, in the runner or here, so ``;``, ``|`` and ``$( )`` are plain text."""
        try:
            command = shlex.split(code)
        except ValueError as e:
            return {"error": f"The command cannot be read: {e}"}
        if not command or command[0] not in self._SHELL_ALLOWLIST:
            result = {"error": f"Command '{command[0] if command else ''}' not in sandbox allowlist.", "blocked": True}
            self._audit_shell(code, allowed=False, result=result)
            return result
        via = await self._by_runner("bash", code, policy, inputs, isolated)
        if via is None:
            via = await self._run_command(command, policy)
        self._audit_shell(code, allowed=not via.get("blocked"), result=via)
        return via

    async def _exec_via_runner(
        self,
        url: str,
        *,
        language: str,
        code: str,
        input_values: Dict,
        timeout_s: int,
    ):
        """POST to the sandbox runner. Returns this block's result-shape on
        success, or None when the runner gave no answer."""
        try:
            import httpx
        except ImportError:
            logger.warning("httpx not installed; cannot use SANDBOX_RUNNER_URL")
            return None

        payload = {
            "language": language,
            "code": code,
            "input_values": input_values or {},
            "timeout_s": int(timeout_s) if timeout_s else 10,
        }
        try:
            async with httpx.AsyncClient(timeout=payload["timeout_s"] + 5) as client:
                resp = await client.post(f"{url.rstrip('/')}/exec", json=payload)
        except (httpx.HTTPError, httpx.InvalidURL, OSError, TypeError, ValueError) as e:
            logger.warning("sandbox: the runner gave no answer (%s)", type(e).__name__)
            return None

        if resp.status_code != 200:
            logger.warning(
                "sandbox: the runner answered HTTP %s",
                resp.status_code,
            )
            return None

        try:
            data = resp.json()
        except ValueError:
            data = None
        if not isinstance(data, dict):
            logger.warning("sandbox: the runner answered no JSON record")
            return None

        runner_status = data.get("status")
        ok = runner_status == "ok"
        return {
            "success": ok,
            "result": data.get("result"),
            "stdout": data.get("stdout", ""),
            "stderr": data.get("stderr", ""),
            "returncode": data.get("exit_code"),
            "error": (
                None if ok else (
                    "Execution timeout"
                    if data.get("timed_out")
                    else (data.get("stderr") or f"runner status: {runner_status}")
                )
            ),
            "execution_time": (data.get("elapsed_ms", 0) / 1000.0),
            "sandboxed": True,
            "runner": True,
        }

    async def _validate_code(self, data: Dict) -> Dict:
        """Static analysis of code before execution"""
        code = data.get("code", "")
        language = data.get("language", "python")
        if not isinstance(code, str) or not code.strip():
            return {"safe": False, "violations": [], "warnings": [], "language": language, "error": "No code provided"}
        
        violations = []
        warnings = []
        
        if language == "python":
            # Check for dangerous patterns
            dangerous_patterns = {
                "__import__": "Dynamic import detected",
                "eval(": "eval() usage detected",
                "exec(": "exec() usage detected",
                "compile(": "compile() usage detected",
                "subprocess": "Subprocess usage detected",
                "os.system": "System command detected",
                "open(": "File operation detected (use safe_open)",
                "socket": "Network socket detected",
                "urllib": "Network access detected"
            }
            
            for pattern, message in dangerous_patterns.items():
                if pattern in code:
                    violations.append({"pattern": pattern, "message": message})
            
            # Check for infinite loop indicators
            if "while True:" in code and "break" not in code:
                warnings.append("Potential infinite loop (while True without break)")
            
            # Check for recursion
            if code.count("def ") > 0 and "(self" not in code:
                func_name = code.split("def ")[1].split("(")[0].strip()
                if func_name in code.split("def ")[1]:
                    warnings.append(f"Potential recursion in {func_name}")
        
        return {
            "safe": len(violations) == 0,
            "violations": violations,
            "warnings": warnings,
            "language": language
        }
    
    def _create_policy(self, data: Dict) -> Dict:
        """A named set of limits. It loosens none of the rules on where code runs, and "default" stays as configured."""
        name = data.get("name") or "custom"
        memory, seconds, modules = data.get("max_memory_mb", 512), data.get("max_cpu_time", 5), data.get("allowed_modules") or []
        if not isinstance(name, str) or not name.strip() or name == "default":
            return {"error": "name must be text, and not \"default\""}
        for field, value, most in (("max_memory_mb", memory, 65536), ("max_cpu_time", seconds, 60)):
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= most:
                return {"error": f"{field} must be a whole number from 1 to {most}"}
        if not isinstance(modules, list) or not all(isinstance(m, str) for m in modules):
            return {"error": "allowed_modules must be a list of module names"}
        policy = SandboxPolicy(max_memory_mb=memory, max_cpu_time=seconds, allowed_modules=modules)
        if self._own.made.get(name, policy) != policy:
            return {"error": f"there is a policy {name!r} with other limits; others may run by it, so give this one another name"}
        self._own.made[name] = policy
        return {"created": True, "policy": name, "config": {"max_memory_mb": memory, "max_cpu_time": seconds, "allowed_modules": modules}}

    async def _wrap_block(self, data: Dict) -> Dict:
        """No block runs inside this one, and it does not say that one does."""
        return {"error": "nothing was wrapped: this block runs a caller's code (execute), it puts no other block inside a sandbox"}
    
    async def _check_safety(self, data: Dict) -> Dict:
        """Quick safety check"""
        validation = await self._validate_code(data)
        return {
            "safe": validation["safe"],
            "score": 100 - len(validation["violations"]) * 20 - len(validation["warnings"]) * 5,
            "violations": validation["violations"],
            "warnings": validation["warnings"],
            **({"error": validation["error"]} if validation.get("error") else {}),
        }
    
    def _get_stats(self, data: Dict) -> Dict:
        """Get sandbox statistics"""
        return {
            "executions": self.execution_count,
            "blocked": self.blocked_count,
            "policies": len(self.policies),
            "active_sessions": len(self.active_sessions),
            "default_limits": {
                "memory_mb": self.config.get("max_memory_mb", 512),
                "cpu_seconds": self.config.get("max_cpu_time", 5)
            }
        }
    
    def health(self) -> Dict:
        """Sandbox health status"""
        h = {"name": self.name, "version": self.version}
        h["executions"] = self.execution_count
        h["blocked"] = self.blocked_count
        h["policies"] = len(self.policies)
        h["default_level"] = self.config.get("default_level", "strict")
        return h
