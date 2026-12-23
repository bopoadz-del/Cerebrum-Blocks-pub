"""What has come in, on disk: each delivery counts once, also after a restart, and the 24-hour window is known."""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

#: The service delivers again for days, not for months.
KEEP_S = 60 * 24 * 3600
_TABLES = (
    "CREATE TABLE IF NOT EXISTS seen (number TEXT, id TEXT, what TEXT, at TEXT, came INTEGER, PRIMARY KEY (number, id, what))",
    "CREATE INDEX IF NOT EXISTS seen_came ON seen (came)",
    "CREATE TABLE IF NOT EXISTS last_in (number TEXT, contact TEXT, at REAL, PRIMARY KEY (number, contact))",
)


class Seen:
    """No text of a message is kept: ids, times and the number that wrote."""

    def __init__(self, file: str | Path) -> None:
        Path(file).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(file), timeout=30, isolation_level=None, check_same_thread=False)
        for table in _TABLES:
            self._db.execute(table)

    @contextmanager
    def all_or_nothing(self) -> Iterator[None]:
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")
            try:
                yield
            except BaseException:
                self._db.execute("ROLLBACK")
                raise
            self._db.execute("COMMIT")

    def first_time(self, number: str, record_id: str, what: str, at: str, now: float) -> bool:
        added = self._db.execute("INSERT OR IGNORE INTO seen VALUES (?, ?, ?, ?, ?)", (number, record_id, what, at, int(now)))
        return added.rowcount == 1

    def forget_old(self, now: float) -> None:
        self._db.execute("DELETE FROM seen WHERE came < ?", (int(now) - KEEP_S,))

    def wrote(self, number: str, contact: str, at: float) -> None:
        self._db.execute("INSERT INTO last_in VALUES (?, ?, ?) ON CONFLICT (number, contact) DO UPDATE SET at = max(at, excluded.at)",
                         (number, contact, at))

    def last_wrote(self, number: str, contact: str) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT at FROM last_in WHERE number = ? AND contact = ?", (number, contact)).fetchone()
        return row[0] if row else None

    def statuses(self, number: str, message_id: str) -> list[tuple[str, str]]:
        with self._lock:
            return self._db.execute("SELECT what, at FROM seen WHERE number = ? AND id = ? AND what != 'message' ORDER BY at, rowid",
                                    (number, message_id)).fetchall()

    def close(self) -> None:
        with self._lock:
            self._db.close()
