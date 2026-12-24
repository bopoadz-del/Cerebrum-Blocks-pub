"""Rate Limiter Block - Advanced rate limiting beyond Auth block

Features:
- Sliding window, token bucket, leaky bucket algorithms
- Per-endpoint, per-IP, per-User, per-Team limits
- Burst handling and custom limits for premium users

Rate state is kept in one file under DATA_DIR, shared by every program that
names the same folder; without it, in memory only (lost on restart).
memory and database dependencies are not used.
"""

from app.core.kept import place
from app.core.said import only_what_is_said
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, Optional
from datetime import datetime
import json
import math
import time
from enum import Enum


class RateLimitStrategy(Enum):
    SLIDING_WINDOW = "sliding_window"
    TOKEN_BUCKET = "token_bucket"
    LEAKY_BUCKET = "leaky_bucket"
    FIXED_WINDOW = "fixed_window"


class RateLimiterBlock(UniversalBlock):
    """
    Advanced rate limiting beyond Auth block.
    """
    description = (
        "Counts requests by key and resource and says whether one more is allowed; check_limit counts the ones it allows. Counts and limits are kept in one file "
        "under DATA_DIR, for every program that names the same folder. A limit is set or reset only where the product says that action, beside the input. "
        "It answers; the product turns the request away."
    )
    name = "rate_limiter"
    version = "1.0.0"
    requires = ["memory", "database"]
    layer = 1  # Security layer
    tags = ["security", "protection", "infra", "rate_limiting"]
    
    default_config = {
        "strategy": "sliding_window",  # sliding_window, token_bucket, leaky_bucket
        "default_limit": 1000,  # requests per window
        "default_window": 3600,  # seconds (1 hour)
        "burst_allowance": 10,  # burst over limit
    }
    #: Settings the product may give for one call, beside the input.
    call_config_keys = tuple(default_config)
    keeps = ("counters", "buckets", "custom_limits")
    #: What only the product may ask for.
    PRODUCT_ACTIONS = ("set_custom_limit", "reset_limit")

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['check_limit', 'record_hit', 'set_custom_limit', 'get_usage_stats', 'reset_limit', 'get_limit_info'], 'default': 'check_limit'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.counters: Dict[str, Dict] = {}  # key -> counter data
        self.buckets: Dict[str, Dict] = {}  # token bucket storage
        self.custom_limits: Dict[str, Dict] = {}  # key -> custom limit config
        
    async def _legacy_initialize(self) -> bool:
        """Initialize rate limiter"""
        print("⏱️  Rate Limiter Block initializing...")
        print(f"   Strategy: {self.config['strategy']}")
        print(f"   Default: {self.config['default_limit']} req/{self.config['default_window']}s")
        
        self.initialized = True
        return True
        
    @only_what_is_said
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Execute rate limiting actions"""
        beside = params or {}
        data = one_call(input_data, beside)
        data.pop("_only_look", None)
        if isinstance(data.get("key"), str) and not data["key"].strip():
            return {"error": "key is blank: name the user, address or team that is counted"}
        action = data.get("action")
        if action in self.PRODUCT_ACTIONS and beside.get("action") != action:
            return {"error": f"{action} is asked for only in the input; a request does not change its own limit"}
        for name in (*self.call_config_keys, *(("limit", "window", "burst", "timestamp") if action not in self.PRODUCT_ACTIONS else ())):
            if name in data and beside.get(name) is None:
                return {"error": f"{name} is said only in the input; it is the product's to say, beside it"}
        self._forget_what_is_over()
        
        actions = {
            "check_limit": self._check_limit,
            "record_hit": self._record_hit,
            "set_custom_limit": self._set_custom_limit,
            "get_usage_stats": self._usage_stats,
            "reset_limit": self._reset_limit,
            "get_limit_info": self._get_limit_info
        }
        
        if action in actions:
            return await actions[action](data)
            
        return {"error": f"Unknown action: {action}", "available": list(actions.keys())}
        
    async def _check_limit(self, data: Dict) -> Dict:
        """Check if request is within rate limit"""
        key = data.get("key")  # user_id or IP or team_id
        resource = data.get("resource", "default")  # endpoint name
        cost = data.get("cost", 1)  # Some requests cost more
        take = data.get("_only_look") is not True
        
        if not key:
            return {"error": "key required (user_id, IP, or team_id)"}
        if isinstance(cost, bool) or not isinstance(cost, (int, float)) or not 0 < cost < float("inf"):
            return {"error": "cost must be a number above 0"}

        counter_key = self._counter(key, resource)
        
        # Get limit config
        limit_config = self.custom_limits.get(key, {
            "limit": self.config["default_limit"],
            "window": self.config["default_window"],
            "burst": self.config["burst_allowance"]
        })
        
        strategy = self.config["strategy"]
        wrong = self._unfit(limit_config)
        if wrong:
            return {"error": wrong}

        if strategy == "sliding_window":
            return await self._check_sliding_window(counter_key, cost, limit_config, take)
        elif strategy == "token_bucket":
            return await self._check_token_bucket(counter_key, cost, limit_config, take)
        elif strategy == "leaky_bucket":
            return await self._check_leaky_bucket(counter_key, cost, limit_config, take)
        elif strategy == "fixed_window":
            return await self._check_fixed_window(counter_key, cost, limit_config, take)
        return {"error": f"there is no strategy {strategy!r}; it takes sliding_window, token_bucket, leaky_bucket or fixed_window"}

    @staticmethod
    def _counter(key: Any, resource: Any) -> str:
        """One counter for one key and one resource, whatever signs they hold."""
        return json.dumps([str(key), str(resource)], ensure_ascii=False)

    @staticmethod
    def _unfit(limit: Dict) -> Optional[str]:
        for name in ("limit", "window", "burst"):
            value = limit.get(name) or 0
            if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0 or value == float("inf") or (name == "window" and not value):
                return f"{name} must be a number, " + ("above 0" if name == "window" else "0 or more")
        return None

    def _forget_what_is_over(self) -> None:
        now = time.time()
        for held in (self.counters, self.buckets):
            for name in [n for n, c in held.items() if c.get("over_at", now) < now]:
                del held[name]

    async def _check_sliding_window(self, key: str, cost: float, config: Dict, take: bool = True) -> Dict:
        """Sliding window rate limiting"""
        now = time.time()
        window = config["window"]
        limit = config["limit"]
        burst = config.get("burst", 0)
        
        # Get or create counter
        if key not in self.counters:
            self.counters[key] = {
                "requests": [],
                "window_start": now
            }
            
        counter = self.counters[key]
        
        # Remove old requests outside window. Each is [when, what it cost].
        cutoff = now - window
        counter["requests"] = [r for r in counter["requests"] if r[0] > cutoff]

        # Count current requests in window
        current_count = sum(r[1] for r in counter["requests"])
        effective_limit = limit + burst

        allowed = (current_count + cost) <= effective_limit
        if allowed and take:
            counter["requests"].append([now, cost])
            current_count += cost
        counter["over_at"] = now + window
        remaining = max(0, effective_limit - current_count)
        reset_time = int(now + window)
        
        return {
            "allowed": allowed,
            "limit": limit,
            "burst": burst,
            "remaining": remaining,
            "reset_at": reset_time,
            "retry_after": 0 if allowed else int(window - (now - counter["requests"][0][0])) + 1 if counter["requests"] else window,
            "strategy": "sliding_window"
        }
        
    async def _check_token_bucket(self, key: str, cost: float, config: Dict, take: bool = True) -> Dict:
        """Token bucket rate limiting"""
        now = time.time()
        limit = config["limit"]
        window = config["window"]
        
        # Tokens per second
        refill_rate = limit / window
        if not limit:
            return {"allowed": False, "limit": 0, "remaining": 0, "reset_at": None, "retry_after": None, "strategy": "token_bucket"}
        
        # Get or create bucket
        if key not in self.buckets:
            self.buckets[key] = {
                "tokens": limit,
                "last_update": now
            }
            
        bucket = self.buckets[key]
        
        # Refill tokens
        elapsed = now - bucket["last_update"]
        bucket["tokens"] = min(limit, bucket["tokens"] + elapsed * refill_rate)
        bucket["last_update"] = now
        bucket["over_at"] = now + window
        
        # Check if enough tokens
        allowed = bucket["tokens"] >= cost
        
        if allowed and take:
            bucket["tokens"] -= cost
            
        remaining = int(bucket["tokens"])
        
        # Calculate time to get enough tokens
        tokens_needed = cost - bucket["tokens"] if not allowed else 0
        retry_after = max(1, math.ceil(tokens_needed / refill_rate)) if tokens_needed > 0 else 0  # whole seconds, never too few
        
        return {
            "allowed": allowed,
            "limit": limit,
            "remaining": remaining,
            "reset_at": int(now + (limit - bucket["tokens"]) / refill_rate),
            "retry_after": retry_after,
            "strategy": "token_bucket"
        }
        
    async def _check_leaky_bucket(self, key: str, cost: float, config: Dict, take: bool = True) -> Dict:
        """Leaky bucket rate limiting"""
        # Similar to token bucket but queue-based
        # For simplicity, use token bucket logic
        return {**await self._check_token_bucket(key, cost, config, take), "note": "counted as a token bucket: this block holds no queue"}
        
    async def _check_fixed_window(self, key: str, cost: float, config: Dict, take: bool = True) -> Dict:
        """Fixed window rate limiting"""
        now = time.time()
        window = config["window"]
        limit = config["limit"]
        
        # Current window
        window_key = f"{key}:{int(now / window)}"
        
        if window_key not in self.counters:
            self.counters[window_key] = {
                "count": 0,
                "window_start": int(now / window) * window,
                "over_at": (int(now / window) + 1) * window
            }
            
        counter = self.counters[window_key]
        
        allowed = (counter["count"] + cost) <= limit
        
        if allowed and take:
            counter["count"] += cost
            
        remaining = max(0, limit - counter["count"])
        reset_time = counter["window_start"] + window
        
        return {
            "allowed": allowed,
            "limit": limit,
            "remaining": remaining,
            "reset_at": reset_time,
            "retry_after": max(0, reset_time - int(now)) if not allowed else 0,
            "strategy": "fixed_window"
        }
        
    async def _record_hit(self, data: Dict) -> Dict:
        """Record a request that did not pass check_limit (sliding window)"""
        key = data.get("key")
        resource = data.get("resource", "default")
        timestamp = data.get("timestamp", time.time())
        
        if not key:
            return {"error": "key required"}
            
        if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
            return {"error": "timestamp must be a number of seconds"}
        if self.config["strategy"] != "sliding_window":
            return {"error": f"with {self.config['strategy']} only check_limit counts; nothing was recorded"}
        counter_key = self._counter(key, resource)

        # Add to sliding window counter
        if counter_key not in self.counters:
            self.counters[counter_key] = {
                "requests": [],
                "window_start": timestamp
            }
            
        self.counters[counter_key]["requests"].append([timestamp, 1])
        window = self.custom_limits.get(key, {}).get("window") or self.config["default_window"]
        self.counters[counter_key]["over_at"] = max(self.counters[counter_key].get("over_at", 0), timestamp + window)
        
        return {
            "recorded": True,
            "key": counter_key,
            "timestamp": timestamp
        }
        
    async def _set_custom_limit(self, data: Dict) -> Dict:
        """Set custom rate limit for a key (e.g., premium users)"""
        key = data.get("key")
        limit = data.get("limit")
        window = data.get("window")
        burst = data.get("burst", 0)
        
        if not key or limit is None:
            return {"error": "key and limit required"}
        window = self.config["default_window"] if window is None else window
        wrong = self._unfit({"limit": limit, "window": window, "burst": burst})
        if wrong:
            return {"error": wrong}

        self.custom_limits[key] = {
            "limit": limit,
            "window": window,
            "burst": burst,
            "set_at": datetime.utcnow().isoformat()
        }
        
        return {
            "set": True,
            "key": key,
            "limit": limit,
            "window": window,
            "burst": burst
        }
        
    async def _usage_stats(self, data: Dict) -> Dict:
        """Get usage statistics"""
        key = data.get("key")
        
        if key:
            # Stats for specific key
            counters = {k: v for k, v in self.counters.items() if self._is_of(k, key)}
        else:
            # Global stats
            counters = self.counters
            
        total_requests = sum(
            c["count"] if "count" in c else len(c.get("requests", [])) for c in counters.values()
        )
        
        return {
            "tracked_keys": len(counters),
            "total_requests_tracked": total_requests,
            "custom_limits_set": len(self.custom_limits),
            "strategy": self.config["strategy"]
        }
        
    @staticmethod
    def _is_of(counter: str, key: Any) -> bool:
        return counter.startswith(json.dumps([str(key)], ensure_ascii=False)[:-1] + ", ")

    async def _reset_limit(self, data: Dict) -> Dict:
        """Reset rate limit counter for a key"""
        key = data.get("key")
        resource = data.get("resource")
        
        if not key:
            return {"error": "key required"}
        for held in (self.counters, self.buckets):
            for k in [k for k in held if (k.startswith(self._counter(key, resource)) if resource else self._is_of(k, key))]:
                del held[k]
                    
        return {
            "reset": True,
            "key": key,
            "resource": resource
        }
        
    async def _get_limit_info(self, data: Dict) -> Dict:
        """Get current limit information for a key"""
        key = data.get("key")
        resource = data.get("resource", "default")
        
        # Check if custom limit exists
        custom = self.custom_limits.get(key)
        
        # Get current counter status
        check_result = await self._check_limit({
            "key": key,
            "resource": resource,
            "_only_look": True
        })
        
        return {
            "key": key,
            "resource": resource,
            "has_custom_limit": custom is not None,
            "custom_limit": custom,
            "current_status": check_result
        }
        
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        in_a_file = place(self) is not None
        h["persistence"] = "file" if in_a_file else "in_process"
        h["note"] = "rate state is kept in one file under DATA_DIR" if in_a_file else "rate state is in-process only (lost on restart)"
        h["strategy"] = self.config["strategy"]
        h["tracked_counters"] = len(self.counters)
        h["custom_limits"] = len(self.custom_limits)
        h["token_buckets"] = len(self.buckets)
        return h
