#!/usr/bin/env python3
"""
Adapter for Cerebrum block: prediction_accuracy_tracker
"""

import asyncio

from app.blocks.prediction_accuracy_tracker import PredictionAccuracyTrackerBlock


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """Execute the prediction_accuracy_tracker block."""
    instance = PredictionAccuracyTrackerBlock()
    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}
    envelope = _run_async(instance.execute(input_data, params))
    if envelope.get("status") in ("error", "refused"):
        inner = envelope.get("result") if isinstance(envelope.get("result"), dict) else {}
        why = envelope.get("error") or inner.get("error") or "prediction_accuracy_tracker block failed"
        detail = envelope.get("detail") or inner.get("detail")
        raise RuntimeError(f"{why} {detail}" if detail else why)
    return envelope.get("result", envelope)
