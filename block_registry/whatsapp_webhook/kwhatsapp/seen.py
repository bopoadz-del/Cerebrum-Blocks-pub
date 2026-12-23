"""What the product has saved, on disk: each record counts once, also after a restart, and the 24-hour window is known."""

from __future__ import annotations

import secrets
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
    # what was given to the product and is not said to be saved yet; contact is empty for a record that is no word of a person
    "CREATE TABLE IF NOT EXISTS given (receipt TEXT, number TEXT, id TEXT, what TEXT, at TEXT, contact TEXT, wrote REAL, came INTEGER)",
    "CREATE INDEX IF NOT EXISTS given_receipt ON given (receipt)",
)
#: One record: its id, "message" or the word of a status, its time, who wrote it ("" for no person), and when, in seconds.
Record = tuple[str, str, str, str, float]


class Seen:
    """No text of a message is kept: ids, times and the number that wrote."""

    def __init__(self, file: str | Path) -> None:
        Path(file).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._db = sqlite3.connect(str(file), timeout=30, isolation_level=None, check_same_thread=False)
        try:
            for table in _TABLES:
                self._db.execute(table)
        except sqlite3.Error:
            self._db.close()
            raise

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

    def is_new(self, number: str, record_id: str, what: str) -> bool:
        return self._db.execute("SELECT 1 FROM seen WHERE number = ? AND id = ? AND what = ?", (number, record_id, what)).fetchone() is None

    def mark(self, number: str, records: list[Record], now: float) -> int:
        """The product has them. Returns how many were not marked before."""
        self._wrote(number, records)
        return sum(self._db.execute("INSERT OR IGNORE INTO seen VALUES (?, ?, ?, ?, ?)", (number, record_id, what, at, int(now))).rowcount
                   for record_id, what, at, _, _ in records)

    def _wrote(self, number: str, records: list[Record]) -> None:
        self._db.executemany("INSERT INTO last_in VALUES (?, ?, ?) ON CONFLICT (number, contact) DO UPDATE SET at = max(at, excluded.at)",
                             [(number, contact, wrote) for _, _, _, contact, wrote in records if contact])

    def hand_out(self, number: str, records: list[Record], now: float) -> str:
        """Kept until the product says that it has them. That a person wrote is known at once, so they can be answered."""
        receipt = secrets.token_hex(16)
        self._wrote(number, records)
        self._db.executemany("INSERT INTO given VALUES (?, ?, ?, ?, ?, ?, ?, ?)", [(receipt, number, *r, int(now)) for r in records])
        return receipt

    def handed_out(self, number: str, receipt: str) -> list[Record]:
        return self._db.execute("SELECT id, what, at, contact, wrote FROM given WHERE number = ? AND receipt = ? ORDER BY rowid", (number, receipt)).fetchall()

    def forget_old(self, now: float) -> None:
        self._db.execute("DELETE FROM seen WHERE came < ?", (int(now) - KEEP_S,))
        self._db.execute("DELETE FROM given WHERE came < ?", (int(now) - KEEP_S,))

    def last_wrote(self, number: str, contact: str) -> float | None:
        with self._lock:
            row = self._db.execute("SELECT at FROM last_in WHERE number = ? AND contact = ?", (number, contact)).fetchone()
        return row[0] if row else None

    def statuses(self, number: str, message_id: str) -> list[tuple[str, str]]:
        with self._lock:
            told = [row for table in ("seen", "given") for row in self._db.execute(
                f"SELECT what, at FROM {table} WHERE number = ? AND id = ? AND what != 'message' ORDER BY rowid", (number, message_id))]
        return sorted(dict.fromkeys(told), key=lambda row: row[1])

    def close(self) -> None:
        with self._lock:
            self._db.close()
