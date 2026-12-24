"""A file a request names, looked for only under the folder the product names.

The folder is LOCAL_DRIVE_ROOT, else DATA_DIR, else ./data: the same one local_drive keeps to. A request names a file in
it, by its path from there or by its whole path. Anything else is refused, a link that leads out of it included.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any


class OutsideTheFolder(ValueError):
    """The path is not under the product's folder."""


def files_root() -> Path:
    return Path(os.path.realpath(os.getenv("LOCAL_DRIVE_ROOT") or os.getenv("DATA_DIR") or "./data"))


def in_the_folder(requested: Any) -> Path:
    if not isinstance(requested, (str, Path)) or not str(requested).strip() or "\x00" in str(requested):
        raise OutsideTheFolder("a file path is a non-empty text")
    root = files_root()
    found = Path(os.path.realpath(root / str(requested)))
    if found != root and root not in found.parents:
        raise OutsideTheFolder("the file is outside the folder this product opens to requests (LOCAL_DRIVE_ROOT or DATA_DIR)")
    return found
