"""Procore block: the documents and RFIs of a project, read only.

The whole code is the block's own folder, ``block_registry/procore_cde_client/kprocore``, which is what a product copies.
This class gives it the Store's way of being called. It writes nothing: post_mail and post_rfi refuse and never make up an
id, and a download is not there. It is not a certified live Procore integration.
"""
from __future__ import annotations

from app.core.universal_base import UniversalBlock
from block_registry.procore_cde_client.kprocore import NEEDS, ProcoreReader


class ProcoreCdeClientBlock(ProcoreReader, UniversalBlock):
    """Read-only Procore. Fail closed when the token or base URL is missing."""

    name = "procore_cde_client"
    version = "1.0.0"
    description = "Reads the documents and RFIs of a Procore project, every page; writes nothing"
    classification = "verified_executable"
    vendor = "procore"
    requires = []
    layer = 2
    tags = ["cde", "procore", "readonly"]
    default_config = {"read_only": True}
    server_words = ()  # a word it does not know is refused, the server's too
    takes = ("action", *dict.fromkeys(name for names in NEEDS.values() for name in names))
    ui_schema = {"input": {"type": "json"}, "output": {"type": "json"}, "params": [], "quick_actions": []}

    def __init__(self, hal_block=None, config=None):
        UniversalBlock.__init__(self, hal_block, config)
        ProcoreReader.__init__(self, *(((config or {}).get(name)) for name in ("base_url", "token", "http_get", "company_id")))

    async def process(self, input_data, params=None):
        data, refusal = self.input_object(input_data, "give {'action': ..., 'project_id': ...}")
        if refusal:
            return {"status": "error", "error": refusal}
        return self.ask(data, params)
