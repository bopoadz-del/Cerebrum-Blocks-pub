#!/usr/bin/env python3
"""
Adapter for Cerebrum block: level_certifier
"""

import asyncio

from app.blocks.level_certifier import LevelCertifierBlock


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """Execute the level_certifier block."""
    instance = LevelCertifierBlock()
    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}
    envelope = _run_async(instance.execute(input_data, params))
    if envelope.get("status") in ("error", "refused"):
        inner = envelope.get("result")
        message = inner.get("error") if isinstance(inner, dict) else inner
        raise RuntimeError(message or envelope.get("error") or "level_certifier block failed")

    return envelope.get("result", envelope)
