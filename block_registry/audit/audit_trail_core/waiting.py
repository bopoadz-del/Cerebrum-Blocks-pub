"""The last resort: when the database does not take an entry it waits in a file, one for each customer, on a chain of the
file's own. It goes into the database with the next entry the database takes."""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from .chain import START, Walk
from .entry import FIELDS, ID_LENGTH, Hasher


@contextmanager
def _locked(path: Path) -> Iterator[None]:
    """One writer at a time, in this process or another."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a+b") as fh:
        if os.name == "nt":
            import msvcrt

            while True:
                fh.seek(0)
                try:
                    msvcrt.locking(fh.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    time.sleep(0.01)
            try:
                yield
            finally:
                fh.seek(0)
                msvcrt.locking(fh.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(fh, fcntl.LOCK_EX)
            yield  # closing the file gives the lock back


class Waiting:
    """One customer's waiting entries, and the two files they are in: the entries, and where they end."""

    def __init__(self, folder: Path, tenant_id: str, hasher: Hasher) -> None:
        # a hash, for a customer's id may hold what no file name may
        name = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:32]
        self.tenant_id, self.hasher = tenant_id, hasher
        self.lines, self.end = folder / f"{name}.jsonl", folder / f"{name}.end"
        self.lock = folder / f"{name}.lock"

    def any(self) -> bool:
        return self.lines.exists() or self.end.exists()

    def add(self, entry: dict[str, Any]) -> None:
        with _locked(self.lock):
            end = self._end() or {"last_number": 0, "last_hash": START}
            entry = {**entry, "waited": 1, "number": end["last_number"] + 1, "previous_hash": end["last_hash"]}
            entry["hash"] = self.hasher.of_entry(entry)
            torn = self.lines.exists() and self.lines.stat().st_size and not self.lines.read_bytes().endswith(b"\n")
            with open(self.lines, "ab") as fh:
                fh.write((b"\n" if torn else b"") + json.dumps(entry, sort_keys=True).encode("utf-8") + b"\n")
                fh.flush()
                os.fsync(fh.fileno())
            self._keep_end(entry["number"], entry["hash"])

    @contextmanager
    def taken(self) -> Iterator[tuple[list[dict[str, Any]], dict[str, Any] | None]]:
        """The entries to put in the database, and what is wrong with the file, if anything. The files go when that has
        worked. A damaged one is kept beside them under another name: what was changed in it is named and not taken."""
        with _locked(self.lock):
            rows, unread = self._read()
            walk, end = Walk(self.hasher), self._end()
            walk.add(rows)
            last = rows[-1] if rows else None
            known = end or {"last_number": 0, "last_hash": START}
            if last and last["previous_hash"] == known["last_hash"] and last["number"] == known["last_number"] + 1:
                # the computer stopped between the line and the note of where the file ends
                end = {"last_number": last["number"], "last_hash": last["hash"],
                       "seal": self.hasher.of_end(self.tenant_id, last["number"], last["hash"])}
            walk.close(self.tenant_id, end)
            for number in unread:
                walk.fault(None, None, f"line {number} is no entry of this customer")
            kept = self.lines.with_name(f"{self.lines.stem}.damaged-{time.time_ns()}")
            damage = {"found": [f["error"] for f in walk.faults], "kept_as": kept.name if self.lines.exists() else None}
            yield [row for row in rows if self.hasher.of_entry(row) == row["hash"]], damage if walk.faults else None
            if walk.faults and self.lines.exists():
                os.replace(self.lines, kept)
            self.lines.unlink(missing_ok=True)
            self.end.unlink(missing_ok=True)

    def _is_an_entry(self, row: Any) -> bool:
        if not isinstance(row, dict) or not {*FIELDS, "hash", "number"} <= set(row):
            return False
        may_be_none = ("resource_type", "resource_id", "project_id")
        words = [row[name] for name in (*FIELDS, "hash") if name not in ("details", "waited", *(n for n in may_be_none if row[n] is None))]
        return (row["tenant_id"] == self.tenant_id and type(row["number"]) is int and row["waited"] == 1
                and isinstance(row["details"], str) and all(isinstance(word, str) and len(word) <= ID_LENGTH for word in words))

    def _read(self) -> tuple[list[dict[str, Any]], list[int]]:
        rows, unread = [], []
        said = self.lines.read_bytes().split(b"\n") if self.lines.exists() else []
        for number, line in enumerate(said, 1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except ValueError:
                row = None
            if self._is_an_entry(row):
                rows.append(row)
            else:
                unread.append(number)
        return rows, unread

    def _end(self) -> dict[str, Any] | None:
        try:
            end = json.loads(self.end.read_text("utf-8"))
            return {"last_number": int(end["last_number"]), "last_hash": str(end["last_hash"]), "seal": str(end["seal"])}
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError):
            return {"last_number": 0, "last_hash": START, "seal": "unreadable"}

    def _keep_end(self, number: int, last_hash: str) -> None:
        end = {"last_number": number, "last_hash": last_hash, "seal": self.hasher.of_end(self.tenant_id, number, last_hash)}
        new = self.end.with_suffix(".new")
        new.write_text(json.dumps(end), encoding="utf-8")
        os.replace(new, self.end)
