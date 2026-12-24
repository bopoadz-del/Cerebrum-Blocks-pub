"""Which file a block reads: one, and never another than the product named.

A file can be named by several names (file_path, path, url) and in two places. What stands beside the input is the product's.
Where it names one, a request that names another is refused, by whichever name, and nothing else of the request is read as a
source. Where the product names a folder (``files_dir`` beside the input), only files in it are opened.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from app.core.one_call import NotOneCall, alike

FILES = ("file_path", "path", "url")


def one_source(inside: Any, beside: Mapping | None, names: Sequence[str] = FILES) -> Any:
    """The input to read: as the request gave it, or only what the product named."""
    beside = beside or {}
    ours = {name: beside[name] for name in names if beside.get(name)}
    source = inside
    if ours:
        if isinstance(inside, Mapping):
            theirs = {name: inside[name] for name in names if inside.get(name)}
        else:
            theirs = {"the input": inside} if inside else {}
        for name, value in theirs.items():
            if not any(alike(value, mine) for mine in ours.values()):
                raise NotOneCall(f"{next(iter(ours))} is said beside the input and {name} names another; which file is read is not the request's to change")
        source = {**inside, **ours} if isinstance(inside, Mapping) and theirs else ours
    folder = beside.get("files_dir")
    if folder:
        named = [source] if isinstance(source, str) else [source.get(n) for n in ("file_path", "path")] if isinstance(source, Mapping) else []
        for path in named:
            if path and not _inside(str(path), str(folder)):
                raise NotOneCall("the file is not in the folder the product names (files_dir)")
    return source


def _inside(path: str, folder: str) -> bool:
    root, full = os.path.normcase(os.path.realpath(folder)), os.path.normcase(os.path.realpath(path))
    return full.startswith(root.rstrip(os.sep) + os.sep)
