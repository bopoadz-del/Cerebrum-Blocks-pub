"""Migration block of the Store. Its code is in block_registry/migration/kmigration, which a product copies whole."""

import asyncio
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.migration.kmigration import (
    ACTIONS,
    Migrations,
    Refused,
    act,
    gather,
)


class MigrationBlock(UniversalBlock):
    """Numbered changes to a SQLite file: a checked copy first, all that wait or none, recorded in the file itself."""

    name = "migration"
    version = "2.0.0"
    description = "Applies numbered SQL or Python steps to a SQLite file: a checked copy before every change, all of them or none, and a record in the file itself."
    requires: ClassVar = []
    server_words: ClassVar = ()  # a word it does not know is refused, the server's too
    layer = 0  # Infrastructure - must initialize early
    tags: ClassVar = ["infra", "database", "devops", "migrations"]
    default_config: ClassVar = {  # where the files are is the operator's to say, never a caller's
        "database": None,  # without both of these, MIGRATION_DATABASE and MIGRATION_STEPS
        "migrations_dir": None,
        "copies_dir": None,
        "migration_table": "schema_migrations",
    }

    ui_schema: ClassVar = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': list(ACTIONS), 'default': 'status'}],
        'quick_actions': [],
    }

    def _open(self) -> Migrations:
        database, steps = self.config.get("database"), self.config.get("migrations_dir")
        if not database and not steps:
            return Migrations.from_env()
        return Migrations(database, steps, self.config.get("copies_dir"), self.config.get("migration_table"))

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            action, given = gather(input_data, params)
        except Refused as error:
            out = {"status": error.status, "error": str(error)}
        else:
            out = await asyncio.to_thread(act, self._open, action, given)
        if out["status"] == "ok":
            return out
        return {**out, "status": "error", "error_kind": "unavailable" if out["status"] == "unavailable" else "input"}
