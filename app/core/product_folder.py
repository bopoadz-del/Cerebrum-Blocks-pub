"""A path of a call, and who said it.

What the product says beside the input is its own path. A path that came in the input may be a request's: it is opened only
under a folder the product named, by ``folder`` beside the input, by ``folder`` in the block's config, or by DATA_DIR.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Mapping, Optional


def product_folder(block: Any, beside: Mapping[str, Any]) -> Optional[Path]:
    said = beside.get("folder") or (getattr(block, "config", None) or {}).get("folder")
    if said:
        return Path(str(said)).resolve()
    data = os.environ.get("DATA_DIR")
    return (Path(data) / block.name).resolve() if data else None


def path_of(block: Any, name: str, inside: Dict[str, Any], beside: Mapping[str, Any]) -> Path:
    """The path named ``name``. ValueError when nobody said it, or when it is not the product's to open."""
    if beside.get(name):
        return Path(str(beside[name]))
    asked = inside.get(name)
    if not isinstance(asked, (str, os.PathLike)) or not str(asked).strip():
        raise ValueError(f"{name} is required")
    folder = product_folder(block, beside)
    if folder is None:
        raise ValueError(f"{name} came in the input, and no folder is named that it may be in: say {name} or folder beside the input, or set DATA_DIR")
    path = (folder / asked).resolve()
    if path != folder and folder not in path.parents:
        raise ValueError(f"{name} is outside the folder this block may open")
    return path
