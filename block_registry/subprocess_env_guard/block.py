#!/usr/bin/env python3
"""
Adapter for Cerebrum block: subprocess_env_guard
"""

import asyncio

from app.blocks.subprocess_env_guard import SubprocessEnvGuardBlock


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """Execute the subprocess_env_guard block."""
    instance = SubprocessEnvGuardBlock()
    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}
    envelope = _run_async(instance.execute(input_data, params))
    if envelope.get("status") in ("error", "refused"):
        inner = envelope.get("result")
        message = inner.get("error") if isinstance(inner, dict) else inner
        raise RuntimeError(message or envelope.get("error") or "subprocess_env_guard block failed")

    return envelope.get("result", envelope)
