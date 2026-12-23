"""Storage backends a learning_engine is HANDED, never ones it finds.

KERNEL_DEFAULTS 1.5 applied to learning state: the block does not choose
a file path and does not read ``DATA_DIR`` / ``LEARNING_ENGINE_STORAGE``.
The platform (or a test) constructs a backend and puts it on the block's
config as ``storage_backend``.

Two backends ship here so a caller has something to inject. Neither is
imported by the block as a default path — the block's fallback is an
in-process dict it constructs itself, the same shape as CacheManager's
memory rung.
"""

from __future__ import annotations

import json
import os
import threading
from pathlib import Path
from typing import Any, Dict

# Duck-typed contract the block calls: ``load() -> dict`` and
# ``save(state) -> None``. A Protocol with ``...`` bodies is a hollow
# function under scripts/audit_stubs.py, so the contract is this
# comment plus the two real backends below — not an unimplemented
# interface class.


class MemoryLearningStore:
    """In-process dict. Lost on restart. Visible as the fallback rung."""

    def __init__(self, initial: Dict[str, Any] | None = None) -> None:
        self._state: Dict[str, Any] = initial if initial is not None else {
            "formulas": {},
            "history": [],
        }

    def load(self) -> Dict[str, Any]:
        return self._state

    def save(self, state: Dict[str, Any]) -> None:
        self._state = state


class FileLearningStore:
    """A file the *caller* named. The block never picks this path.

    Durability is a property of the path the platform handed over (a
    mounted disk, a tmp dir in a test), not of anything inside the
    block. That is the same guarantee the previous DATA_DIR default
    was trying to make, without the block reaching for the environment.
    """

    def __init__(self, path: str) -> None:
        if not path or not str(path).strip():
            raise ValueError("FileLearningStore requires a path the caller named")
        self.path = str(path)

    def load(self) -> Dict[str, Any]:
        target = Path(self.path)
        if not target.is_file():
            return {"formulas": {}, "history": []}
        # A file that is there and cannot be read is no empty history: answering
        # "nothing yet" would let the next save write over all that was learned.
        payload = json.loads(target.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"{target.name} holds no learning state")
        return payload

    def save(self, state: Dict[str, Any]) -> None:
        target = Path(self.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Written beside and moved into place, so a stop half way leaves the old file whole.
        beside = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.tmp")
        beside.write_text(json.dumps(state, indent=2), encoding="utf-8")
        os.replace(beside, target)
