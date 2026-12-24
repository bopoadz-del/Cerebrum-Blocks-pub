#!/usr/bin/env python3
"""One Primavera .xer file as tables of activities, milestones, resources and WBS, with its critical path.

The code is the primavera block's, in ``kprimavera/``: a product takes both folders, ``primavera`` and
``primavera_parser``, and keeps them side by side.

    from block import run

    run(input={"file_path": "plan.xer"})["critical_path"]
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
#: Beside this block's folder; or in block_registry/ under it, which is how the Store's image is laid out.
for _primavera in (_HERE.parent / "primavera", _HERE / "block_registry" / "primavera"):
    if (_primavera / "kprimavera").is_dir():
        if str(_primavera) not in sys.path:
            sys.path.insert(0, str(_primavera))
        break

try:
    from kprimavera.parser import answer
except ModuleNotFoundError as exc:
    if exc.name != "kprimavera":
        raise
    raise ModuleNotFoundError(f"primavera_parser runs on the primavera block's code: put the primavera block's folder at {_HERE.parent / 'primavera'}",
                              name=exc.name) from exc

__all__ = ["answer", "run"]


def _bytes(path: str) -> bytes:
    """The file's bytes; decrypted where the Store's own files are kept encrypted."""
    try:
        from app.core.file_crypto import read_document
    except ImportError:  # outside the Store a file is read as it is
        return Path(path).read_bytes()
    return read_document(path)


def run(**kwargs: Any) -> dict[str, Any]:
    """The schedule in a file: its path in ``input`` or as ``file_path``. What stands beside ``input`` is the product's word,
    and where the two differ the call is refused. A refusal is raised with its reason."""
    out = answer(kwargs.pop("input", None), kwargs, read=_bytes)
    if out["status"] == "error":
        raise RuntimeError(out["error"])
    return out
