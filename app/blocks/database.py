"""Database block of the Store. Its code is in block_registry/database/kdatabase, which a product copies whole."""

import asyncio
import os
import threading
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.database.kdatabase import (
    ACTIONS,
    Database,
    DatabaseError,
    Refused,
    act,
)
from block_registry.database.kdatabase.actions import check


def _default_sqlite_path() -> str:
    """Resolve the SQLite path: prefer DATA_DIR (the Render-mounted disk),
    fall back to ./data so local dev keeps working."""
    return os.path.join(os.getenv("DATA_DIR", "./data"), "cerebrum.db")


class DatabaseBlock(UniversalBlock):
    """Tables in a SQLite file or PostgreSQL: make, save, read, change, remove, count and add up."""
    name = "database"
    version = "2.0.0"
    requires: ClassVar = ["config"]
    layer = 0  # Infrastructure layer
    tags: ClassVar = ["infrastructure", "database", "storage"]
    default_config: ClassVar = {
        "connection_string": None,  # a file or an address; without one, cerebrum.db in DATA_DIR
    }

    ui_schema: ClassVar = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'rows', 'type': 'json', 'label': 'Rows'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': list(ACTIONS)}],
        'quick_actions': [],
    }

    def __init__(self, hal_block=None, config: dict[str, Any] | None = None):
        super().__init__(hal_block, config)
        self.connection_string = self.config.get("connection_string") or f"sqlite:///{_default_sqlite_path()}"
        self.backend = "postgresql" if str(self.connection_string).startswith("postgres") else "sqlite"
        self._connection: Database | None = None  # opened at the first use
        self._opening = threading.Lock()

    def _database(self) -> Database:
        with self._opening:
            if self._connection is None:
                wanted = self.config.get("backend") or self.backend
                if wanted != self.backend:
                    raise Refused(f"backend is {wanted!r}, and connection_string is a {self.backend} one")
                self._connection = Database(self.connection_string)
            return self._connection

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        action = (params or {}).get("action") or (input_data.get("action") if isinstance(input_data, dict) else None)
        try:
            check(action, input_data)
            return await asyncio.to_thread(lambda: act(self._database(), action, input_data))
        except (Refused, DatabaseError) as error:
            return {"status": "error", "error": str(error)}

    def health(self) -> dict:
        return {"name": self.name, "version": self.version, "backend": self.backend, "connected": self._connection is not None}
