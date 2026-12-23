"""Audit for the Store. The code is the block's own, in block_registry/audit/audit_trail_core; this class only gives it
the Store's way of being called.

It saves to ``config["database"]`` (a database URL or an SQLAlchemy engine), or else to a file in DATA_DIR. The
audit_chain block writes on the same chain.
"""

from __future__ import annotations

import asyncio
import os
from typing import Any

from app.core.universal_base import UniversalBlock
from block_registry.audit.audit_trail_core import ACTIONS, Trail, answer


class TrailBlock(UniversalBlock):
    """What the two audit blocks share: one trail, opened when it is first needed."""

    default_config = {"database": None, "folder": None, "secret": None}
    actions = ACTIONS
    first_action = "log"
    _trail: Trail | None = None

    def trail(self) -> Trail:
        if self._trail is None:
            database = self.config.get("database")
            if database is None:
                database = "sqlite:///" + os.path.join(os.getenv("DATA_DIR", "./data"), "audit.db")
            self._trail = Trail(database, self.config.get("folder"), self.config.get("secret"))
        return self._trail

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        params = params or {}
        data = {} if input_data is None else input_data
        named = params.get("action") or (data.get("action") if isinstance(data, dict) else None)
        return await asyncio.to_thread(answer, self.trail, named or self.first_action, data, params, self.actions)


class AuditBlock(TrailBlock):
    name = "audit"
    version = "2.0.0"
    requires = []
    layer = 1  # Security layer
    tags = ["security", "compliance", "audit", "enterprise"]
    description = (
        "Who did what and when, for each customer, saved in a database on a hash chain. An entry without who, what "
        "and when is refused; verify_chain names every entry changed, removed, inserted or cut off."
    )
    ui_schema = {
        "input": {"type": "json", "accept": None, "placeholder": "JSON payload for the selected action", "multiline": True},
        "output": {"type": "json", "fields": [{"name": "events", "type": "json", "label": "Audit Events"}]},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS), "default": "log"}],
        "quick_actions": [],
    }
