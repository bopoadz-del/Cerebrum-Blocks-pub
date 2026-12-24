"""User auth block of the Store. Its code is in block_registry/user_auth/kaccounts, which a product copies whole."""

from __future__ import annotations

import asyncio
import threading
from typing import Any, ClassVar

from app.core.universal_base import UniversalBlock
from block_registry.user_auth.kaccounts import ACTIONS, Accounts, Refused
from block_registry.user_auth.kaccounts.actions import answer
from block_registry.user_auth.kaccounts.errors import BAD_INPUT
from block_registry.user_auth.kaccounts.secrets_and_codes import totp_at

__all__ = ["UserAuthBlock", "totp_at"]


class UserAuthBlock(UniversalBlock):
    """People saved in a database, hashed passwords, sessions, refresh tokens that work once, reset links and TOTP codes."""

    name = "user_auth"
    version = "2.0.0"
    classification = "verified_executable"
    server_words: ClassVar = ()  # a word it does not know is refused, the server's too
    requires: ClassVar = []
    layer = 1
    tags: ClassVar = ["auth", "jwt", "totp"]
    #: without a value: DATABASE_URL and AUTH_SECRET from the environment, and refused when they are not set
    default_config: ClassVar = {"database_url": None, "jwt_secret": None, "access_ttl_s": 900, "refresh_ttl_s": 604800, "link_ttl_s": 3600,
                                "customer": "", "roles": ("user", "admin"), "confirm_first": False}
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
                unknown = sorted(str(k) for k in self.config if k not in self.default_config)
                if unknown:
                    raise Refused(BAD_INPUT, f"the config takes {', '.join(self.default_config)}, not {', '.join(unknown)}")
                more = {k: self.config.get(k) for k in self.default_config if k not in ("database_url", "jwt_secret")}
                self._accounts = Accounts(self.config.get("database_url"), self.config.get("jwt_secret"), **more)
            return self._accounts

    async def process(self, input_data: Any, params: dict | None = None) -> dict:
        """``params`` is what the program says, ``input_data`` may be what a request sent; where they differ it is refused."""
        return await asyncio.to_thread(answer, self.accounts, input_data, params)
