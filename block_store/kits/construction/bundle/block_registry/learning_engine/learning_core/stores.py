"""Where a learning engine keeps what it learned. It is handed one of these and never finds one itself.

A store has ``load() -> dict`` and ``save(state)``. Two more names make it safe and honest:

``exclusive()``  a context manager that lets one caller at a time in, whoever the callers are. The engine reads, changes
                 and writes inside it, so two engines on one file lose nothing. A store without it is safe for one
                 engine only.
``durable``      False when what is saved is gone with the process. The engine then never says that it saved. A store
                 that does not say is taken as durable.
"""

from __future__ import annotations

import copy
import json
import os
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

#: How long a caller waits for another one on the same file before it is told so, in seconds.
WAIT = 30.0


def _nothing_yet() -> dict[str, Any]:
    return {"formulas": {}, "history": []}


class MemoryLearningStore:
    """Kept in the process and gone with it."""

    durable = False

    def __init__(self, initial: dict[str, Any] | None = None) -> None:
        self._state: dict[str, Any] = initial if initial is not None else _nothing_yet()
        self._lock = threading.RLock()

    def exclusive(self) -> Any:
        return self._lock

    def load(self) -> dict[str, Any]:
        return copy.deepcopy(self._state)

    def save(self, state: dict[str, Any]) -> None:
        self._state = copy.deepcopy(state)


class _Turn:
    """Whose turn it is on one file: in this process by a lock, among processes by a lock on the file beside it."""

    def __init__(self) -> None:
        self.lock, self.depth, self.handle = threading.RLock(), 0, None


_TURNS: dict[str, _Turn] = {}
_TURNS_LOCK = threading.Lock()


def _take(handle: Any) -> None:
    """Lock the open file for this process. OSError while another one has it."""
    if os.name == "nt":
        import msvcrt

        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)


def _again(work: Any, until: float) -> Any:
    """``work()``, tried again while somebody else has the file."""
    while True:
        try:
            return work()
        except OSError:
            if time.monotonic() >= until:
                raise
            time.sleep(0.01)


class FileLearningStore:
    """A JSON file the caller names; what is saved is as lasting as the disk it is on."""

    durable = True

    def __init__(self, path: str) -> None:
        if not isinstance(path, (str, os.PathLike)) or not str(path).strip():
            raise ValueError("FileLearningStore requires a path the caller named")
        self.path = str(path)

    @contextmanager
    def exclusive(self) -> Iterator[None]:
        """This caller alone, until it is done; the same thread may ask again inside. TimeoutError after ``WAIT``."""
        name = os.path.normcase(os.path.realpath(self.path))
        with _TURNS_LOCK:
            turn = _TURNS.setdefault(name, _Turn())
        until = time.monotonic() + WAIT
        if not turn.lock.acquire(timeout=WAIT):
            raise TimeoutError("somebody else is still working on the learning file")
        try:
            if turn.depth == 0:
                beside = Path(f"{name}.lock")
                beside.parent.mkdir(parents=True, exist_ok=True)
                turn.handle = open(beside, "a+b")
                try:
                    _again(lambda: _take(turn.handle), until)
                except OSError:
                    turn.handle.close()
                    raise TimeoutError("another process is still working on the learning file") from None
            turn.depth += 1
            try:
                yield
            finally:
                turn.depth -= 1
                if turn.depth == 0:
                    if os.name == "nt":
                        import msvcrt

                        turn.handle.seek(0)
                        msvcrt.locking(turn.handle.fileno(), msvcrt.LK_UNLCK, 1)
                    turn.handle.close()  # which gives the lock back where it is not Windows
        finally:
            turn.lock.release()

    def load(self) -> dict[str, Any]:
        target = Path(self.path)
        if not target.exists():
            return _nothing_yet()
        # A file that is there and cannot be read is no empty history: answering
        # "nothing yet" would let the next save write over all that was learned.
        return json.loads(target.read_text(encoding="utf-8"))

    def save(self, state: dict[str, Any]) -> None:
        target = Path(self.path)
        target.parent.mkdir(parents=True, exist_ok=True)
        # Written beside and moved into place, so a stop half way leaves the old file whole.
        beside = target.with_name(f"{target.name}.{os.getpid()}-{threading.get_ident()}.tmp")
        try:
            with open(beside, "w", encoding="utf-8") as out:
                json.dump(state, out, indent=2)
                out.flush()
                os.fsync(out.fileno())
            # Windows refuses the move while somebody reads the old file
            _again(lambda: os.replace(beside, target), time.monotonic() + 2.0)
        finally:
            beside.unlink(missing_ok=True)
