#!/usr/bin/env python3
"""
Adapter for Cerebrum block: workflow_scheduler
Wraps app.blocks.workflow_scheduler.WorkflowSchedulerBlock into a synchronous run() function.
"""

import asyncio
import os
from app.blocks.workflow_scheduler import WorkflowSchedulerBlock


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """
    Execute the workflow_scheduler block.
    Accepts keyword args matching the block's inputs/params, and ``executor``, the
    product's own function that does the work a schedule points at.
    Returns the standardized block result payload.
    """
    config = {k: kwargs.pop(k) for k in ("store_path", "max_notify_retries") if k in kwargs}
    # Each call is a new instance, so what it keeps must be in a file.
    folder = os.environ.get("DATA_DIR")
    config["store_path"] = config.get("store_path") or (os.path.join(folder, "workflow_scheduler.db") if folder else None)
    if not config["store_path"]:
        raise RuntimeError("workflow_scheduler needs store_path, the file it keeps its records in, or the DATA_DIR setting")
    executor = kwargs.pop("executor", None)
    instance = WorkflowSchedulerBlock(config=config)
    if callable(executor):
        instance.wire_executor(executor)

    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}

    try:
        envelope = _run_async(instance.execute(input_data, params))
    finally:
        instance.close()
    inner = envelope.get("result", {})
    # a refusal with its reason is this block's answer and is handed back; only an error is raised
    told = isinstance(inner, dict) and inner.get("status") in ("refused", "failed")
    if envelope.get("status") == "error" and not told:
        message = inner.get("error") if isinstance(inner, dict) else str(inner)
        raise RuntimeError(message or "workflow_scheduler block failed")

    return envelope.get("result", envelope)
