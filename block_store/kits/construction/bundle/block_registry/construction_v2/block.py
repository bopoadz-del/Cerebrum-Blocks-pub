#!/usr/bin/env python3
"""The construction actions of the Shovel, as a part of another product.

    out = run(action="payment_certificate", contract_value=1000000, work_done_percent=40, retention_percent=5)
    out["payment"]["net_due_this_period"]

The code is the Shovel's own, copied by ``scripts/copy_from_shovel.py`` into ``shovel/`` beside this file; ``shovel/kconstruction/`` is
the door to it. ``run()`` without an action names every action that is offered, and those that are not with what each needs.
"""

from __future__ import annotations

import asyncio
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

_HERE = str(Path(__file__).resolve().parent)
if _HERE not in sys.path:
    sys.path.insert(0, _HERE)

from shovel.kconstruction import NOT_OFFERED, OFFERED, ask  # noqa: E402

__all__ = ["NOT_OFFERED", "OFFERED", "ask", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``input`` is a record that names its ``action`` and its fields; what stands beside it is the program's word.
    An answer that cannot be given has ``status`` "error" and says what is missing."""
    call = ask(kwargs.pop("input", None), kwargs)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(call)
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, call).result()
