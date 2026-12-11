"""Configuration Block - in-process defaults only.

Does not read config/blocks.json. Does not apply a CEREBRUM_ env prefix.
storage.data_dir reads DATA_DIR directly. State is lost on restart.
"""

from app.core.universal_base import UniversalBlock
from typing import Dict, Any
import os
import json


class ConfigBlock(UniversalBlock):
    """
    In-process defaults only.
    Does not read a config file and does not apply an env prefix.
    """
    
    name = "config"
    version = "1.0.0"
    requires = ["hal"]
    layer = 0  # Infrastructure - must initialize first
    tags = ["infrastructure", "core"]
    default_config = {
        "persistence": "in_process",
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Config key/value payload', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['get', 'get_all', 'set'], 'default': 'get'}],
        'quick_actions': [],
    }
    
    ACTIONS = ("get", "get_all", "set")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('get_all',)

    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.hal = hal_block
        self.configs = {}
        self._load_defaults()
    
    def _load_defaults(self):
        """Load default configurations based on hardware profile"""
        profile = self.hal.detect() if self.hal else None
        
        # Base config
        self.configs = {
            "chat": {
                "default_provider": "kimi",
                "providers": {
                    "kimi": {"model": "kimi-k2-0905-preview", "timeout": 30},
                },
                "streaming": True,
                "max_tokens": 1024,
            },
            "vector": {
                "backend": "memory",
                "collection": "default",
            },
            "storage": {
                "backend": "local",
                "data_dir": os.getenv("DATA_DIR", "./data"),
            },
            "memory": {
                "max_size": 10000,
                "default_ttl": 3600,
            },
            "monitoring": {
                "enabled": True,
                "window_size": 100,
            },
        }
        
        # Adjust for hardware profile
        if profile:
            if "edge" in profile.value:
                self.configs["memory"]["max_size"] = 1000
            elif "embedded" in profile.value:
                self.configs["memory"]["max_size"] = 100
    
    async def _legacy_initialize(self):
        """Initialize config"""
        print(f"⚙️  Config Block initialized")
        print(f"   Loaded configs for: {list(self.configs.keys())}")
        return True
    
    @staticmethod
    def _refuse(message: str) -> Dict[str, Any]:
        return {"status": "error", "error": message}

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Get or set configuration"""
        params = params if isinstance(params, dict) else {}
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, dict):
            return self._refuse(
                f"input must be an object (got {type(input_data).__name__})"
            )
        action = params.get("action") or input_data.get("action")
        if action not in self.ACTIONS:
            return self._refuse(
                f"Unknown action: {action!r}. Valid actions: {', '.join(self.ACTIONS)}"
            )
        if action == "get_all":
            return self.configs

        block = input_data.get("block")
        if not isinstance(block, str) or not block.strip():
            return self._refuse(f"{action} requires 'block' (a block name)")
        if action == "get":
            if block not in self.configs:
                return self._refuse(
                    f"no configuration for block {block!r}; known: "
                    + ", ".join(sorted(self.configs))
                )
            return self.configs[block]

        key = input_data.get("key")
        if not isinstance(key, str) or not key.strip():
            return self._refuse("set requires 'key' (a string)")
        if "value" not in input_data:
            return self._refuse("set requires 'value'")
        self.configs.setdefault(block, {})[key] = input_data["value"]
        return {"set": True, "block": block, "key": key}
    
    def get_block_config(self, block_name: str) -> Dict[str, Any]:
        """Get configuration for a specific block"""
        return self.configs.get(block_name, {})
    
    def health(self) -> Dict[str, Any]:
        """Health check"""
        h = {"name": self.name, "version": self.version}
        h["configs_loaded"] = len(self.configs)
        h["persistence"] = "in_process"
        h["config_file_read"] = False
        h["env_prefix_applied"] = False
        h["hardware_profile"] = self.hal.detect().value if self.hal else "unknown"
        return h
