from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, Optional, List
import hashlib
import time
import secrets
import os
from enum import Enum

class Role(Enum):
    ADMIN = "admin"      # Full access, billing, user management
    PRO = "pro"          # 50k requests/month, all blocks
    BASIC = "basic"      # 1k requests/month, core blocks only
    READONLY = "readonly"  # View-only, no mutations

def _id(api_key: str) -> str:
    """What stands for a key wherever it is kept: the key itself is written nowhere."""
    return hashlib.sha256(api_key.encode("utf-8")).hexdigest()


class _OwnRecords:
    """The key store when no memory block is wired: the same calls, over records this block keeps in its file."""

    def __init__(self, block):
        self._block = block

    async def process(self, call: Dict[str, Any]) -> Dict[str, Any]:
        records, key, now = self._block._records, call["key"], time.time()
        for old in [k for k, r in records.items() if r["until"] and r["until"] < now]:
            del records[old]
        found = records.get(key)
        if call["action"] == "set":
            ttl = call.get("ttl") or 0
            records[key] = {"value": call["value"], "until": now + ttl if ttl else 0}
        elif call["action"] == "delete":
            records.pop(key, None)
        return {"exists": found is not None, "hit": found is not None, "value": found["value"] if found else None}


class AuthBlock(UniversalBlock):
    """
    Authentication & Authorization Block - API keys, rate limiting, RBAC
    Multi-tenant ready for Block Store
    """
    
    name = "auth"
    version = "1.0.0"
    description = (
        "Creates, checks, rotates and revokes API keys and counts requests per key. Keys are kept under DATA_DIR as a "
        "digest: the key is shown once and cannot be listed again. Role and owner said beside the input hold over the "
        "request; the product says who may create a key, this block does not ask. The roles' request limits and blocks "
        "are fixed in the block"
    )
    requires = []
    keeps = ("_records",)
    one_call = True
    layer = 1  # Security layer
    tags = ["security", "auth", "core"]
    default_config = {
        "master_key": None,
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'authorized', 'type': 'boolean', 'label': 'Authorized'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['validate', 'check_rate_limit', 'check_permission', 'create_key', 'revoke_key', 'rotate_key', 'get_usage', 'list_keys'], 'default': 'validate'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self._records: Dict[str, Dict[str, Any]] = {}
        self._own = _OwnRecords(self)
        self.memory_block = None  # Wired by assembler
        
        # Rate limiting config
        self.rate_limits = {
            Role.ADMIN: {"requests": 1000000, "window": 3600},  # 1M/hour
            Role.PRO: {"requests": 50000, "window": 3600},        # 50k/hour
            Role.BASIC: {"requests": 1000, "window": 3600},       # 1k/hour
            Role.READONLY: {"requests": 500, "window": 3600}     # 500/hour
        }
        
        self.block_permissions = {
            Role.ADMIN: ["*"],  # All blocks including admin
            Role.PRO: ["chat", "vector", "storage", "ocr", "image", "voice", "queue"],
            Role.BASIC: ["chat", "vector", "storage"],
            Role.READONLY: ["chat_readonly", "vector_search"]  # No mutations
        }
        
        # Master key for admin operations
        self.master_key = (config or {}).get("master_key", secrets.token_hex(32))
    
    async def _legacy_initialize(self):
        """Init auth system"""
        print(f"🔐 Auth Block initialized")
        print(f"   Roles: {list(Role._value2member_map_.keys())}")
        print(f"   Rate limits: PRO={self.rate_limits[Role.PRO]['requests']}/hour")
        
        # Create default admin key if none exists
        if self.memory_block:
            admin_exists = await self.memory_block.process({
                "action": "exists",
                "key": "auth:keys:admin"
            })
            if not admin_exists.get("exists"):
                await self.create_api_key("admin_default", Role.ADMIN, "system")
        
        return True
    
    ACTIONS = ("validate", "check_rate_limit", "check_permission", "create_key",
               "revoke_key", "rotate_key", "get_usage", "list_keys")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('list_keys',)

    @staticmethod
    def _refuse(message: str) -> Dict[str, Any]:
        return {"status": "error", "error": message}

    def _memory(self):
        """The key store: the wired memory block, else this block's own records."""
        if self.memory_block is None:
            self.memory_block = self.get_dep("memory") or self._own
        return self.memory_block

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Auth operations"""
        if input_data is not None and not isinstance(input_data, dict):
            return self._refuse(
                f"input must be an object (got {type(input_data).__name__})"
            )
        return await self._act(input_data, params)

    @only_what_is_said
    async def _act(self, input_data: Dict, params: Dict = None) -> Dict:
        params = params if isinstance(params, dict) else {}
        input_data = {**params, **input_data}
        action = params.get("action") or input_data.get("action")
        if action not in self.ACTIONS:
            return self._refuse(
                f"Unknown action: {action!r}. Valid actions: {', '.join(self.ACTIONS)}"
            )
        self._memory()

        api_key = input_data.get("api_key")
        if api_key is not None and not isinstance(api_key, str):
            return self._refuse("api_key must be a string")

        if action == "validate":
            return await self._validate_key(api_key)
        elif action == "check_rate_limit":
            return await self._check_rate_limit(api_key)
        elif action == "check_permission":
            block = input_data.get("block")
            if not isinstance(block, str) or not block:
                return self._refuse("check_permission requires 'block' (a block name)")
            return await self._check_permission(api_key, block)
        elif action == "create_key":
            role_name = input_data.get("role", "basic")
            try:
                role = Role(role_name)
            except ValueError:
                return self._refuse(
                    f"Unknown role {role_name!r}. Valid roles: "
                    + ", ".join(r.value for r in Role)
                )
            name, owner = input_data.get("name"), input_data.get("owner", "system")
            if not isinstance(name, str) or not isinstance(owner, str) or not name.strip() or not owner.strip():
                return self._refuse("create_key needs a name (a text) for the key, and an owner that is a text where one is given")
            if self.memory_block is None:
                return self._refuse("no key store available: cannot persist a new key")
            return await self.create_api_key(
                name, role, owner
            )
        elif action == "revoke_key":
            return await self._revoke_key(api_key)
        elif action == "rotate_key":
            return await self._rotate_key(api_key)
        elif action == "get_usage":
            return await self._get_usage(api_key)
        return await self._list_keys(input_data.get("owner"))

    async def _validate_key(self, api_key: str) -> Dict:
        """Validate API key format and existence"""
        if not api_key:
            return {"valid": False, "reason": "no_key_provided"}
        
        # Dev key fallback — only in development environments
        if api_key == "cb_dev_key":
            env = os.getenv("ENV", os.getenv("ENVIRONMENT", "production")).strip().lower()
            if env in {"dev", "development", "local", "test", "testing"}:
                return {"valid": True, "role": "admin", "owner": "dev", "name": "dev_key"}
            return {"valid": False, "reason": "dev_key_disabled_in_production"}
        
        # Check if revoked/blocked
        if self.memory_block:
            revoked = await self.memory_block.process({
                "action": "exists",
                "key": f"auth:revoked:{_id(api_key)}"
            })
            if revoked.get("exists"):
                return {"valid": False, "reason": "key_revoked"}
            
            # Get key metadata
            key_data = await self.memory_block.process({
                "action": "get",
                "key": f"auth:keys:{_id(api_key)}"
            })
            
            if not key_data.get("hit"):
                return {"valid": False, "reason": "key_not_found"}
            
            metadata = key_data.get("value", {})
            return {
                "valid": True,
                "role": metadata.get("role"),
                "owner": metadata.get("owner"),
                "created": metadata.get("created"),
                "name": metadata.get("name")
            }
        
        return {"valid": False, "reason": "key_not_found"}
    
    async def _check_rate_limit(self, api_key: str) -> Dict:
        """Check if request is within rate limit"""
        validation = await self._validate_key(api_key)
        if not validation.get("valid"):
            return {"allowed": False, "reason": "invalid_key"}
        
        role = Role(validation.get("role", "basic"))
        limit = self.rate_limits[role]
        
        if not self.memory_block:
            return self._refuse("no key store available: rate limit cannot be checked")
        
        # Window-based counter (sliding window approximation)
        window_key = f"auth:ratelimit:{_id(api_key)}:{int(time.time() / limit['window'])}"
        
        current = await self.memory_block.process({
            "action": "get",
            "key": window_key
        })
        
        count = current.get("value", {}).get("count", 0) if current.get("hit") else 0
        
        if count >= limit["requests"]:
            return {
                "allowed": False,
                "reason": "rate_limit_exceeded",
                "limit": limit["requests"],
                "window_seconds": limit["window"],
                "retry_after": limit["window"] - (time.time() % limit["window"])
            }
        
        # Increment counter
        await self.memory_block.process({
            "action": "set",
            "key": window_key,
            "value": {"count": count + 1, "last_request": time.time()},
            "ttl": limit["window"] + 60  # Slight buffer
        })
        
        return {
            "allowed": True,
            "remaining": limit["requests"] - count - 1,
            "limit": limit["requests"],
            "reset_time": int(time.time() / limit["window"] + 1) * limit["window"]
        }
    
    async def _check_permission(self, api_key: str, block_name: str) -> Dict:
        """Check if key can access specific block"""
        validation = await self._validate_key(api_key)
        if not validation.get("valid"):
            return {"allowed": False, "reason": "invalid_key"}
        
        role = Role(validation.get("role", "basic"))
        allowed_blocks = self.block_permissions.get(role, [])
        
        # Admin has wildcard
        if "*" in allowed_blocks or block_name in allowed_blocks:
            return {
                "allowed": True,
                "role": role.value,
                "block": block_name
            }
        
        # Check for readonly variant - only if the exact block is in the allowed list
        if role == Role.READONLY and block_name in allowed_blocks:
            return {
                "allowed": True,
                "role": role.value,
                "block": block_name,
                "mode": "readonly"
            }
        
        return {
            "allowed": False,
            "reason": "insufficient_permissions",
            "role": role.value,
            "required_role": self._least_role(block_name)
        }
    
    def _least_role(self, block_name: str) -> str:
        """The role with the fewest rights that may use this block; an admin may use every one."""
        return next((role.value for role in (Role.READONLY, Role.BASIC, Role.PRO) if block_name in self.block_permissions[role]), Role.ADMIN.value)

    async def create_api_key(self, name: str, role: Role, owner: str) -> Dict:
        """Generate new API key"""
        # Use the full URL-safe random token rather than hashing a smaller
        # block to 24 hex chars (96 bits). secrets.token_urlsafe(32) gives
        # 256 bits of entropy and avoids the unnecessary hash step.
        api_key = f"cb_{secrets.token_urlsafe(32)}"
        
        metadata = {
            "name": name,
            "role": role.value,
            "owner": owner,
            "created": time.time(),
            "active": True,
            "preview": api_key[:8] + "...",
        }
        
        if self.memory_block:
            # Store key metadata
            await self.memory_block.process({
                "action": "set",
                "key": f"auth:keys:{_id(api_key)}",
                "value": metadata,
                "ttl": 0  # No expiry unless revoked
            })
            
            # Add to owner's key list
            owner_keys = await self.memory_block.process({
                "action": "get",
                "key": f"auth:owner:{owner}"
            })
            
            keys_list = owner_keys.get("value", {}).get("keys", []) if owner_keys.get("hit") else []
            keys_list.append(_id(api_key))
            
            await self.memory_block.process({
                "action": "set",
                "key": f"auth:owner:{owner}",
                "value": {"keys": keys_list},
                "ttl": 0
            })
        
        return {
            "api_key": api_key,
            "name": name,
            "role": role.value,
            "owner": owner,
            "message": "Save this key - it won't be shown again"
        }
    
    async def _revoke_key(self, api_key: Optional[str]) -> Dict:
        """Revoke an API key"""
        if not api_key:
            return self._refuse("revoke_key requires 'api_key'")
        if not self.memory_block:
            return self._refuse("no key store available")
        
        known = await self.memory_block.process({"action": "exists", "key": f"auth:keys:{_id(api_key)}"})
        if not known.get("exists"):
            return self._refuse("key_not_found")

        # Add to revoked list (prevents reuse)
        await self.memory_block.process({
            "action": "set",
            "key": f"auth:revoked:{_id(api_key)}",
            "value": {"revoked_at": time.time()},
            "ttl": 0  # the record of a revoked key does not run out
        })
        
        # Delete key metadata
        await self.memory_block.process({
            "action": "delete",
            "key": f"auth:keys:{_id(api_key)}"
        })
        
        return {"revoked": True, "api_key": api_key[:8] + "..."}
    
    async def _get_usage(self, api_key: Optional[str]) -> Dict:
        """Usage of a key in the current rate-limit window."""
        if not api_key:
            return self._refuse("get_usage requires 'api_key'")
        validation = await self._validate_key(api_key)
        if not validation.get("valid"):
            return {
                "api_key": api_key[:8] + "...",
                "status": validation.get("reason", "invalid"),
                "current_window_requests": 0,
            }
        role = Role(validation.get("role", "basic"))
        limit = self.rate_limits[role]
        window = int(time.time() / limit["window"])
        count = 0
        if self.memory_block is not None:
            current = await self.memory_block.process({
                "action": "get",
                "key": f"auth:ratelimit:{_id(api_key)}:{window}",
            })
            if current.get("hit"):
                count = (current.get("value") or {}).get("count", 0)
        return {
            "api_key": api_key[:8] + "...",
            "status": "active",
            "role": role.value,
            "current_window_requests": count,
            "limit": limit["requests"],
            "remaining": max(limit["requests"] - count, 0),
            "window_seconds": limit["window"],
            "reset_time": (window + 1) * limit["window"],
        }

    async def _list_keys(self, owner: Optional[str]) -> Dict:
        """List all keys for an owner"""
        if not self.memory_block:
            return {"keys": []}
        
        target_owner = owner or "system"
        owner_data = await self.memory_block.process({
            "action": "get",
            "key": f"auth:owner:{target_owner}"
        })
        
        if not owner_data.get("hit"):
            return {"keys": []}
        
        keys = owner_data.get("value", {}).get("keys", [])
        key_details = []
        
        for key in keys:
            metadata = await self.memory_block.process({
                "action": "get",
                "key": f"auth:keys:{key}"
            })
            if metadata.get("hit"):
                m = metadata.get("value", {})
                key_details.append({
                    "key_id": key,
                    "name": m.get("name"),
                    "role": m.get("role"),
                    "created": m.get("created"),
                    "preview": m.get("preview")
                })
        
        return {"keys": key_details, "count": len(key_details)}
    
    async def _rotate_key(self, api_key: Optional[str]) -> Dict:
        """Rotate an API key: revoke old and create new with same metadata"""
        if not api_key:
            return self._refuse("rotate_key requires 'api_key'")
        if not self.memory_block:
            return self._refuse("no key store available")
        
        # Get old metadata
        old_data = await self.memory_block.process({
            "action": "get",
            "key": f"auth:keys:{_id(api_key)}"
        })
        
        if not old_data.get("hit"):
            return self._refuse("key_not_found")
        
        metadata = old_data.get("value", {})
        
        # Revoke old
        await self._revoke_key(api_key)
        
        # Create new with same metadata
        new_key = await self.create_api_key(
            metadata.get("name", "rotated"),
            Role(metadata.get("role", "basic")),
            metadata.get("owner")
        )
        
        return {
            "rotated": True,
            "old_key": api_key[:8] + "...",
            "new_api_key": new_key.get("api_key"),
            "message": "Save this key - it won't be shown again"
        }
    
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["auth_method"] = "api_key_bearer"
        h["rate_limiting"] = True
        h["rbac_roles"] = len(Role)
        h["master_key_preview"] = (self.master_key or "none")[:8] + "..."
        return h
