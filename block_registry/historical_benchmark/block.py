#!/usr/bin/env python3
"""
Adapter for Cerebrum block: historical_benchmark
Wraps app.blocks.historical_benchmark into a synchronous run() function.
"""

import asyncio

from app.blocks.historical_benchmark import HistoricalBenchmarkBlock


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
    Execute the historical_benchmark block.
    Accepts keyword args matching the block's inputs/params.
    Returns the standardized block result payload.
    """
    instance = HistoricalBenchmarkBlock()

    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}

    envelope = _run_async(instance.execute(input_data, params))
    if envelope.get("status") == "error":
        inner = envelope.get("result", {})
        message = inner.get("error") if isinstance(inner, dict) else str(inner)
        raise RuntimeError(message or "historical_benchmark block failed")

    return envelope.get("result", envelope)
