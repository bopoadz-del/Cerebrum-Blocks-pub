#!/usr/bin/env python3
"""Adapter for Cerebrum block: program_engine.

The engine is the byte-identical mirror of the Factory's program kernel at
``app.blocks.program_engine``. This shim exposes the block as a synchronous
``run()``; track content always arrives in the caller's track.v1 document,
never here.
"""

import asyncio

from app.blocks.program_engine.block import ProgramEngineBlock


def _run_async(coro):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    import concurrent.futures
    with concurrent.futures.ThreadPoolExecutor() as pool:
        return pool.submit(asyncio.run, coro).result()


def run(**kwargs):
    """Execute one program-engine operation.

    ``input`` is ``{"operation": name, ...args}``. Returns
    ``{"status": "success"|"error", "result": ...}``; on an error ``result``
    is the reason.
    """
    input_data = kwargs.get("input", kwargs)
    if not isinstance(input_data, dict):
        return {"status": "error", "result": "input must be an object with 'operation'"}
    params = {k: v for k, v in kwargs.items() if k != "input"}
    envelope = _run_async(ProgramEngineBlock().execute(input_data, params))
    inner = envelope.get("result") or {}
    if envelope.get("status") == "error":
        return {"status": "error", "result": str(inner.get("error") or "program_engine failed")}
    return inner
