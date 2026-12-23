"""The code of the blocks that this one needs, from their own folders beside it."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path
from typing import Any

_BLOCK = Path(__file__).resolve().parents[1]
#: "block_registry." in the Store, where the blocks are one package; "" where a product keeps their folders.
_INSIDE = __name__.partition("bim.ifcmodels")[0] if "bim.ifcmodels" in __name__ else ""


def code_of(block: str, package: str) -> Any:
    """The package of another block. ImportError, with what to do, when its folder is not there or a package it needs is not."""
    if _INSIDE:
        return importlib.import_module(f"{_INSIDE}{block}.{package}")
    # beside this block's folder; or in block_registry/ under it, which is how the Store's image is laid out
    for folder in (_BLOCK.parent / block, _BLOCK / "block_registry" / block):
        if (folder / package).is_dir():
            if str(folder) not in sys.path:
                sys.path.insert(0, str(folder))
            return importlib.import_module(package)
    raise ImportError(f"bim runs on the {block} block's code: put that block's folder at {_BLOCK.parent / block}")
