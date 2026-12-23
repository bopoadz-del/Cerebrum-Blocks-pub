"""User auth block of the Store. Its code is in block_registry/user_auth/kaccounts, which a product copies whole."""

from __future__ import annotations

import asyncio
import threading
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.user_auth.kaccounts import (
    ACTIONS,
    Accounts,
    AccountsError,
    Refused,
    act,
)
from block_registry.user_auth.kaccounts.actions import check, told
from block_registry.user_auth.kaccounts.secrets_and_codes import totp_at

__all__ = ["UserAuthBlock", "totp_at"]


class UserAuthBlock(UniversalBlock):
    """People saved in a database, hashed passwords, sessions, refresh tokens that work once, reset links and TOTP codes."""

    name = "user_auth"
    version = "2.0.0"
    classification = "verified_executable"
    requires: ClassVar = []
    layer = 1
    tags: ClassVar = ["auth", "jwt", "totp"]
    #: without a value: DATABASE_URL and AUTH_SECRET from the environment, and refused when they are not set
    default_config: ClassVar = {"database_url": None, "jwt_secret": None, "access_ttl_s": 900, "refresh_ttl_s": 604800}
    ui_schema: ClassVar = {
        "input": {"type": "json"},
        "output": {"type": "json"},
        "params": [{"name": "action", "type": "select", "label": "Action", "options": list(ACTIONS)}],
        "quick_actions": [],
    }

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self._accounts: Accounts | None = None  # opened at the first use
        self._opening = threading.Lock()

    def accounts(self) -> Accounts:
        with self._opening:
            if self._accounts is None:
                self._accounts = Accounts(self.config.get("database_url"), self.config.get("jwt_secret"),
                                          access_ttl_s=self.config.get("access_ttl_s"), refresh_ttl_s=self.config.get("refresh_ttl_s"))
            return self._accounts

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        action = (params or {}).get("action") or (input_data.get("action") if isinstance(input_data, dict) else None)
        try:
            check(action, input_data)
            return await asyncio.to_thread(lambda: act(self.accounts(), action, input_data))
        except (Refused, AccountsError) as error:
            return told(error)
