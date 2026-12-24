#!/usr/bin/env python3
"""
Auto-generated adapter for Cerebrum block: event_bus
Wraps app.blocks.event_bus into a synchronous run() function.
"""

import asyncio
from app.blocks import get_block

# One bus for this program: a subscription of one call is there for the next.
_BUS = None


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
    Execute the event_bus block.
    Accepts keyword args matching the block's inputs/params.
    Returns the standardized block result payload.
    """
    global _BUS
    if _BUS is None:
        _BUS = get_block("event_bus")()
    instance = _BUS

    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}

    envelope = _run_async(instance.execute(input_data, params))
    if envelope.get("status") == "error":
        inner = envelope.get("result", {})
        message = inner.get("error") if isinstance(inner, dict) else str(inner)
        raise RuntimeError(message or "event_bus block failed")

    return envelope.get("result", envelope)
