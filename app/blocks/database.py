"""Database block of the Store. Its code is in block_registry/database/kdatabase, which a product copies whole."""

import asyncio
import os
import threading
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.database.kdatabase import ACTIONS, Database, Refused
from block_registry.database.kdatabase.actions import answer
from block_registry.database.kdatabase.opening import SETTING


def _set_in_the_environment() -> str:
    """DATABASE_URL, as run() reads it; only without one, cerebrum.db in DATA_DIR (the Render-mounted disk), else in ./data."""
    return os.getenv(SETTING, "").strip() or f"sqlite:///{os.path.join(os.getenv('DATA_DIR', './data'), 'cerebrum.db')}"


class DatabaseBlock(UniversalBlock):
    """Tables in a SQLite file or PostgreSQL: make, save, read, change, remove, count and add up."""
    name = "database"
    version = "2.0.0"
    server_words: ClassVar = ()  # a word it does not know is refused, the server's too
    requires: ClassVar = ["config"]
    layer = 0  # Infrastructure layer
    tags: ClassVar = ["infrastructure", "database", "storage"]
    default_config: ClassVar = {
        "connection_string": None,  # a file or an address; without one, DATABASE_URL, else cerebrum.db in DATA_DIR
    }

    ui_schema: ClassVar = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'rows', 'type': 'json', 'label': 'Rows'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': list(ACTIONS)}],
        'quick_actions': [],
    }

    def __init__(self, hal_block=None, config: dict[str, Any] | None = None):
        super().__init__(hal_block, config)
        self.connection_string = self.config.get("connection_string") or _set_in_the_environment()
        self.backend = "postgresql" if str(self.connection_string).startswith("postgres") else "sqlite"
        self._connection: Database | None = None  # opened at the first use
        self._opening = threading.Lock()

    def _database(self) -> Database:
        with self._opening:
            if self._connection is None:
                unknown = sorted(str(k) for k in self.config if k not in ("connection_string", "backend"))
                if unknown:
                    raise Refused(f"the config takes connection_string and backend, not {', '.join(unknown)}")
                wanted = self.config.get("backend") or self.backend
                if wanted != self.backend:
                    raise Refused(f"backend is {wanted!r}, and connection_string is a {self.backend} one")
                self._connection = Database(self.connection_string)
            return self._connection

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        return await asyncio.to_thread(answer, self._database, input_data, params)

    def health(self) -> dict:
        return {"name": self.name, "version": self.version, "backend": self.backend, "connected": self._connection is not None}
