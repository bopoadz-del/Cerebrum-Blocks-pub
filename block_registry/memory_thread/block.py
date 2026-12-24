#!/usr/bin/env python3
"""
Adapter for Cerebrum block: memory_thread
Wraps app.blocks.memory_thread.MemoryThreadBlock into a synchronous run() function.
"""

import asyncio
import os
from app.blocks.memory_thread import MemoryThreadBlock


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
    Execute the memory_thread block.
    Accepts keyword args matching the block's inputs/params.
    Returns the standardized block result payload.
    """
    config = {k: kwargs.pop(k) for k in ("store_path",) if k in kwargs}
    # Each call is a new instance, so what it keeps must be in a file.
    folder = os.environ.get("DATA_DIR")
    config["store_path"] = config.get("store_path") or (os.path.join(folder, "memory_thread.db") if folder else None)
    if not config["store_path"]:
        raise RuntimeError("memory_thread needs store_path, the file it keeps its records in, or the DATA_DIR setting")
    instance = MemoryThreadBlock(config=config)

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
        raise RuntimeError(message or "memory_thread block failed")

    return envelope.get("result", envelope)
