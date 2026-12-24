"""The walk: every entry against its own hash, against the entry before it, and the last against the kept end."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from .entry import Hasher

#: No entry comes before the first.
START = ""


def _numbers(first: int, last: int) -> str:
    return f"entry {first} was removed" if first == last else f"entries {first} to {last} were removed"


class Walk:
    """Walks one customer's entries in the order of their numbers and names what is wrong, entry by entry."""

    def __init__(self, hasher: Hasher) -> None:
        self.hasher = hasher
        self.faults: list[dict[str, Any]] = []
        self.walked: list[tuple[str | None, Any, str]] = []  # id, number, hash
        self._place = {START: -1}  # where each hash stands
        self._inserted: set[int] = set()

    def fault(self, record: Any, number: Any, error: str) -> None:
        self.faults.append({"record": record, "number": number, "error": error})

    def _were_inserted(self, after: int) -> None:
        """Everything after this place was put in: what follows points past it."""
        for place in range(after + 1, len(self.walked)):
            if place not in self._inserted:
                self._inserted.add(place)
                record, number, _ = self.walked[place]
                self.fault(record, number, f"entry {number} was inserted: no entry of the chain follows it (previous_hash linkage broken)")

    def add(self, rows: Iterable[dict[str, Any]]) -> None:
        for row in rows:
            record, number, says = row["id"], row["number"], row["previous_hash"]
            whole = self.hasher.of_entry(row) == row["hash"]
            if not whole:
                self.fault(record, number, f"entry {number}: its content changed after it was recorded (chain_hash mismatch)")
            before, last, follows = self.walked[-1] if self.walked else (None, 0, START)
            if type(number) is not int:
                self.fault(record, None, f"the number of the entry after entry {last} was changed to {str(number)[:40]!r}")
                number = last + 1
            if says == follows:
                if number != last + 1:
                    self.fault(record, number, f"entry {number} follows entry {last}: the numbers were changed")
            elif whole and says in self._place:
                self._were_inserted(self._place[says])
            elif number > last + 1:
                self.fault(None, last + 1, f"{_numbers(last + 1, number - 1)} (previous_hash linkage broken)")
            elif whole and before is not None:
                self.fault(before, last, f"entry {last} was written again, or one between it and entry {number} was removed "
                                         "(previous_hash linkage broken)")
            else:
                self.fault(record, number, f"entry {number} does not follow entry {last} (previous_hash linkage broken)")
            self._place.setdefault(row["hash"], len(self.walked))
            self.walked.append((record, number, row["hash"]))

    def close(self, tenant_id: str, end: dict[str, Any] | None) -> None:
        """The last entry against the end that was kept: this is how a cut-off chain is seen."""
        record, last, follows = self.walked[-1] if self.walked else (None, 0, START)
        if end is None:
            if self.walked:
                self.fault(None, None, "the record of where the chain ends was removed, so entries may be cut off")
            return
        if self.hasher.of_end(tenant_id, end["last_number"], end["last_hash"]) != end["seal"]:
            self.fault(None, None, "the record of where the chain ends was changed, so entries may be cut off")
        if type(end["last_number"]) is not int:
            end = {**end, "last_number": last}  # not a number any more, and the seal has said so
        if end["last_hash"] != follows:
            if self.walked and end["last_hash"] in self._place:
                self._were_inserted(self._place[end["last_hash"]])
            elif last < end["last_number"]:
                self.fault(None, last + 1, f"{_numbers(last + 1, end['last_number'])} from the end")
            else:
                self.fault(record, last, f"entry {last}, the last, was written again")
        elif last != end["last_number"]:
            self.fault(record, last, f"entry {last} is the last and was recorded as entry {end['last_number']}: the numbers were changed")

    def holds(self, number: Any, hash_: str) -> None:
        """An entry's number and hash that somebody kept elsewhere, against what stands here now."""
        place = self._place.get(hash_, -1)
        if place < 0 or self.walked[place][1] != number:
            self.fault(None, number, f"entry {number} is not the one that was recorded under that hash")
