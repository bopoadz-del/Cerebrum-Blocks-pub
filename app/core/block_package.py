"""A block that carries its whole code.

Most blocks are a card and an adapter to code elsewhere in the Store. A block
whose card names a ``package`` keeps all of its code in that one folder beside
the card, so whoever copies the block has everything it runs. Each file of the
folder is under the block's signature, and one added, changed or taken away
breaks it.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

#: The card's field: the name of the folder, beside ``block.json``.
PACKAGE = "package"
#: What a run or a checkout leaves behind; never part of a block.
_LEFT_BEHIND = ("__pycache__", ".git")


class PackageError(ValueError):
    """The card names a package that cannot be signed or carried."""


def package_files(block_path: Path, manifest: dict[str, Any]) -> list[str]:
    """Every file of the block's package as a path from the block's folder, in
    order; none for a card that names no package."""
    if PACKAGE not in manifest:
        return []
    name = manifest[PACKAGE]
    if not isinstance(name, str) or not name.isidentifier():
        raise PackageError(f"package must be the name of a folder beside the card, not {name!r}")
    folder = Path(block_path) / name
    if folder.is_symlink() or not folder.is_dir():
        raise PackageError(f"the card names package {name!r} and the block has no such folder")
    found = []
    for path in folder.rglob("*"):
        inside = path.relative_to(block_path)
        if any(part in _LEFT_BEHIND for part in inside.parts) or path.suffix in (".pyc", ".pyo"):
            continue
        if path.is_symlink():
            raise PackageError(f"{inside.as_posix()} is a link; a package holds its own files only")
        if path.is_file():
            found.append(inside.as_posix())
    if not found:
        raise PackageError(f"package {name!r} holds no files")
    return sorted(found)
