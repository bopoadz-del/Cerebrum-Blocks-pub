"""WhatsApp block of the Store. Its code is in block_registry/whatsapp_webhook/kwhatsapp, which a product copies whole."""

import asyncio
import os
import threading
from dataclasses import replace
from pathlib import Path
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.whatsapp_webhook.kwhatsapp import (
    ACTIONS,
    SETTINGS,
    Refused,
    Settings,
    WhatsApp,
    act,
    gather,
)


class WhatsappWebhookBlock(UniversalBlock):
    """One WhatsApp number: the set-up check, signed deliveries as plain records, texts and templates."""

    name = "whatsapp_webhook"
    version = "2.0.0"
    description = "WhatsApp Cloud API: signed deliveries taken apart into plain records, each marked as seen once the product says it has saved it, and texts and templates sent."
    layer = 5
    tags: ClassVar = ["whatsapp", "webhook", "messaging"]
    requires: ClassVar = []
    server_words: ClassVar = ()  # a word it does not know is refused, the server's too
    default_config: ClassVar = {}  # the settings of kwhatsapp by name, and "file"; without them, the environment's

    ui_schema: ClassVar = {
        "input": {"type": "json", "placeholder": '{"action": "window", "to": "+15550100"}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS)}],
    }

    def __init__(self, hal_block=None, config: dict[str, Any] | None = None, *, client: Any = None):
        super().__init__(hal_block=hal_block, config=config)
        self._client = client
        self._whatsapp: WhatsApp | None = None  # opened at the first use
        self._opening = threading.Lock()

    def _open(self) -> WhatsApp:
        with self._opening:
            if self._whatsapp is None:
                settings = replace(Settings.from_env(), **{k: str(self.config[k]) for k in SETTINGS if self.config.get(k)})
                file = self.config.get("file") or os.getenv("WHATSAPP_FILE") or Path(os.getenv("DATA_DIR") or "./data") / "whatsapp.db"
                self._whatsapp = WhatsApp(file, settings, self._client)
            return self._whatsapp

    async def process(self, input_data, params=None):
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            action, given = gather(input_data, params)
        except Refused as error:
            out = {"status": error.status, "reason": str(error), "sent": error.sent}
        else:
            out = await asyncio.to_thread(act, self._open, action, given)
        status, reason = out.pop("status"), out.pop("reason", None)
        done = status == "ok"
        return {"block_id": self.name, "status": status, "result": out if done else None, "error": reason, "detail": None if done else out}

    async def execute(self, input_data, params=None):
        return await self.process(input_data, params)
