#!/usr/bin/env python3
"""
Adapter for Cerebrum block: connector_sheet_write
Wraps app.blocks.connector_sheet_write.ConnectorSheetWriteBlock into a synchronous run() function.
"""

import asyncio
from app.blocks.connector_sheet_write import ConnectorSheetWriteBlock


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
    Execute the connector_sheet_write block.
    Accepts keyword args matching the block's inputs/params, and the product's own
    functions ``transport(provider, request)`` and ``consent(destination, input)``.
    The transport confirms a write with ``{"ok": True}`` or ``{"updatedCells": <all of them>}``.
    Returns the standardized block result payload.
    """
    config = {k: kwargs.pop(k) for k in ("provider", "target_allowlist") if k in kwargs}
    transport, consent = kwargs.pop("transport", None), kwargs.pop("consent", None)
    instance = ConnectorSheetWriteBlock(config=config)
    if callable(transport):
        instance.wire_transport(transport)
    if callable(consent):
        instance.wire_consent_hook(consent)

    input_data = kwargs.get("input", kwargs)
    params = {k: v for k, v in kwargs.items() if k != "input"}

    envelope = _run_async(instance.execute(input_data, params))
    inner = envelope.get("result", {})
    # a refusal with its reason is this block's answer and is handed back; only an error is raised
    told = isinstance(inner, dict) and inner.get("status") in ("refused", "failed")
    if envelope.get("status") == "error" and not told:
        message = inner.get("error") if isinstance(inner, dict) else str(inner)
        raise RuntimeError(message or "connector_sheet_write block failed")

    return envelope.get("result", envelope)
