"""Multi-tenant RBAC for the Store. The code is the block's own, in block_registry/multi_tenant_rbac/tenant_access_core;
this class only gives it the Store's way of being called.

Through the Store's API the signed-in person asks, whatever a request says. The API keeps ``user_id`` and ``permissions``
for itself and takes them out of a request, so there the person an action is about is ``member_id`` and a role's list ``rights``.

It saves to ``config["database"]`` (a database URL or an SQLAlchemy engine), or else to a file in DATA_DIR.
"""
from __future__ import annotations

import asyncio
import os
from typing import Any

from app.core.universal_base import UniversalBlock
from block_registry.multi_tenant_rbac.tenant_access_core import ACTIONS, Access, answer


class MultiTenantRbacBlock(UniversalBlock):
    """Customers, members, roles, permissions and resources in a database. What is not known is denied."""

    name = "multi_tenant_rbac"
    version = "2.0.0"
    description = (
        "Who may do what, for each customer: members, roles, permissions and resources saved in a database. Every "
        "change is checked against the rights of the person who asks; anything unknown is denied."
    )
    classification = "verified_executable"
    requires = []
    layer = 1
    tags = ["rbac", "tenant"]
    #: The Store's server says who is signed in and for which customer: ``user_id`` is the person who asks, ``tenant_id`` the
    #: customer, and ``_namespace`` marks both as the server's. A request that names another asker is refused.
    server_words = ("tenant_id", "user_id", "_namespace")
    default_config = {"database": None}
    ui_schema = {
        "input": {"type": "json"}, "output": {"type": "json"}, "quick_actions": [],
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS)}],
    }

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._access: Access | None = None

    def not_one_call(self, refusal, params):
        """Whoever asks whether a person may do something reads ``allowed``."""
        return {**refusal, "allowed": False} if params.get("action") == "check" else refusal

    def _opened(self) -> Access:
        if self._access is None:
            database = self.config.get("database")
            if database is None:
                database = "sqlite:///" + os.path.join(os.getenv("DATA_DIR", "./data"), "multi_tenant_rbac.db")
            self._access = Access(database)
        return self._access

    def ask(self, action: Any, data: Any, params: dict | None = None) -> dict:
        return answer(self._opened, action, data, params)

    def create_tenant(self, data: dict) -> dict:
        return self.ask("create_tenant", data)

    def add_member(self, data: dict) -> dict:
        return self.ask("add_member", data)

    def create_project(self, data: dict) -> dict:
        return self.ask("create_project", data)

    def check(self, data: dict) -> dict:
        return self.ask("check", data)

    def visible_tenants(self, user_id: str) -> list[str]:
        return self.ask("list_tenants", {"user_id": user_id}).get("tenants", [])

    def visible_projects(self, user_id: str, tenant_id: str) -> list[str]:
        return self.ask("list_projects", {"user_id": user_id, "tenant_id": tenant_id}).get("projects", [])

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        return await asyncio.to_thread(self.ask, None, {} if input_data is None else input_data, params)
