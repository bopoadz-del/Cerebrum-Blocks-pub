#!/usr/bin/env python3
"""Google Drive, read only, as a part of another product: list, search, walk a folder tree, download.

The whole code is in ``kgdrive/`` beside this file; it needs httpx, and cryptography for a service account.

    run(operation="list", folder_id="root")["files"]
    run(operation="walk", folder_id="<id>")["problems"]           # folders that could not be read, with the reason
    run(operation="download", file_id="<id>")["content_base64"]
    await DriveReader().save("<id>", "plans/a.pdf")               # a file of any size, for the product's own code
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

from kgdrive import DriveError, DriveReader

__all__ = ["DriveError", "DriveReader", "run"]


def run(**kwargs: Any) -> dict[str, Any]:
    """One call: ``operation`` auth, list, walk or download, with the settings on the card. Also from inside a running loop.
    What stands beside ``input`` is the product's word:
    where a request's input says otherwise the call is refused."""
    asked = DriveReader().process(kwargs.pop("input", None), kwargs)
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(asked)
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(asyncio.run, asked).result()
