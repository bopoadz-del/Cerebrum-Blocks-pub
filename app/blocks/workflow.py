"""Workflow / Pipeline Block — Chain Cerebrum blocks declaratively.

YAML/JSON pipeline definitions. Variable interpolation between steps.
Supports manual, webhook, and cron triggers.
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

from app.core.universal_base import UniversalBlock, result_is_refusal
from app.core.typed_block import TypedBlock, Schema, ContentType
from app.core.http_errors import error_kind

logger = logging.getLogger(__name__)


class WorkflowBlock(TypedBlock):
    """Declarative pipeline orchestrator for Cerebrum Blocks."""

    name = "workflow"
    version = "1.0.0"
    description = "Chain blocks into pipelines with variable interpolation and scheduling"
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
            "workflows", "steps",
        ],
        format_hints={}
    )

    accepted_input_types = ["JSON", "PipelineDefinition"]
    produced_output_types = ["JSON", "PipelineResult"]


    default_config = {
        "max_pipeline_steps": int(os.getenv("MAX_PIPELINE_STEPS", "20")),
        "enable_scheduler": os.getenv("ENABLE_WORKFLOW_SCHEDULER", "true").lower() == "true",
        "default_timeout": int(os.getenv("WORKFLOW_STEP_TIMEOUT", "60")),
    }

    # Only the per-step timeout is the caller's to choose; the step cap and
    # the scheduler switch are deployment policy.
    call_config_keys = ("default_timeout",)

    ACTIONS = ("run", "schedule", "unschedule", "list", "get", "history", "status", "health")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('list', 'history', 'status', 'health')
    # Actions that do not take a pipeline definition (no "steps" required).
    QUERY_ACTIONS = frozenset({"unschedule", "list", "get", "history", "status", "health"})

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

    _PLACEHOLDER = re.compile(r"\{\{\s*([\w.\[\]-]+)\s*\}\}")

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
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
        self._pipelines: Dict[str, Dict] = {}
        self._scheduled_tasks: Dict[str, asyncio.Task] = {}
        self._execution_history: List[Dict] = []

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params or {}
        action = params.get("action")
        if action is None and isinstance(input_data, dict):
            action = input_data.get("action")
        action = action or "run"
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
        data = input_data or {}

        if action == "run":
            return await self._run_pipeline(data, params)
        if action == "schedule":
            return await self._schedule_pipeline(data, params)
        if action == "unschedule":
            return self._unschedule_pipeline(data)
        if action == "list":
            return self._list_pipelines()
        if action == "get":
            return self._get_pipeline(data)
        if action == "history":
            return self._get_history()
        return {
            "status": "success",
            "pipelines": len(self._pipelines),
            "scheduled": sorted(self._scheduled_tasks),
            "scheduler_enabled": bool(self.config.get("enable_scheduler", True)),
            "runs_recorded": len(self._execution_history),
        }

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
        cap = self.config.get("max_pipeline_steps", 20)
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

    # ── Core Execution ─────────────────────────────────────────────────────────

    async def _run_pipeline(self, definition: Dict, params: Dict) -> Dict:
        timeout = definition.get("timeout")
        if timeout is None:
            timeout = self.config.get("default_timeout", 60)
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
        self._pipelines[pipeline_id] = {
            k: v for k, v in definition.items() if k != "action"
        } | {"pipeline_id": pipeline_id}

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
        self._execution_history.append(run_record)
        self._execution_history = self._execution_history[-100:]  # Keep last 100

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
        return out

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
        timeout = definition.get("timeout", self.config.get("default_timeout", 60))
        errors = self._check_definition(definition, timeout)
        if errors:
            return {"status": "error", "error": "Invalid pipeline definition", "validation_errors": errors}

        self._pipelines[pipeline_id] = {k: v for k, v in definition.items() if k != "action"}

        if pipeline_id in self._scheduled_tasks:
            self._scheduled_tasks[pipeline_id].cancel()

        task = asyncio.create_task(self._scheduler_loop(pipeline_id, cron, interval))
        self._scheduled_tasks[pipeline_id] = task

        return {
            "status": "scheduled",
            "pipeline_id": pipeline_id,
            "cron": cron,
            "interval_seconds": interval,
        }

    def _unschedule_pipeline(self, data: Dict) -> Dict:
        pipeline_id = data.get("pipeline_id")
        if not isinstance(pipeline_id, str) or not pipeline_id.strip():
            return {"status": "error", "error": "pipeline_id is required"}
        task = self._scheduled_tasks.pop(pipeline_id, None)
        if task is None:
            return {"status": "error", "error": f"Pipeline '{pipeline_id}' is not scheduled"}
        task.cancel()
        self._pipelines.pop(pipeline_id, None)
        return {"status": "unscheduled", "pipeline_id": pipeline_id}

    async def _scheduler_loop(self, pipeline_id: str, cron: Optional[str], interval: Optional[float]):
        """Run the stored pipeline, then wait interval_seconds or the cron period."""
        try:
            while True:
                definition = self._pipelines.get(pipeline_id)
                if definition is None:
                    break
                await self._run_pipeline(dict(definition), {})
                await asyncio.sleep(interval if interval else self._cron_next_wait(cron))
        except asyncio.CancelledError:
            pass
        except Exception:
            logger.exception("workflow: scheduler loop crashed")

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
                    "scheduled": pid in self._scheduled_tasks,
                }
                for pid, p in self._pipelines.items()
            ],
        }

    def _get_pipeline(self, data: Dict) -> Dict:
        pipeline_id = data.get("pipeline_id")
        if not isinstance(pipeline_id, str) or not pipeline_id.strip():
            return {"status": "error", "error": "pipeline_id is required"}
        p = self._pipelines.get(pipeline_id)
        if not p:
            return {"status": "error", "error": f"Pipeline '{pipeline_id}' not found"}
        return {"status": "success", "pipeline": p}

    def _get_history(self) -> Dict:
        return {
            "status": "success",
            "runs": self._execution_history[-20:],  # Last 20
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
