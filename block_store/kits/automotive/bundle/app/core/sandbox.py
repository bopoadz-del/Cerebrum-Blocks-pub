"""Where Python that came with a request may run, and the RestrictedPython jail.

The jail CAN BE LEFT. It rewrites the code and offers only a short list of
builtins and modules, but two of those modules reach further on their own:
sympy runs text as Python, and numpy opens files. It holds back mistakes, not
intent, so it is no place for a stranger's code.

Code that came with a request, a model's code written for one included, runs in
one of two places (:func:`run_request_code`; the blocks that take whole programs
hold to the same rule with :func:`in_process_allowed` and :func:`refusal`):

* the separate runner, at ``SANDBOX_RUNNER_URL``; or
* the jail on this machine, in a child process that is stopped at the time
  limit, and only where the operator has set ``SANDBOX_ALLOW_IN_PROCESS=1``.
  Whoever may send such code then holds what this server can reach.

With neither, it does not run and the answer says what to set. Both are read
from the environment and never from a request. Formulas that are the Store's
own are plain Python and do not come this way.
"""

from __future__ import annotations

import asyncio
import builtins as _py_builtins
import copy
import json
import math
import logging
import os
import signal
import subprocess
import sys
import tempfile
import threading
import warnings
from typing import Any, Dict, Optional

from pydantic import BaseModel, Field
from RestrictedPython import compile_restricted, safe_builtins
from RestrictedPython.Eval import default_guarded_getitem, default_guarded_getiter
from RestrictedPython.Guards import (
    full_write_guard,
    guarded_iter_unpack_sequence,
    guarded_unpack_sequence,
    safer_getattr,
)
from RestrictedPython.PrintCollector import PrintCollector

logger = logging.getLogger(__name__)

#: The separate runner's address, and the operator's leave to run a request's code on this machine without one.
RUNNER_SETTING = "SANDBOX_RUNNER_URL"
IN_PROCESS_SETTING = "SANDBOX_ALLOW_IN_PROCESS"

#: ``error_type`` when the code did not run at all, as against running and failing.
NOT_RUN = "NotRun"
#: The same, where the fault is in the values given with the code.
BAD_INPUT = "InputError"

# --------------------------------------------------------------------------
# Policy: what sandboxed code may import and which builtins it may not call.
# --------------------------------------------------------------------------

#: Modules sandboxed code is allowed to ``import``. Everything else is denied.
#: ``numpy``/``sympy``/``pint`` are whitelisted because LLM-generated formulas
#: routinely reach for them (vectorised math, symbolic algebra, unit-aware
#: arithmetic); without the whitelist the sandbox would silently force retries.
#: Two of them leave the jail: numpy reads and writes files (``loadtxt``,
#: ``savetxt``, ``fromfile``) and sympy runs text as Python (``sympify``).
#: Nothing here stops that, which is why the jail is off by default.
ALLOWED_MODULES: frozenset[str] = frozenset(
    {
        "app.lib.pm_computations",
        "app.schemas.cpm",  # CPMInput/Activity/Dependency — inputs to pm_computations
        "math",
        "statistics",
        "datetime",
        "json",
        "numpy",
        "sympy",
        "pint",
        "random",
        "re",
        "string",
        "collections",
        "CoolProp",
        "QuantLib",
    }
)

#: Builtins that are never exposed, even if RestrictedPython would allow them.
#: ``open`` / ``eval`` / ``exec`` / ``__import__`` are already absent from
#: ``safe_builtins``; listing them documents intent and guards against future
#: RestrictedPython releases that might add them back.
BLOCKED_BUILTINS: frozenset[str] = frozenset(
    {"open", "eval", "exec", "compile", "__import__", "input", "breakpoint"}
)

#: Pure, side-effect-free builtins that ``RestrictedPython.safe_builtins``
#: conservatively omits but PM/formula code routinely needs (aggregates,
#: iteration helpers, container constructors). None of these can touch the
#: filesystem, network, or process — they are safe to expose.
_EXTRA_SAFE_BUILTINS: frozenset[str] = frozenset(
    {
        "sum", "min", "max", "all", "any", "enumerate", "map", "filter",
        "reversed", "list", "dict", "set", "frozenset", "iter", "next",
    }
)

#: Name of the variable the sandbox reads back as the structured result.
DEFAULT_RESULT_VAR = "result"


class SandboxError(Exception):
    """Raised for sandbox *setup* failures (bad config), never for errors
    inside sandboxed code — those are reported via :class:`SandboxResult`."""


class SandboxResult(BaseModel):
    """Structured outcome of one :func:`run_sandboxed` call.

    ``success`` is ``True`` only when the code compiled and ran without
    raising. On failure ``error`` holds a human-readable message and
    ``error_type`` the exception class name; ``stdout`` still contains
    whatever was printed before the failure.
    """

    success: bool
    stdout: str = ""
    #: The genuine computed value of the result variable. May be a
    #: non-JSON-serializable object (e.g. a datetime or a custom type); the
    #: caller is responsible for handling it — ``model_dump_json()`` will fail
    #: on such values unless the caller coerces ``result`` first.
    result: Any = None
    error: Optional[str] = None
    error_type: Optional[str] = None
    #: Final values of injected/created variables, coerced to ``repr()``
    #: strings (best effort, for debugging). Always JSON-serializable.
    namespace: Dict[str, str] = Field(default_factory=dict)


def _make_guarded_import() -> Any:
    """Build an ``__import__`` replacement that honours :data:`ALLOWED_MODULES`.

    A submodule import (``import app.lib.pm_computations``) is allowed only if
    its full dotted path is whitelisted; ``from os import path`` is denied
    because ``os`` is not in the whitelist.
    """

    def _guarded_import(
        name: str,
        globals: Optional[Dict[str, Any]] = None,
        locals: Optional[Dict[str, Any]] = None,
        fromlist: tuple = (),
        level: int = 0,
    ) -> Any:
        if level != 0:
            raise ImportError("Relative imports are not permitted in the sandbox.")
        if name not in ALLOWED_MODULES:
            # Numpy/sympy/pint load internal submodules (`numpy._core._methods`,
            # `sympy.core.numbers`, …) at first import. A strict-equality
            # whitelist would block them, defeating the entry. Allow any
            # submodule whose dotted-path root is whitelisted; for leaf
            # entries (``math``, ``json``, ``app.lib.pm_computations``) this
            # is a no-op because they don't import siblings via `__import__`.
            root = name.split(".", 1)[0]
            if root not in ALLOWED_MODULES:
                raise ImportError(
                    f"Import of '{name}' is blocked by the sandbox. "
                    f"Allowed modules: {', '.join(sorted(ALLOWED_MODULES))}."
                )
        return __import__(name, globals, locals, fromlist, level)

    return _guarded_import


def _build_builtins() -> Dict[str, Any]:
    """Return the ``__builtins__`` mapping exposed to sandboxed code."""
    builtins: Dict[str, Any] = dict(safe_builtins)
    # Re-add pure aggregate/iteration builtins safe_builtins omits.
    for name in _EXTRA_SAFE_BUILTINS:
        builtins[name] = getattr(_py_builtins, name)
    # Strip anything explicitly blocked (defensive — most are absent already,
    # and this also guarantees nothing dangerous slipped in via the line above).
    for blocked in BLOCKED_BUILTINS:
        builtins.pop(blocked, None)
    # Provide a whitelisted importer so `import math` etc. still works.
    builtins["__import__"] = _make_guarded_import()
    return builtins


def _deepcopy_state(state: Dict[str, Any]) -> Dict[str, Any]:
    """Deep-copy injected state so sandboxed mutations cannot leak back to the
    caller. Copies each key individually: a key whose value cannot be
    deep-copied (e.g. a ``threading.Lock``) falls back to passing the original
    object through, and a :class:`UserWarning` is emitted so the caller knows
    isolation was downgraded for that key.
    """
    copied: Dict[str, Any] = {}
    leaked: list[str] = []
    for key, value in state.items():
        try:
            copied[key] = copy.deepcopy(value)
        except Exception:
            copied[key] = value
            leaked.append(key)
    if leaked:
        warnings.warn(
            "Sandbox isolation downgraded: could not deep-copy state key(s) "
            f"{sorted(leaked)}; the caller's original object(s) are exposed "
            "to sandboxed code and may be mutated.",
            stacklevel=2,
        )
    return copied


def _build_globals(state: Dict[str, Any]) -> Dict[str, Any]:
    """Assemble the exec globals: restricted builtins, RestrictedPython
    guards, and the injected session ``state``."""
    glb: Dict[str, Any] = {
        "__builtins__": _build_builtins(),
        # RestrictedPython rewrites code to call these helpers by name.
        "_print_": PrintCollector,
        "_getattr_": safer_getattr,
        "_getitem_": default_guarded_getitem,
        "_getiter_": default_guarded_getiter,
        "_iter_unpack_sequence_": guarded_iter_unpack_sequence,
        "_unpack_sequence_": guarded_unpack_sequence,
        "_write_": full_write_guard,
        "_apply_": lambda called, *given, **named: called(*given, **named),
    }
    # Inject session state as ordinary, mutable variables.
    glb.update(state)
    return glb


def run_sandboxed(
    code: str,
    state: Optional[Dict[str, Any]] = None,
    result_var: str = DEFAULT_RESULT_VAR,
) -> SandboxResult:
    """Execute ``code`` in the RestrictedPython jail, in this very process.

    It refuses unless the operator has set ``SANDBOX_ALLOW_IN_PROCESS``: the
    jail can be left (see the module's text). It has no time limit either. A
    request's code goes through :func:`run_request_code`, which has one.

    Args:
        code: Python source to run.
        state: Variables injected into the namespace before execution
            (the session-state round-trip). Defaults to empty. Note: the
            result is read only from the executed code's *local* scope, so a
            state key named ``result_var`` (default ``"result"``) is injected
            but silently ignored on read-back unless the code reassigns it.
        result_var: Name of the variable read back into
            :attr:`SandboxResult.result` after a successful run. If the
            variable is never assigned, ``result`` stays ``None``.

    Returns:
        A :class:`SandboxResult`. This function never raises for errors
        *inside* the sandboxed code — compile errors, blocked imports,
        and runtime exceptions are all captured into the result.

    Raises:
        SandboxError: For a *setup* misconfiguration by the caller (an
            empty or non-string ``result_var``), never for sandboxed-code
            failures.
    """
    if not isinstance(result_var, str) or not result_var.isidentifier():
        raise SandboxError(
            f"result_var must be a valid Python identifier, got {result_var!r}."
        )
    if not in_process_allowed():
        return SandboxResult(success=False, error=refusal(), error_type=NOT_RUN)
    # Deep-copy so sandboxed mutations of injected mutables (lists, dicts)
    # never leak back into the caller's session state.
    injected = _deepcopy_state(state or {})
    glb = _build_globals(injected)

    # --- compile (catches SyntaxError and RestrictedPython rejections) -----
    try:
        with warnings.catch_warnings():
            # RestrictedPython warns when `print` is used but `printed`
            # is never read — harmless here, we read the collector directly.
            warnings.simplefilter("ignore", SyntaxWarning)
            byte_code = compile_restricted(code, filename="<sandbox>", mode="exec")
    except SyntaxError as exc:
        return SandboxResult(
            success=False,
            error=f"Syntax error: {exc}",
            error_type="SyntaxError",
        )
    except Exception as exc:  # pragma: no cover - defensive
        return SandboxResult(
            success=False,
            error=f"Code rejected by sandbox compiler: {exc}",
            error_type=type(exc).__name__,
        )

    # --- execute (catches every runtime failure) ---------------------------
    local_ns: Dict[str, Any] = {}
    try:
        exec(byte_code, glb, local_ns)
    except Exception as exc:
        stdout = _extract_stdout(local_ns)
        return SandboxResult(
            success=False,
            stdout=stdout,
            error=str(exc) or type(exc).__name__,
            error_type=type(exc).__name__,
            namespace=_safe_namespace(local_ns),
        )

    return SandboxResult(
        success=True,
        stdout=_extract_stdout(local_ns),
        result=local_ns.get(result_var),
        namespace=_safe_namespace(local_ns),
    )


def _extract_stdout(local_ns: Dict[str, Any]) -> str:
    """Pull captured text out of RestrictedPython's print collector.

    RestrictedPython rewrites ``print(...)`` to append to a ``_print``
    :class:`PrintCollector` in the local namespace; calling it (or reading
    ``.txt``) yields the accumulated output.
    """
    collector = local_ns.get("_print")
    if collector is None:
        return ""
    try:
        if callable(collector):
            return collector()
        txt = getattr(collector, "txt", None)
        if isinstance(txt, list):
            return "".join(txt)
        return str(txt or "")
    except Exception:  # pragma: no cover - defensive
        return ""


def _safe_namespace(local_ns: Dict[str, Any]) -> Dict[str, str]:
    """Return the user-visible namespace, dropping RestrictedPython internals
    (the ``_print`` collector, dunder names) for clean inspection.

    Values are coerced to ``repr()`` strings so the namespace is always
    JSON-serializable: it may contain functions, custom objects, etc., and
    serializing those directly would crash :meth:`SandboxResult.model_dump`.
    """
    safe: Dict[str, str] = {}
    for k, v in local_ns.items():
        if k.startswith("_"):
            continue
        try:
            safe[k] = repr(v)
        except Exception:  # pragma: no cover - defensive
            safe[k] = f"<unrepresentable {type(v).__name__}>"
    return safe


# --------------------------------------------------------------------------
# Code that came with a request: where it may run, and running it there.
# --------------------------------------------------------------------------

def in_process_allowed() -> bool:
    """True where the operator lets a request's code run on this machine. The environment only."""
    return os.getenv(IN_PROCESS_SETTING, "").strip().lower() in ("1", "true", "yes", "on")


def runner_url() -> str:
    return os.getenv(RUNNER_SETTING, "").strip().rstrip("/")


def refusal(runner_failed: bool = False) -> str:
    why = (f"the sandbox runner at {RUNNER_SETTING} did not answer" if runner_failed
           else f"code that comes with a request runs only in the separate sandbox runner, and {RUNNER_SETTING} is not set")
    return (f"The code was not run: {why}. The operator can set {IN_PROCESS_SETTING}=1 to run it on this machine instead, "
            "where it can reach what the server can.")


def why_code_cannot_run() -> Optional[str]:
    """Why a request's code would be refused here, or None where there is a place for it."""
    return None if runner_url() or in_process_allowed() else refusal()


async def run_request_code(code: str, values: Optional[Dict[str, Any]] = None, timeout_seconds: int = 10,
                           memory_mb: Optional[int] = None) -> SandboxResult:
    """Run code that came with a request in the runner or, where the operator allows it, in a child process here.

    ``values`` are the names the code finds set; they and the result cross as
    JSON. Never raises for the code or the runner: ``error_type`` is
    :data:`NOT_RUN` when there was no place to run the code and
    :data:`BAD_INPUT` when a value could not be passed to it. ``memory_mb``
    limits the child process here, where the system has such a limit (not
    Windows); the runner has its own.
    """
    if problem := _cannot_pass(values):
        return problem
    url = runner_url()
    if url:
        answer = await _ask_runner(url, code, values or {}, timeout_seconds)
        if answer is not None:
            return answer
    return await run_here(code, values, timeout_seconds, memory_mb, runner_failed=bool(url))


async def run_here(code: str, values: Optional[Dict[str, Any]] = None, timeout_seconds: int = 10,
                   memory_mb: Optional[int] = None, *, runner_failed: bool = False) -> SandboxResult:
    """Run it in a child process on this machine, where the operator allows that, and never ask the runner."""
    if not in_process_allowed():
        return SandboxResult(success=False, error=refusal(runner_failed), error_type=NOT_RUN)
    return _cannot_pass(values) or await asyncio.to_thread(_run_in_child, code, values or {}, timeout_seconds, memory_mb)


def _cannot_pass(values: Optional[Dict[str, Any]]) -> Optional[SandboxResult]:
    try:
        json.dumps(values or {}, allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError) as exc:
        return SandboxResult(success=False, error=f"The code was not run: an input value cannot be passed to it ({exc})", error_type=BAD_INPUT)
    return None


async def _ask_runner(url: str, code: str, values: Dict[str, Any], timeout_seconds: int) -> Optional[SandboxResult]:
    """The runner's answer, or None when it gave none."""
    try:
        import httpx
    except ImportError:
        logger.warning("sandbox: httpx is not installed, so the runner cannot be asked")
        return None
    payload = {"language": "python", "code": code, "input_values": values, "timeout_s": timeout_seconds}
    try:
        async with httpx.AsyncClient(timeout=timeout_seconds + 5) as client:
            resp = await client.post(f"{url}/exec", json=payload)
        data = resp.json() if resp.status_code == 200 else None
    except (httpx.HTTPError, httpx.InvalidURL, OSError, ValueError) as exc:
        logger.warning("sandbox: the runner gave no answer (%s)", type(exc).__name__)
        return None
    if not isinstance(data, dict):
        logger.warning("sandbox: the runner answered HTTP %s and no result", resp.status_code)
        return None
    stdout = str(data.get("stdout") or "")
    if data.get("status") == "ok":
        return SandboxResult(success=True, stdout=stdout, result=data.get("result"))
    if data.get("timed_out"):
        return _timed_out(timeout_seconds)
    return SandboxResult(success=False, stdout=stdout, error=str(data.get("stderr") or "") or "the code failed in the runner",
                         error_type="RunnerError")


def _timed_out(timeout_seconds: int) -> SandboxResult:
    return SandboxResult(success=False, error=f"Execution timed out after {timeout_seconds}s", error_type="TimeoutError")


#: Seconds the child has to start. The code's own time limit counts from when it is ready, not from here.
_START_SECONDS = 60
#: What the child runs: this very file, by its path, so the application is not loaded for one short calculation.
_CHILD = "import runpy, sys; runpy.run_path(sys.argv[1], run_name='__sandbox_child__')"


def _run_in_child(code: str, values: Dict[str, Any], timeout_seconds: int, memory_mb: Optional[int] = None) -> SandboxResult:
    """The jail in a process of its own. A thread cannot be stopped, and one long power holds the whole server; a
    process is stopped, with whatever it started. It is given none of the server's secrets."""
    from app.core.subprocess_env import scrubbed_env

    env = scrubbed_env({"PYTHONPATH": os.pathsep.join(os.path.abspath(p) for p in sys.path), "PYTHONIOENCODING": "utf-8"})
    try:
        child = subprocess.Popen(
            [sys.executable, "-c", _CHILD, os.path.abspath(__file__)], env=env, cwd=tempfile.gettempdir(),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, start_new_session=True,
        )
    except OSError as exc:
        return SandboxResult(success=False, error=f"The code was not run: no process could be started for it ({exc})", error_type=NOT_RUN)
    late = threading.Timer(_START_SECONDS, end_process, [child])
    late.start()
    ready = child.stdout.readline()
    late.cancel()
    if not ready:
        _stop(child)
        return SandboxResult(success=False, error="The code was not run: the process for it did not start", error_type=NOT_RUN)
    try:
        out, _ = child.communicate(json.dumps({"code": code, "values": values, "memory_mb": memory_mb}).encode("utf-8"), timeout=timeout_seconds)
    except subprocess.TimeoutExpired:
        _stop(child)
        return _timed_out(timeout_seconds)
    try:
        return SandboxResult(**json.loads(out))
    except (TypeError, ValueError):
        return SandboxResult(success=False, error=f"The code ended its process and gave no result (exit code {child.returncode})",
                             error_type="RuntimeError")


def _stop(child: subprocess.Popen) -> None:
    """End the child and what it started, and let go of its pipes."""
    end_process(child)
    child.communicate()


def end_process(child: Any) -> None:
    """End a process started with ``start_new_session=True``, and every process it started."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(child.pid)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=False)
    else:
        try:
            os.killpg(child.pid, signal.SIGKILL)
        except ProcessLookupError:
            logger.debug("sandbox: the child had ended by itself")
    try:
        child.kill()
    except ProcessLookupError:
        logger.debug("sandbox: the child has ended")


def _plain(value: Any) -> Any:
    """A result as JSON can carry it: a numpy figure or array, a model, or else its text."""
    for name, given in (("tolist", {}), ("model_dump", {"mode": "json"})):
        if callable(getattr(value, name, None)):
            return getattr(value, name)(**given)
    return str(value)


def _limit_memory(megabytes: int) -> None:
    try:
        import resource
    except ImportError:
        logger.debug("sandbox: this system has no memory limit for a process")
        return
    _soft, hard = resource.getrlimit(resource.RLIMIT_AS)
    wanted = int(megabytes) * 1024 * 1024
    resource.setrlimit(resource.RLIMIT_AS, (wanted if hard == resource.RLIM_INFINITY else min(wanted, hard), hard))


def _child_main() -> None:
    answer_to, sys.stdout = sys.stdout, sys.stderr  # only the answer goes back, not what a library prints
    answer_to.write("ready\n")
    answer_to.flush()
    asked = json.load(sys.stdin)
    if asked.get("memory_mb"):
        _limit_memory(asked["memory_mb"])
    done = run_sandboxed(asked["code"], state=asked["values"])
    try:
        text = json.dumps({**done.model_dump(exclude={"result"}), "result": done.result}, default=_plain)
    except Exception as exc:  # noqa: BLE001 - a result of any kind may come here
        text = SandboxResult(success=False, stdout=done.stdout, error=f"The result cannot be passed back: {exc}",
                             error_type=type(exc).__name__).model_dump_json()
    answer_to.write(text)


if __name__ == "__sandbox_child__":
    _child_main()


def no_figure(result: Any) -> str:
    """Why what a code set is no answer, or "". Nothing, nan and infinity are what is left when a calculation did not come
    to a figure, wherever in the result they stand. A nan from the separate runner arrives as None."""
    if result is None:
        return "the code ran and set no result, or one that is no number: assign the answer to the variable result"
    if isinstance(result, float) and not math.isfinite(result) or isinstance(result, str) and result.strip().lower().lstrip("+-") in ("nan", "inf", "infinity"):
        return f"the result is {result}, which is no figure: the calculation did not come to an answer"
    if isinstance(result, (dict, list, tuple)):
        parts = list(result.values() if isinstance(result, dict) else result)
        if all(part is None for part in parts):
            return "the result holds nothing: the calculation did not come to an answer"
        return next((why for part in parts if part is not None and (why := no_figure(part))), "")
    return ""
