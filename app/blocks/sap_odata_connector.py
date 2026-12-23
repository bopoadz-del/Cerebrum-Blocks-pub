"""SAP OData block of the Store. Its code is in block_registry/sap_odata_connector/kodata, which a product copies whole."""

import asyncio
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.sap_odata_connector.kodata import (
    ACTIONS,
    SETTINGS,
    Refused,
    Sap,
    act,
    gather,
)


class SapOdataConnectorBlock(UniversalBlock):
    """Reads GL accounts, purchase order headers and any other entity set from SAP. It never writes."""

    name = "sap_odata_connector"
    version = "2.0.0"
    description = "Reads GL accounts, purchase order headers and any other entity set from SAP over OData 2 or 4, page after page. It never writes."
    layer = 2
    tags: ClassVar = ["connector", "sap", "odata", "erp", "finance"]
    requires: ClassVar = []
    takes: ClassVar = ("action", *dict.fromkeys(name for names in ACTIONS.values() for name in names))
    server_words: ClassVar = ()  # a word it does not know is refused, the server's too
    default_config: ClassVar = {}  # the settings of kodata by name in small letters; without one, the environment's

    ui_schema: ClassVar = {
        "input": {"type": "json", "placeholder": '{"action": "list_gl_accounts", "top": 20}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS)}],
    }

    def __init__(self, hal_block=None, config: dict[str, Any] | None = None, *, client: Any = None):
        super().__init__(hal_block=hal_block, config=config)
        given = Sap().settings | {name: str(self.config[name.lower()]) for name in SETTINGS if self.config.get(name.lower())}
        self._sap = Sap(given, client)

    async def process(self, input_data, params=None):
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        try:
            action, given = gather(input_data, params)
        except Refused as error:
            action, out = None, {"status": error.status, "reason": str(error)}
        else:
            out = await asyncio.to_thread(act, self._sap, action, given)
        status, reason = out.pop("status"), out.pop("reason", None)
        for key in [k for k in out if k.endswith("missing")]:
            out[key] = [name.lower() for name in out[key]]  # as this block's config names them
        done = status == "ok"
        # a missing setting is a refusal here, as it has always been in this block's answers
        return {"block_id": self.name, "status": "refused" if status == "unavailable" else status, "result": out if done else None,
                "error": reason, "detail": None if done else {"action": action, **out}}

    async def execute(self, input_data, params=None):
        return await self.process(input_data, params)
