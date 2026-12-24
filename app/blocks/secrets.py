"""Secrets Block - a small vault: values encrypted under the product's master key, kept in a file.

The key is read from the environment (CEREBRUM_MASTER_KEY) and there is no other: without it nothing is stored, read,
encrypted or decrypted, and the answer says so. Values are encrypted with Fernet (AES-128-CBC with an HMAC-SHA256 seal)
before they are kept; the file under DATA_DIR (or ``store_path``) holds names and sealed values only.

It does not rotate keys, keep old values, back up, or log who read what. A value written again replaces the one before.
"""
import base64
import hashlib
import os
import secrets as random_source
import time
from typing import Any, Dict, Optional

from cryptography.fernet import Fernet, InvalidToken

from app.core.universal_base import UniversalBlock


class SecretsBlock(UniversalBlock):
    """Vault for API keys, passwords and tokens."""

    name = "secrets"
    version = "1.0.0"
    description = (
        "Small vault: set, get, delete and list secrets, encrypted with Fernet (AES-128-CBC, HMAC-SHA256) under the master key in "
        "the environment and kept in a file under DATA_DIR; encrypt, decrypt and a salted one-way hash. Without the master key it "
        "refuses. It does not rotate keys, keep old values, back up or log access."
    )
    requires = []
    layer = 0  # Infrastructure level - must initialize early
    tags = ["security", "vault", "encryption", "infrastructure"]
    default_config = {
        "encryption_key_env": "CEREBRUM_MASTER_KEY",
        "key_derivation_iterations": 100000,
    }
    keeps = ("_secrets",)
    one_call = True
    ACTIONS = ("set", "get", "delete", "list", "encrypt", "decrypt", "hash")

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'secret', 'type': 'json', 'label': 'Secret value'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['set', 'get', 'delete', 'list', 'encrypt', 'decrypt', 'hash'], 'default': 'set'}],
        'quick_actions': [],
    }

    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.cipher: Optional[Fernet] = None
        #: name -> {"sealed", "written_at", "times_written"}
        self._secrets: Dict[str, Dict[str, Any]] = {}

    async def _legacy_initialize(self) -> bool:
        """Boot fails without the master key: a key derived from a constant is known to everyone."""
        self._need_cipher()
        self.initialized = True
        return True

    def _need_cipher(self) -> Fernet:
        """The cipher of the master key. A key that is no Fernet key is hashed into one."""
        if self.cipher is None:
            env_var = self.config.get("encryption_key_env", "CEREBRUM_MASTER_KEY")
            key = os.getenv(env_var)
            if not key:
                raise RuntimeError(
                    f"{env_var} is not set. The secrets block refuses to work with a "
                    f"derived-from-constant key — set {env_var} to a strong random value."
                )
            try:
                self.cipher = Fernet(key.encode())
            except ValueError:
                self.cipher = Fernet(base64.urlsafe_b64encode(hashlib.sha256(key.encode()).digest()))
        return self.cipher

    async def execute(self, input_data: Any, params: Dict = None) -> Dict:
        """The base repeats what stood beside the input in the answer's metadata; here that may be the secret itself."""
        answer = await super().execute(input_data, params)
        answer["metadata"] = {k: v for k, v in answer["metadata"].items() if k in ("version", "execution_count", "action")}
        return answer

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Handle secrets operations"""
        data, wrong = self.input_object({} if input_data is None else input_data)
        if wrong:
            return {"status": "error", "error": wrong}
        data = {**data, **{k: v for k, v in (params or {}).items() if v is not None}}
        action = data.get("action")
        if action not in self.ACTIONS:
            return {"status": "error", "error": f"Unknown action: {action}", "available": list(self.ACTIONS)}
        if action == "list":
            return {"secrets": sorted(self._secrets), "count": len(self._secrets)}
        if action in ("set", "get", "delete"):
            name = data.get("name")
            if not isinstance(name, str) or not name.strip():
                return {"status": "error", "error": "name required"}
            if action == "set":
                return self._set(name, data.get("value"))
            if name not in self._secrets:
                return {"status": "error", "error": "Secret not found", "name": name}
            if action == "delete":
                del self._secrets[name]
                return {"deleted": True, "name": name}
            return {"name": name, "value": self._open(self._secrets[name]["sealed"])}
        if action == "decrypt":
            return {"decrypted": self._open(self._text(data, "encrypted"))}
        value = self._text(data, "value")
        if action == "encrypt":
            return {"encrypted": self._seal(value)}
        return self._hash(value, data.get("salt"))

    @staticmethod
    def _text(data: Dict, field: str) -> str:
        value = data.get(field)
        if not isinstance(value, str) or not value:
            raise ValueError(f"{field} required: a text that is not empty")
        return value

    def _seal(self, value: str) -> str:
        return self._need_cipher().encrypt(value.encode()).decode()

    def _open(self, sealed: str) -> str:
        try:
            return self._need_cipher().decrypt(sealed.encode()).decode()
        except InvalidToken:
            raise ValueError("it cannot be opened: it was sealed under another master key, or it is damaged") from None

    def _set(self, name: str, value: Any) -> Dict:
        sealed = self._seal(self._text({"value": value}, "value"))
        times = self._secrets.get(name, {}).get("times_written", 0) + 1
        self._secrets[name] = {"sealed": sealed, "written_at": time.time(), "times_written": times}
        return {"stored": True, "name": name, "encrypted": True, "replaced": times > 1}

    def _hash(self, value: str, salt: Any) -> Dict:
        """One-way hash for passwords. Without a salt in the call a new one is made: keep it with the hash."""
        salt = str(salt) if salt not in (None, "") else random_source.token_hex(16)
        iterations = int(self.config.get("key_derivation_iterations") or 100000)
        hashed = hashlib.pbkdf2_hmac("sha256", value.encode(), salt.encode(), iterations).hex()
        return {"hash": hashed, "salt": salt, "algorithm": "pbkdf2_sha256", "iterations": iterations}

    def health(self) -> Dict:
        """Secrets health"""
        return {"name": self.name, "version": self.version, "encryption": "Fernet (AES-128-CBC, HMAC-SHA256)" if self.cipher else "no master key read yet"}
