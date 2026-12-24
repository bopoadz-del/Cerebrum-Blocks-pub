#!/usr/bin/env python3
"""
Adapter for Cerebrum block: posture_model
"""

import asyncio

from app.blocks.posture_model import PostureModelBlock


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """Execute the posture_model block."""
    instance = PostureModelBlock()
    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}
    envelope = _run_async(instance.execute(input_data, params))
    inner = envelope.get("result", {})
    # a refusal with its reason is this block's answer and is handed back; only an error is raised
    told = isinstance(inner, dict) and inner.get("status") in ("refused", "failed")
    if envelope.get("status") == "error" and not told:
        message = inner.get("error") if isinstance(inner, dict) else str(inner)
        raise RuntimeError(message or "posture_model block failed")
    return envelope.get("result", envelope)
