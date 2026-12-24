"""Traffic Manager Block - Governance layer for block-to-block calls"""

import time
from typing import Any, Dict, Optional
from app.core import runs_code
from app.core.circuits import Circuits
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from app.core.http_errors import error_kind
from app.core.http_errors import UNAVAILABLE


class TrafficManagerBlock(UniversalBlock):
    """Rate limiting, circuit breaker, and queue management for inter-block calls."""

    name = "traffic_manager"
    version = "1.0.0"
    description = (
        "Calls one block for another under a rate limit and a circuit breaker. What the product says beside the input "
        "(target, source, fallbacks) holds: a request does not change it and adds no target. Failures in a row are "
        "counted for later calls and other processes under DATA_DIR. The rate is counted per source and target, so the "
        "product should name the source. Blocks that run code or call other blocks are never reached from here. A heavy "
        "block is queued only where a worker runs; otherwise it is called at once and the answer says so."
    )
    layer = 1
    tags = ["security", "governance", "traffic", "core"]
    requires = ["rate_limiter", "failover", "queue"]

    #: Governance policy. Deployment configuration only: a caller must not be
    #: able to switch off rate limiting or the circuit breaker for its own call.
    default_config = {
        "heavy_blocks": ["pdf", "construction"],
        "rate_limit_enabled": True,
        "circuit_breaker_enabled": True,
        "queue_enabled": True,
        "circuit_threshold": 5,
        "circuit_timeout": 60
    }
    OPERATIONS = ("route", "check_limit", "check_circuit", "reset_circuit", "get_stats")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('get_stats',)

    ui_schema = {
        "input": {
            "type": "json",
            "accept": None,
            "placeholder": '{"source": "chat", "target": "pdf", "payload": {}}',
            "multiline": False
        },
        "output": {
            "type": "json",
            "fields": []
        },
        "quick_actions": [
            {"icon": "🚦", "label": "Route Request", "prompt": '{"source":"chat","target":"pdf","payload":{}}'},
            {"icon": "⚡", "label": "Circuit Status", "prompt": "Get circuit breaker status for all blocks"}
        ]
    }

    def __init__(self, hal_block=None, config=None):
        super().__init__(hal_block, config)
        self.circuits = Circuits(self.name, self.config)  # block_name -> {"failures": 0, "open_until": 0}
        self._registry = {}
        self._instance_cache = {}
        self._create_block_fn = None
        self._queue_handlers = set()

    def set_platform(self, registry, instance_cache, create_block_fn, memory_fn=None):
        self._registry = registry
        self._instance_cache = instance_cache
        self._create_block_fn = create_block_fn

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    def _dep(self, name: str):
        return self.get_dep(name) or self.resolve_block(name)

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        params = params if isinstance(params, dict) else {}
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, dict):
            return self._refuse(
                "input must be an object like "
                '{"source": ..., "target": ..., "payload": {...}} '
                f"(got {type(input_data).__name__})"
            )
        named = [n for n in (params.get("target"), params.get("target_block")) if n]
        fallbacks = input_data.get("fallbacks")
        if named and fallbacks and not params.get("fallbacks"):
            return self._refuse("the target is named beside the input; the request cannot add fallbacks to it")
        input_data = one_call(input_data, {k: v for k, v in params.items() if k != "input"}, same=[("target", "target_block")])
        operation = input_data.get("operation") or "route"
        if operation not in self.OPERATIONS:
            return self._refuse(
                f"Unknown operation: {operation}", valid_operations=list(self.OPERATIONS)
            )
        target = input_data.get("target")
        if target is not None and (not isinstance(target, str) or not target.strip()):
            return self._refuse("target must be a block name (a non-empty string)")

        if operation == "route":
            return await self._route(input_data, target)
        if operation == "get_stats":
            return await self._get_stats()
        if operation == "check_limit":
            key = input_data.get("key")
            if not isinstance(key, str) or not key:
                return self._refuse("check_limit requires 'key'")
            resource = input_data.get("resource") or "default"
            return await self._check_limit(key, resource)
        if not target:
            return self._refuse(f"{operation} requires 'target'")
        if operation == "check_circuit":
            return await self._check_circuit_state(target)
        return await self._reset_circuit(target)

    async def _route(self, input_data: Dict, target_block: Optional[str]) -> Dict:
        source_block = input_data.get("source", "unknown")
        if not isinstance(source_block, str):
            return self._refuse("source must be a string")
        payload = input_data.get("payload", {})
        target_params = input_data.get("params") or {}
        if not isinstance(target_params, dict):
            return self._refuse("params must be an object")
        fallbacks = input_data.get("fallbacks") or []
        if not isinstance(fallbacks, list) or not all(isinstance(f, str) and f for f in fallbacks):
            return self._refuse("fallbacks must be a list of block names")

        if not target_block:
            return self._refuse("route requires 'target' (the block to call)")
        target_block = target_block.strip()
        if target_block == self.name:
            return self._refuse("traffic_manager cannot route to itself")
        if problem := runs_code.refused([target_block, *fallbacks]):
            return self._refuse(problem)
        governance: Dict[str, Any] = {}

        # 1. Rate limiting
        if self.config.get("rate_limit_enabled", True):
            limit = await self._check_limit(f"{source_block}:{target_block}", target_block)
            if limit.get("status") == "error":
                return self._refuse(f"rate limit check failed: {limit.get('error')}",
                                    source=source_block, target=target_block)
            governance["rate_limit"] = {k: limit.get(k) for k in ("allowed", "remaining") if k in limit}
            if limit.get("allowed") is False:
                return self._refuse(
                    "quota exceeded",
                    retry_after=limit.get("retry_after", 60),
                    source=source_block, target=target_block, error_kind=UNAVAILABLE,
                )
            # check_limit only inspects the window; count this call in it.
            await self._dep("rate_limiter").execute({
                "action": "record_hit",
                "key": f"{source_block}:{target_block}",
                "resource": target_block,
            })

        # 2. Circuit breaker
        if self.config.get("circuit_breaker_enabled", True):
            circuit = await self._check_circuit_state(target_block)
            governance["circuit"] = "open" if circuit["open"] else "closed"
            if circuit["open"]:
                return await self._fallback(source_block, target_block, payload,
                                            target_params, fallbacks, circuit)

        # 3. Queue for heavy blocks -- only where a worker will run the job.
        heavy_blocks = self.config.get("heavy_blocks") or []
        if self.config.get("queue_enabled", True) and target_block in heavy_blocks:
            queued = await self._enqueue(source_block, target_block, payload, target_params)
            if queued is not None:
                return queued
            governance["queue"] = "bypassed: no running queue worker, executed directly"

        # 4. Execute directly
        block = self.resolve_block(target_block)
        if block is None:
            return self._refuse(f"Target block '{target_block}' not found", target=target_block)
        try:
            envelope = await block.execute(payload, dict(target_params))
        except Exception as e:
            await self._record_failure(target_block)
            return self._refuse(str(e), error_kind=error_kind(e), target=target_block)
        inner = envelope.get("result") if isinstance(envelope, dict) else envelope
        if not isinstance(envelope, dict) or envelope.get("status") == "error":
            await self._record_failure(target_block)
            message = inner.get("error") if isinstance(inner, dict) else None
            return self._refuse(
                f"target block '{target_block}' failed: {message or 'error'}",
                target=target_block, source=source_block, target_result=inner,
            )
        await self._record_success(target_block)
        return {
            "status": "success",
            "source": source_block,
            "target": target_block,
            "result": inner,
            "governance": governance,
        }

    async def _fallback(self, source, target, payload, target_params, fallbacks, circuit):
        """Circuit open: hand the call to failover over the caller's fallbacks."""
        retry_after = round(max(circuit["open_until"] - time.time(), 0), 1)
        if not fallbacks:
            return self._refuse(
                f"target block '{target}' unavailable: circuit open",
                retry_after=retry_after, source=source, target=target,
                error_kind=UNAVAILABLE,
            )
        failover = self._dep("failover")
        if failover is None:
            return self._refuse("circuit open and no failover block is available",
                                target=target, retry_after=retry_after)
        envelope = await failover.execute({
            "chain": list(fallbacks), "payload": payload, "params": target_params,
        })
        inner = envelope.get("result") if isinstance(envelope, dict) else None
        if not isinstance(envelope, dict) or envelope.get("status") == "error":
            return self._refuse(
                f"target block '{target}' unavailable (circuit open) and every fallback failed",
                target=target, fallbacks=list(fallbacks), failover=inner,
                retry_after=retry_after,
            )
        return {
            "status": "success",
            "source": source,
            "target": target,
            "served_by": inner.get("used"),
            "circuit": "open",
            "result": inner.get("result"),
            "failover": {k: inner.get(k) for k in ("used", "chain", "attempts")},
        }

    async def _enqueue(self, source, target, payload, target_params) -> Optional[Dict]:
        """Queue a heavy call when a running worker will execute it; else None."""
        queue = self._dep("queue")
        if queue is None or not getattr(queue, "_running", False) \
                or not hasattr(queue, "register_handler"):
            return None
        if target not in self._queue_handlers:
            queue.register_handler(target, self._job_runner(target))
            self._queue_handlers.add(target)
        envelope = await queue.execute({
            "action": "enqueue",
            "job_type": target,
            "payload": {"source": source, "payload": payload, "params": target_params},
            "queue": "heavy_blocks",
        })
        result = envelope.get("result") if isinstance(envelope, dict) else None
        if not isinstance(result, dict) or not result.get("enqueued"):
            return None
        return {
            "status": "queued",
            "job_id": result.get("job_id"),
            "queue": "heavy_blocks",
            "source": source,
            "target": target,
        }

    def _job_runner(self, target: str):
        async def run(job_payload: Dict) -> Any:
            block = self.resolve_block(target)
            if block is None:
                raise RuntimeError(f"block '{target}' not found")
            envelope = await block.execute(job_payload.get("payload"),
                                           dict(job_payload.get("params") or {}))
            if envelope.get("status") == "error":
                await self._record_failure(target)
                inner = envelope.get("result") or {}
                raise RuntimeError(inner.get("error") if isinstance(inner, dict) else str(inner))
            await self._record_success(target)
            return envelope.get("result")
        return run

    async def _check_limit(self, key: str, resource: str) -> Dict:
        rate_limiter = self._dep("rate_limiter")
        if rate_limiter is None:
            return self._refuse("no rate limiter block is available")
        envelope = await rate_limiter.execute({
            "action": "check_limit",
            "key": key,
            "resource": resource,
        })
        result = envelope.get("result") if isinstance(envelope, dict) else None
        if not isinstance(envelope, dict) or envelope.get("status") == "error" \
                or not isinstance(result, dict):
            return self._refuse(str((result or {}).get("error") if isinstance(result, dict) else result))
        return result

    async def _check_circuit_state(self, target_block: Optional[str]) -> Dict:
        state = await self.circuits.of(target_block)
        now = time.time()
        is_open = state["open_until"] > now
        return {
            "open": is_open,
            "failures": state["failures"],
            "open_until": state["open_until"],
            "target_block": target_block
        }

    async def _reset_circuit(self, target_block: Optional[str]) -> Dict:
        await self.circuits.closed(target_block)
        return {"reset": True, "target_block": target_block}

    async def _record_success(self, target_block: str):
        await self.circuits.closed(target_block)

    async def _record_failure(self, target_block: str):
        await self.circuits.failed(target_block, self.config.get("circuit_threshold", 5), self.config.get("circuit_timeout", 60))

    async def _get_stats(self) -> Dict:
        circuits = await self.circuits.all()
        return {
            "circuits": circuits,
            "circuits_kept": "in a file" if self.circuits.in_a_file else "in memory only: gone when this block is made anew",
            "heavy_blocks": self.config.get("heavy_blocks", []),
            "rate_limit_enabled": self.config.get("rate_limit_enabled"),
            "circuit_breaker_enabled": self.config.get("circuit_breaker_enabled"),
            "queue_enabled": self.config.get("queue_enabled"),
        }
