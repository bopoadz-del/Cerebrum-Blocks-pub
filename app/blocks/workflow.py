"""Workflow / Pipeline Block — Chain Cerebrum blocks declaratively.

YAML/JSON pipeline definitions. Variable interpolation between steps.
A pipeline runs when it is asked for, or by a schedule (every so many seconds
or minutes) that is kept in one file under DATA_DIR. In a program that stays
alive a due pipeline runs by itself; otherwise it runs when the product calls
run_due on its own timer.
"""

import os
import time
import uuid
import json
import logging
import re
import asyncio
from typing import Any, Dict, List, Optional
from datetime import datetime, timezone

from app.core.kept import kept
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock, result_is_refusal
from app.core.typed_block import TypedBlock, Schema, ContentType
from app.core.http_errors import error_kind

logger = logging.getLogger(__name__)


class _Book:
    """What the block keeps. It is opened for a moment only, not around the whole call as other blocks do it: a pipeline
    may run for minutes, and no other call has to wait for it."""

    name = "workflow"
    keeps = ("pipelines", "schedules", "history", "runs")

    def __init__(self, config: Dict):
        self.config = config
        self.pipelines: Dict[str, Dict] = {}
        self.schedules: Dict[str, Dict] = {}  # id -> {definition, every, next_at}
        self.history: List[Dict] = []  # the last 100 runs
        self.runs = 0  # all of them


class WorkflowBlock(TypedBlock):
    """Declarative pipeline orchestrator for Cerebrum Blocks."""

    name = "workflow"
    version = "1.0.0"
    description = (
        "Chain blocks into pipelines with variable interpolation. Pipelines, schedules and the last 100 runs are kept in one file under DATA_DIR. "
        "A schedule runs by itself only while the program that made it stays alive; elsewhere the product calls run_due on its own timer."
    )
    layer = 2
    tags = ["workflow", "pipeline", "orchestration", "automation", "core"]
    requires = []

    input_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["steps"],
        optional_fields=["pipeline_id", "trigger", "timeout"],
        format_hints={}
    )

    # Only "status" is guaranteed by every action (run/list/get/history/health);
    # run-specific fields are optional so the contract matches reality.
    output_schema = Schema(
        content_type=ContentType.JSON,
        required_fields=["status"],
        optional_fields=[
            "pipeline_id", "run_id", "step_count", "results",
            "execution_time_ms", "final_output", "pipelines", "runs",
            "workflows", "steps", "due", "next_run_at", "total", "left_out",
        ],
        format_hints={}
    )

    accepted_input_types = ["JSON", "PipelineDefinition"]
    produced_output_types = ["JSON", "PipelineResult"]


    # The two numbers are read at use (see _whole): a setting left empty, or not a number, never breaks the import.
    default_config = {
        "max_pipeline_steps": None,
        "enable_scheduler": os.getenv("ENABLE_WORKFLOW_SCHEDULER", "true").lower() == "true",
        "default_timeout": None,
    }

    # Only the per-step timeout is the caller's to choose; the step cap and
    # the scheduler switch are deployment policy.
    call_config_keys = ("default_timeout",)

    ACTIONS = ("run", "schedule", "run_due", "unschedule", "list", "get", "history", "status", "health")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('run_due', 'list', 'history', 'status', 'health')
    # Actions that do not take a pipeline definition (no "steps" required).
    QUERY_ACTIONS = frozenset({"run_due", "unschedule", "list", "get", "history", "status", "health"})

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"pipeline_id": "daily-report", "steps": [...]}',
            "multiline": True,
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "pipeline_id", "type": "text", "label": "Pipeline ID"},
                {"name": "status", "type": "text", "label": "Status"},
                {"name": "results", "type": "json", "label": "Step Results"},
                {"name": "execution_time_ms", "type": "number", "label": "Time (ms)"},
            ],
        },
        "params": [
            {
                "name": "action",
                "type": "select",
                "label": "Action",
                "options": list(ACTIONS),
                "default": "run",
            },
            {"name": "default_timeout", "type": "number", "label": "Step Timeout (s)", "default": 60},
        ],
        "quick_actions": [
            {"icon": "⏩", "label": "Run Pipeline", "prompt": "Run a pipeline"},
            {"icon": "📅", "label": "Schedule", "prompt": "Schedule a recurring pipeline"},
        ],
    }

    # Whatever stands in double braces is a reference: one that cannot be read does not resolve, and is refused as such.
    _PLACEHOLDER = re.compile(r"\{\{\s*([^{}]*?)\s*\}\}")

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """The shared base stands around the call; the book is opened inside it (see _Book)."""
        params = params or {}
        action = params.get("action") if isinstance(params, dict) else None
        if action is None and isinstance(input_data, dict):
            action = input_data.get("action")
        if isinstance(input_data, str):
            text = input_data.strip()
            if text.startswith("{"):
                # A pipeline definition sent as JSON text.
                try:
                    input_data = json.loads(text)
                except json.JSONDecodeError:
                    pass
            elif action in {"get", "unschedule"}:
                input_data = {"pipeline_id": text}
        return await super().execute(input_data, params)

    def validate_input(self, data: Any) -> Dict[str, Any]:
        if isinstance(data, dict) and data.get("action") in self.QUERY_ACTIONS:
            return {"valid": True, "errors": [], "warnings": [], "data": data}
        return super().validate_input(data)

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self._book = _Book(self.config)
        self._scheduled_tasks: Dict[str, asyncio.Task] = {}  # the loops of this program, gone with it

    @property
    def _execution_history(self) -> List[Dict]:
        return self._book.history

    @staticmethod
    def _plain(value: Any) -> Any:
        """As it can be written down."""
        return json.loads(json.dumps(value, default=str))

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        data = one_call(input_data, params) if input_data is None or isinstance(input_data, dict) else {}
        action = data.get("action") or params.get("action") or "run"
        if action not in self.ACTIONS:
            return {
                "status": "error",
                "error": f"Unknown action: {action}",
                "valid_actions": list(self.ACTIONS),
            }
        if input_data is not None and not isinstance(input_data, dict):
            return {
                "status": "error",
                "error": "workflow input must be an object (a pipeline definition "
                         f"or a pipeline_id), got {type(input_data).__name__}",
            }

        if action == "run":
            return await self._run_pipeline(data, params)
        if action == "schedule":
            return await self._schedule_pipeline(data, params)
        if action == "run_due":
            return await self._run_due()
        async with kept(self._book) as in_a_file:
            if action == "unschedule":
                out = self._unschedule_pipeline(data)
            elif action == "list":
                out = self._list_pipelines()
            elif action == "get":
                out = self._get_pipeline(data)
            elif action == "history":
                out = self._get_history()
            else:
                out = {
                    "status": "success",
                    "pipelines": len(self._book.pipelines),
                    "scheduled": sorted(self._book.schedules),
                    "scheduler_enabled": bool(self.config.get("enable_scheduler", True)),
                    "runs_recorded": self._book.runs,
                }
        return self._said(out, in_a_file)

    @staticmethod
    def _said(out: Dict, in_a_file: Any) -> Dict:
        return out if in_a_file else {**out, "kept": "in memory only: gone when this program ends or the block is made anew; name a folder with DATA_DIR"}

    # ── Definition checks ─────────────────────────────────────────────────────

    @staticmethod
    def _step_block(step: Dict) -> Any:
        # "block_id" accepted as an alias: consumers outside this repo (the
        # CerebrumDev factory, block.json, the lockfile) call it block_id.
        return step.get("block") if step.get("block") is not None else step.get("block_id")

    def _check_definition(self, definition: Dict, timeout: Any) -> List[str]:
        """Every way a pipeline definition is malformed, before anything runs."""
        errors: List[str] = []
        pid = definition.get("pipeline_id")
        if pid is not None and (not isinstance(pid, str) or not pid.strip()):
            errors.append("pipeline_id must be a non-empty string")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            errors.append("timeout must be a positive number of seconds")
        steps = definition.get("steps")
        if not isinstance(steps, list):
            errors.append(f"steps must be a list of step objects, got {type(steps).__name__}")
            return errors
        if not steps:
            errors.append("No steps defined")
            return errors
        cap = self._whole("max_pipeline_steps", "MAX_PIPELINE_STEPS", 20)
        if len(steps) > cap:
            errors.append(f"Max {cap} steps allowed, got {len(steps)}")
        seen = set()
        for idx, step in enumerate(steps):
            if not isinstance(step, dict):
                errors.append(f"step {idx}: must be an object, got {type(step).__name__}")
                continue
            block_name = self._step_block(step)
            if not isinstance(block_name, str) or not block_name.strip():
                errors.append(f"step {idx}: no block specified (\"block\" must name a block)")
            step_id = step.get("id", f"step_{idx}")
            if not isinstance(step_id, str) or not step_id.strip():
                errors.append(f"step {idx}: id must be a non-empty string")
            elif step_id in seen:
                errors.append(f"step {idx}: duplicate step id '{step_id}'")
            else:
                seen.add(step_id)
            if "params" in step and not isinstance(step["params"], dict):
                errors.append(f"step {idx}: params must be an object")
            for flag in ("continue_on_error", "stop_on_error"):
                if flag in step and not isinstance(step[flag], bool):
                    errors.append(f"step {idx}: {flag} must be true or false")
        return errors

    def _whole(self, key: str, setting: str, fallback: int) -> Any:
        """The config's value as given (checked where it is used), else the
        setting read now as a whole number, else the fallback. An empty setting
        is the fallback; one that is no whole number is refused, by its name."""
        given = self.config.get(key)
        if given is not None and given != "":
            return given
        raw = os.getenv(setting)
        if not raw:
            return fallback
        try:
            return int(raw)
        except ValueError:
            raise ValueError(f"the setting {setting} is no whole number: {raw!r}") from None

    # ── Core Execution ─────────────────────────────────────────────────────────

    async def _run_pipeline(self, definition: Dict, params: Dict) -> Dict:
        timeout = definition.get("timeout")
        if timeout is None:
            timeout = self._whole("default_timeout", "WORKFLOW_STEP_TIMEOUT", 60)
        errors = self._check_definition(definition, timeout)
        if errors:
            return {
                "status": "error",
                "error": errors[0] if len(errors) == 1 else "Invalid pipeline definition",
                "validation_errors": errors,
                "pipeline_id": definition.get("pipeline_id"),
            }

        pipeline_id = definition.get("pipeline_id") or str(uuid.uuid4())[:8]
        steps = definition["steps"]
        known_as = {k: v for k, v in definition.items() if k != "action"} | {"pipeline_id": pipeline_id}

        # Pre-flight: every block must resolve before anything runs, so a
        # misspelled block never leaves a half-executed pipeline behind.
        blocks: Dict[int, Any] = {}
        unresolved = []
        for idx, step in enumerate(steps):
            name = self._step_block(step).strip()
            try:
                instance = self.resolve_block(name)
            except Exception as e:  # restricted / tier-gated resolution
                instance = None
                unresolved.append(f"step {idx}: block '{name}' cannot be used: {e}")
                continue
            if instance is None:
                unresolved.append(f"step {idx}: block '{name}' not found")
            else:
                blocks[idx] = instance

        start_time = time.time()
        context: Dict[str, Any] = {"pipeline_id": pipeline_id, "steps": {}}
        step_results: List[Dict] = []
        failures: List[str] = []

        if unresolved:
            for idx, step in enumerate(steps):
                entry = {
                    "step_id": step.get("id", f"step_{idx}"),
                    "block": self._step_block(step),
                    "status": "failed" if idx not in blocks else "skipped",
                }
                if idx not in blocks:
                    entry["error"] = next(u for u in unresolved if u.startswith(f"step {idx}:"))
                step_results.append(entry)
            failures.extend(unresolved)
        else:
            for idx, step in enumerate(steps):
                step_id = step.get("id", f"step_{idx}")
                block_name = self._step_block(step).strip()
                entry = {"step_id": step_id, "block": block_name}
                try:
                    step_input = self._interpolate(step.get("input", {}), context)
                    step_params = self._interpolate(step.get("params", {}), context)
                except KeyError as e:
                    entry.update(status="failed", error=f"Interpolation error: {e.args[0]}")
                else:
                    try:
                        result = await asyncio.wait_for(
                            blocks[idx].execute(step_input, step_params), timeout=timeout
                        )
                    except asyncio.TimeoutError:
                        entry.update(status="failed", error=f"Timeout after {timeout}s")
                    except Exception as e:
                        entry.update(status="failed", error=str(e), error_kind=error_kind(e))
                    else:
                        context["steps"][step_id] = result
                        failed = not isinstance(result, dict) or result_is_refusal(result)
                        entry.update(status="failed" if failed else "success", result=result)
                        if failed:
                            entry["error"] = self._step_error(result)
                step_results.append(entry)
                if entry["status"] == "failed":
                    failures.append(f"step '{step_id}' ({block_name}): {entry['error']}")
                    tolerate = step.get("continue_on_error", step.get("stop_on_error") is False)
                    if not tolerate:
                        for rest_idx in range(idx + 1, len(steps)):
                            rest = steps[rest_idx]
                            step_results.append({
                                "step_id": rest.get("id", f"step_{rest_idx}"),
                                "block": self._step_block(rest),
                                "status": "skipped",
                            })
                        break

        succeeded = sum(1 for r in step_results if r.get("status") == "success")
        if not failures:
            overall_status = "completed"
        elif succeeded:
            overall_status = "partial"
        else:
            overall_status = "failed"

        execution_time_ms = int((time.time() - start_time) * 1000)
        run_record = {
            "run_id": str(uuid.uuid4())[:8],
            "pipeline_id": pipeline_id,
            "status": overall_status,
            "started_at": datetime.now(timezone.utc).isoformat(),
            "execution_time_ms": execution_time_ms,
            "step_results": step_results,
        }
        async with kept(self._book) as in_a_file:
            self._book.pipelines[pipeline_id] = self._plain(known_as)
            self._book.history[:] = [*self._book.history, self._plain(run_record)][-100:]  # Keep last 100
            self._book.runs += 1

        last_ran = [r for r in step_results if r.get("status") != "skipped"]
        out = {
            "status": overall_status,
            "pipeline_id": pipeline_id,
            "run_id": run_record["run_id"],
            "step_count": len(steps),
            "results": step_results,
            "execution_time_ms": execution_time_ms,
            # A failed last step carries status/error and no "result" key.
            "final_output": last_ran[-1].get("result", {}) if last_ran else {},
        }
        if failures:
            # A pipeline that did not complete is not a success.
            out["success"] = False
            out["error"] = (
                f"pipeline {overall_status}: {failures[0]}"
                if len(failures) == 1
                else f"pipeline {overall_status}: {len(failures)} steps failed; first: {failures[0]}"
            )
            out["failed_steps"] = failures
        return self._said(out, in_a_file)

    @staticmethod
    def _step_error(result: Any) -> str:
        if not isinstance(result, dict):
            return f"block returned {type(result).__name__}, not an envelope"
        inner = result.get("result")
        for source in (inner, result):
            if isinstance(source, dict) and (source.get("error") or source.get("reason")):
                return str(source.get("error") or source["reason"])
        return "block reported an error"

    # ── Scheduling ─────────────────────────────────────────────────────────────

    _CRON_EVERY_N = re.compile(r"^\*/([1-9][0-9]*)(\s+\*){4}$")

    async def _schedule_pipeline(self, definition: Dict, params: Dict) -> Dict:
        if not self.config.get("enable_scheduler", True):
            return {"status": "error", "error": "Scheduler disabled"}

        pipeline_id = definition.get("pipeline_id")
        if not isinstance(pipeline_id, str) or not pipeline_id.strip():
            return {"status": "error", "error": "pipeline_id required for scheduling"}
        trigger = definition.get("trigger")
        if not isinstance(trigger, dict):
            return {"status": "error", "error": "Schedule requires a trigger object with cron or interval_seconds"}
        cron = trigger.get("cron")
        interval = trigger.get("interval_seconds")
        if cron is None and interval is None:
            return {"status": "error", "error": "Schedule requires cron or interval_seconds"}
        if interval is not None and (
            isinstance(interval, bool) or not isinstance(interval, (int, float)) or interval <= 0
        ):
            return {"status": "error", "error": "interval_seconds must be a positive number"}
        if cron is not None and interval is None:
            if not isinstance(cron, str) or not self._CRON_EVERY_N.match(cron.strip()):
                return {
                    "status": "error",
                    "error": "Unsupported cron expression; supported form is '*/N * * * *' (every N minutes)",
                }
        timeout = definition.get("timeout")
        if timeout is None:
            timeout = self._whole("default_timeout", "WORKFLOW_STEP_TIMEOUT", 60)
        errors = self._check_definition(definition, timeout)
        if errors:
            return {"status": "error", "error": "Invalid pipeline definition", "validation_errors": errors}

        every = interval if interval else self._cron_next_wait(cron)
        known_as = self._plain({k: v for k, v in definition.items() if k != "action"})
        next_at = time.time()  # the first run is due at once
        async with kept(self._book) as in_a_file:
            before = self._book.schedules.get(pipeline_id)
            self._book.pipelines[pipeline_id] = known_as
            self._book.schedules[pipeline_id] = {"definition": known_as, "every": every, "next_at": next_at}

        if pipeline_id in self._scheduled_tasks:
            self._scheduled_tasks[pipeline_id].cancel()
        self._scheduled_tasks[pipeline_id] = asyncio.create_task(self._scheduler_loop(pipeline_id, every))

        return self._said({
            "status": "scheduled",
            "pipeline_id": pipeline_id,
            "cron": cron,
            "interval_seconds": interval,
            "next_run_at": datetime.fromtimestamp(next_at, timezone.utc).isoformat(),
            **({"replaced": {"steps": [self._step_block(s) for s in before["definition"].get("steps") or []], "every_seconds": before["every"]}} if before else {}),
            "note": "it runs by itself only while this program stays alive; otherwise when run_due is called",
        }, in_a_file)

    async def _run_due(self, only: Optional[str] = None) -> Dict:
        """Run what is due. Each due run is taken from the book first, so that of two programs only one runs it."""
        if not self.config.get("enable_scheduler", True):
            return {"status": "error", "error": "Scheduler disabled"}
        due = []
        async with kept(self._book) as in_a_file:
            now = time.time()
            for pid, schedule in self._book.schedules.items():
                if schedule["next_at"] <= now and only in (None, pid):
                    schedule["next_at"] = now + schedule["every"]
                    due.append((pid, dict(schedule["definition"])))
        runs = []
        for n, (_, definition) in enumerate(due):
            try:
                out = await self._run_pipeline(definition, {})
            except asyncio.CancelledError:  # the program ends: what was not finished is due again
                async with kept(self._book):
                    for pid, _ in due[n:]:
                        if pid in self._book.schedules:
                            self._book.schedules[pid]["next_at"] = now
                raise
            runs.append({k: out.get(k) for k in ("pipeline_id", "run_id", "status", "error") if out.get(k) is not None})
        return self._said({"status": "success", "due": len(due), "runs": runs}, in_a_file)

    def _unschedule_pipeline(self, data: Dict) -> Dict:
        pipeline_id = data.get("pipeline_id")
        if not isinstance(pipeline_id, str) or not pipeline_id.strip():
            return {"status": "error", "error": "pipeline_id is required"}
        task = self._scheduled_tasks.pop(pipeline_id, None)
        if task is not None:
            task.cancel()
        if self._book.schedules.pop(pipeline_id, None) is None:
            return {"status": "error", "error": f"Pipeline '{pipeline_id}' is not scheduled"}
        self._book.pipelines.pop(pipeline_id, None)
        return {"status": "unscheduled", "pipeline_id": pipeline_id}

    async def _scheduler_loop(self, pipeline_id: str, every: float):
        """In a program that stays alive: run the pipeline whenever it is due, until it is unscheduled anywhere."""
        try:
            await asyncio.sleep(0.1)  # a program that ends with the call that scheduled takes no run with it
            while True:
                try:
                    await self._run_due(pipeline_id)
                except Exception:
                    logger.exception("workflow: a scheduled run of %s broke; the next one is tried", pipeline_id)
                if pipeline_id not in self._book.schedules:
                    break
                await asyncio.sleep(every)
        except asyncio.CancelledError:
            pass

    def _cron_next_wait(self, cron: str) -> int:
        """Seconds between runs for a '*/N * * * *' cron; 300 if unparseable
        (schedule refuses those up front, so this is only a guard)."""
        try:
            parts = cron.split()
            if len(parts) >= 1 and parts[0].startswith("*/"):
                minutes = int(parts[0][2:])
                return minutes * 60
        except Exception:
            logger.exception("workflow: failed to parse cron expression %r", cron)
        return 300

    # ── Queries ────────────────────────────────────────────────────────────────

    def _list_pipelines(self) -> Dict:
        return {
            "status": "success",
            "pipelines": [
                {
                    "pipeline_id": pid,
                    "step_count": len(p.get("steps", [])),
                    "scheduled": pid in self._book.schedules,
                }
                for pid, p in self._book.pipelines.items()
            ],
        }

    def _get_pipeline(self, data: Dict) -> Dict:
        pipeline_id = data.get("pipeline_id")
        if not isinstance(pipeline_id, str) or not pipeline_id.strip():
            return {"status": "error", "error": "pipeline_id is required"}
        p = self._book.pipelines.get(pipeline_id)
        if not p:
            return {"status": "error", "error": f"Pipeline '{pipeline_id}' not found"}
        return {"status": "success", "pipeline": p}

    def _get_history(self) -> Dict:
        shown = self._book.history[-20:]
        return {
            "status": "success",
            "runs": shown,  # Last 20
            "total": self._book.runs,
            "left_out": self._book.runs - len(shown),
        }

    # ── Variable Interpolation ─────────────────────────────────────────────────

    def _interpolate(self, obj: Any, context: Dict) -> Any:
        """Replace {{steps.step_id.path}} with values from earlier steps.

        A string that is exactly one placeholder takes the referenced value
        as-is (objects stay objects); placeholders inside longer text are
        substituted as text. A reference that does not resolve raises
        KeyError -- a step never runs on a silently blanked input.
        """
        if isinstance(obj, str):
            whole = self._PLACEHOLDER.fullmatch(obj.strip())
            if whole:
                return self._resolve_path(whole.group(1), context)
            return self._PLACEHOLDER.sub(
                lambda m: self._as_text(self._resolve_path(m.group(1), context)), obj
            )
        if isinstance(obj, dict):
            return {k: self._interpolate(v, context) for k, v in obj.items()}
        if isinstance(obj, list):
            return [self._interpolate(item, context) for item in obj]
        return obj

    @staticmethod
    def _as_text(value: Any) -> str:
        if isinstance(value, (dict, list)):
            return json.dumps(value, default=str)
        return str(value)

    def _resolve_path(self, path: str, context: Dict) -> Any:
        """Resolve a dotted path like steps.design.result.text (list indexes
        as .0 or [0])."""
        current: Any = context
        if not path.strip(".[]"):
            raise KeyError(f"'{{{{{path}}}}}' names nothing")
        for part in re.split(r"\.|\[|\]", path):
            if part == "":
                continue
            if isinstance(current, dict) and part in current:
                current = current[part]
            elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
                current = current[int(part)]
            else:
                raise KeyError(f"'{{{{{path}}}}}' does not resolve (no '{part}')")
        return current
