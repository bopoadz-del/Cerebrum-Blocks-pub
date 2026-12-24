"""Which blocks are failing now, kept so that the next call knows it.

A block that calls other blocks opens a circuit after so many failures in a row. The state is held only while it is read
or written, never while the called block works: a slow target would otherwise hold up every other call.
"""

from __future__ import annotations

import time
from typing import Any, Dict

from app.core.kept import kept


class Circuits:
    keeps = ("state",)

    def __init__(self, owner: str, config: Any = None):
        self.name = owner
        self.config = config
        self.state: Dict[str, Dict[str, float]] = {}
        self.in_a_file = False

    async def all(self) -> Dict[str, Dict[str, float]]:
        async with kept(self) as in_a_file:
            self.in_a_file = bool(in_a_file)
            return {name: dict(one) for name, one in self.state.items()}

    async def of(self, name: str) -> Dict[str, float]:
        return (await self.all()).get(name, {"failures": 0, "open_until": 0})

    async def failed(self, name: str, threshold: float, seconds: float) -> int:
        async with kept(self):
            one = self.state.setdefault(name, {"failures": 0, "open_until": 0})
            one["failures"] += 1
            if one["failures"] >= threshold:
                one["open_until"] = time.time() + seconds
            return int(one["failures"])

    async def closed(self, name: str) -> None:
        async with kept(self):
            self.state.pop(name, None)
