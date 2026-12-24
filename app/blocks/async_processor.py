"""Async Processor Block - jobs with a record that outlives the call.

With Celery (``celery_app``: "module:name", set by the product) a job goes to the product's workers and runs there. Without
it there is no worker: the job runs within the ``dispatch`` call itself, up to ``timeout`` seconds, and dispatch answers when
it has ended. In both cases the job and its result are kept, and ``status`` and ``result`` know them in a later call.

A job is one action of a block, "block.action". Which ones a request may ask for is the product's to say, in
``allowed_tasks`` (config or beside the input); a task the product itself says beside the input needs no list.
"""

import asyncio
import importlib
import time
import uuid
from typing import Any, Dict

from app.core.http_errors import error_kind
from app.core.kept import CannotKeep, kept, pack
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock

NO_FILE = "in memory only: gone when this program ends or the block is made anew; name a file with store_path or DATA_DIR"


class _Jobs:
    """The kept records. They are held for as long as it takes to read or write them, never while a job runs."""

    name = "async_processor"
    keeps = ("jobs",)

    def __init__(self, config):
        self.config = config
        self.jobs: Dict[str, Dict[str, Any]] = {}


class AsyncProcessorBlock(UniversalBlock):
    """Run block actions as jobs whose state and result are kept."""

    name = "async_processor"
    version = "1.0.0"
    description = (
        "Jobs with a kept record: a block's action goes to the product's Celery workers, or without Celery runs within the "
        "dispatch call; its state and result can be asked for in later calls"
    )
    layer = 0
    tags = ["infrastructure", "async", "queue", "worker"]
    requires = []

    default_config = {
        "default_timeout": 300,
        "celery_app": None,  # e.g. "tasks:celery_app" if Celery is configured
        "allowed_tasks": [],  # what a request may ask for: "block.action"
    }

    call_config_keys = ("default_timeout",)

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"action": "dispatch", "task": "clash_triage.triage", "args": {"findings": []}}',
            "multiline": False
        },
        "output": {
            "type": "json",
            "fields": [
                {"name": "job_id", "type": "text", "label": "Job ID"}
            ]
        },
        "quick_actions": [
            {"icon": "🚀", "label": "Dispatch Job", "prompt": '{"action":"dispatch","task":"clash_triage.triage","args":{"findings":[]}}'},
            {"icon": "🔍", "label": "Check Status", "prompt": '{"action":"status","job_id":"your-job-id"}'}
        ]
    }

    ACTIONS = ("dispatch", "status", "result", "cancel", "list", "health_check")
    ENDED = ("completed", "failed", "cancelled", "lost")

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._book = _Jobs(self.config)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        beside = params or {}
        said = one_call(input_data if isinstance(input_data, dict) else {}, beside)
        action = said.get("action") or "status"
        if action not in self.ACTIONS:
            return {"status": "error", "error": f"Unknown action: {action}. Use: {', '.join(self.ACTIONS)}"}
        said["_celery"] = self._celery(beside)
        answer = await getattr(self, f"_{action}")(said, beside)
        async with kept(self._book) as in_a_file:
            pass
        return answer if in_a_file else {**answer, "kept": NO_FILE}

    def _celery(self, beside: Dict) -> Any:
        """The product's Celery app. One that is named and cannot be had is an error, never a job run elsewhere instead."""
        named = beside.get("celery_app") or self.config.get("celery_app")
        if not named:
            return None
        module, _, name = str(named).partition(":")
        try:
            return getattr(importlib.import_module(module), name)
        except Exception as exc:  # noqa: BLE001 - whatever its module raises
            raise RuntimeError(f"the Celery app {named!r} cannot be loaded: {type(exc).__name__}: {exc}") from exc

    async def _write(self, job_id: str, **fields: Any) -> Dict[str, Any]:
        async with kept(self._book):
            job = self._book.jobs.setdefault(job_id, {"job_id": job_id})
            if job.get("status") != "cancelled":
                job.update(fields)
            return dict(job)

    async def _read(self, said: Dict) -> Dict[str, Any]:
        job_id = said.get("job_id")
        if not job_id:
            raise ValueError("No job_id provided")
        async with kept(self._book):
            job = self._book.jobs.get(job_id)
        if job is None:
            raise ValueError(f"Job not found: {job_id}")
        job = dict(job)
        if job.get("celery_task_id"):
            if said["_celery"] is None:
                raise RuntimeError("this job is with Celery; name its celery_app to ask for it")
            task = said["_celery"].AsyncResult(job["celery_task_id"])
            job["status"] = {"success": "completed", "failure": "failed", "revoked": "cancelled", "pending": "queued", "started": "running"}.get(
                str(task.status).lower(), str(task.status).lower())
            if task.ready():
                job["result"] = task.result if task.successful() else {"error": str(task.result)}
        elif job["status"] == "running" and time.time() > job["started_at"] + job["timeout"] + 30:
            job["status"] = "lost"
            job["result"] = {"error": "the call that ran this job ended without writing its result"}
        return job

    async def _dispatch(self, said: Dict, beside: Dict) -> Dict:
        task, args = said.get("task"), said.get("args") or {}
        if not isinstance(task, str) or not task.strip():
            return {"status": "error", "error": "No task name provided"}
        if not isinstance(args, dict):
            return {"status": "error", "error": "args must be an object"}
        allowed = beside.get("allowed_tasks") or self.config.get("allowed_tasks") or []
        if beside.get("task") != task and task not in allowed:
            return {"status": "error", "error": f"task {task[:80]!r} is not among those the product allows a request (allowed_tasks)"}
        timeout = beside["timeout"] if beside.get("timeout") is not None else self.config.get("default_timeout")
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
            return {"status": "error", "error": "timeout must be a number of seconds above 0"}

        job_id = f"job-{uuid.uuid4().hex[:12]}"
        if said["_celery"] is not None:
            sent = said["_celery"].send_task(task, kwargs=args, time_limit=timeout)
            await self._write(job_id, task=task, status="queued", celery_task_id=sent.id, created_at=time.time(), result=None)
            return {"status": "success", "job_id": job_id, "job_status": "queued", "backend": "celery"}

        block_name, _, action = task.partition(".")
        block = self.resolve_block(block_name) if action and block_name != self.name else None
        if block is None:
            return {"status": "error", "error": f"Unknown task: {task[:80]!r}; a task is 'block.action' of a block that is here"}
        await self._write(job_id, task=task, status="running", created_at=time.time(), started_at=time.time(), timeout=timeout, result=None)
        try:
            answer = await asyncio.wait_for(block.execute(args, {"action": action}), timeout)
            result, status = answer.get("result", answer), "failed" if answer.get("status") in ("error", "refused") else "completed"
        except asyncio.TimeoutError:
            result, status = {"error": f"stopped after {timeout} seconds"}, "failed"
        except Exception as exc:  # noqa: BLE001 - the job's own failure is its record
            result, status = {"error": str(exc), "error_kind": error_kind(exc)}, "failed"
        kept_result, not_kept = result, {}
        try:
            pack(result)
        except CannotKeep as exc:
            kept_result, not_kept = None, {"result_not_kept": str(exc)}
        job = await self._write(job_id, status=status, result=kept_result, finished_at=time.time(), **not_kept)
        return {"status": "success", "job_id": job_id, "job_status": job["status"], "backend": "this call", "result": result, **not_kept}

    async def _status(self, said: Dict, beside: Dict) -> Dict:
        return {"status": "success", "job": await self._read(said)}

    async def _result(self, said: Dict, beside: Dict) -> Dict:
        job = await self._read(said)
        ready = job["status"] in self.ENDED
        out = {"status": "success", "ready": ready, "job_id": job["job_id"], "job_status": job["status"]}
        if ready:
            out["result"] = job.get("result")
        if job.get("result_not_kept"):
            out["result_not_kept"] = job["result_not_kept"]
        return out

    async def _cancel(self, said: Dict, beside: Dict) -> Dict:
        job = await self._read(said)
        if job["status"] in self.ENDED:
            return {"status": "error", "error": f"the job is already {job['status']}", "job_id": job["job_id"]}
        if not job.get("celery_task_id"):
            return {"status": "error", "error": "the job runs in the call that gave it and cannot be stopped from another", "job_id": job["job_id"]}
        said["_celery"].control.revoke(job["celery_task_id"], terminate=True)
        await self._write(job["job_id"], status="cancelled")
        return {"status": "success", "cancelled": True, "job_id": job["job_id"]}

    async def _list(self, said: Dict, beside: Dict) -> Dict:
        async with kept(self._book):
            jobs = [{k: v for k, v in job.items() if k != "result"} for job in self._book.jobs.values()]
        wanted = said.get("status")
        jobs = [job for job in jobs if not wanted or job["status"] == wanted]
        return {"status": "success", "jobs": jobs, "count": len(jobs), "note": "each job as it was last written; ask status for one with Celery"}

    async def _health_check(self, said: Dict, beside: Dict) -> Dict:
        listed = (await self._list({}, beside))["jobs"]
        return {
            "status": "success",
            "block": self.name,
            "version": self.version,
            "celery_connected": said["_celery"] is not None,
            "runs": "with the product's Celery workers" if said["_celery"] is not None else "within the dispatch call; there is no worker",
            "active_jobs": sum(job["status"] == "running" for job in listed),
            "total_jobs": len(listed),
        }
