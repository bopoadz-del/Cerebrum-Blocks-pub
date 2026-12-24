"""Failover Block - Unified failover management"""

from app.core import runs_code
from app.core.circuits import Circuits
from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock, result_is_refusal
from typing import Dict, Any, List, Callable, Optional
import asyncio
import time
from enum import Enum

import logging

logger = logging.getLogger(__name__)


class FailoverType(Enum):
    PROVIDER = "provider"  # LLM provider failover (single provider: Kimi)
    HARDWARE = "hardware"  # Hardware failover (Cloud -> Local -> Cache)
    LOGIC = "logic"        # Logic failover (OCR: Tesseract -> Cloud Vision)


class FailoverBlock(UniversalBlock):
    """
    Unified Failover Block
    Handles failover chains for providers, hardware, and logic
    """
    
    name = "failover"
    version = "1.0.0"
    requires = ["config", "monitoring"]
    description = (
        "Runs a block and, when it fails or is too slow, the next one of a chain; the answer names each attempt. "
        "A block that failed so many times in a row is left out for a while, and that is known to later calls and other "
        "processes under DATA_DIR. The chain is the product's when it stands beside the input: a request then adds no "
        "block to it. A block that runs code or calls other blocks is never run from a request's chain."
    )
    layer = 2  # Monitoring/resilience layer
    tags = ["resilience", "failover", "core"]
    default_config = {
        "circuit_breaker_threshold": 5,
        "recovery_timeout": 60,
    }
    call_config_keys = ("circuit_breaker_threshold", "recovery_timeout")
    DEFAULT_TIMEOUT_MS = 10000

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Structured input payload', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Failover result'}]},
        'params': [],
        'input_fields': [
            {'name': 'block', 'type': 'string', 'required': False,
             'required_unless': ['chain'],
             'label': "Primary block to run (a block name); required unless 'chain' is given"},
            {'name': 'chain', 'type': 'array', 'required': False,
             'required_unless': ['block'],
             'label': "Fallback blocks, in order, tried after the primary; without it "
                      "(and without a registered chain) the primary runs alone"},
            {'name': 'payload', 'type': 'json', 'required': False,
             'label': 'Input passed to whichever block in the chain runs'},
            {'name': 'params', 'type': 'json', 'required': False,
             'label': 'Said beside the input of every block in the chain; from the request they are fields of the payload'},
            {'name': 'timeout_ms', 'type': 'number', 'required': False,
             'label': 'Per-attempt timeout in milliseconds (default 10000)'},
        ],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.chains = {}  # block_name -> failover config
        self.executors = {}  # block_name -> {option: executor_func}
        self.monitoring_block = None
        # Circuit breaker state per option: consecutive failures, open-until.
        self.circuits = Circuits(self.name, self.config)
    
    def register_chain(self, block_name: str, chain_config: Dict):
        """
        Register a failover chain for a block (Python API; callers can also
        pass ``chain`` in the input).
        
        chain_config = {
            "chain": ["primary_block", "fallback_block"],
            "timeout_ms": 8000,
        }
        """
        self.chains[block_name] = chain_config
        self.executors.setdefault(block_name, {})
    
    def register_executor(self, block_name: str, option: str, executor: Callable):
        """Register an executor function for a chain option"""
        if block_name not in self.executors:
            self.executors[block_name] = {}
        self.executors[block_name][option] = executor

    @staticmethod
    def _refuse(message: str, **extra) -> Dict[str, Any]:
        return {"status": "error", "error": message, **extra}

    def _tunable(self, key: str, minimum: float) -> float:
        value = self.config.get(key)
        if isinstance(value, bool) or not isinstance(value, (int, float)) or value < minimum:
            raise ValueError(f"{key} must be a number >= {minimum}")
        return float(value)
    
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Execute with failover"""
        if input_data is None:
            input_data = {}
        if not isinstance(input_data, dict):
            return self._refuse(
                f"input must be an object with 'block' and/or 'chain' "
                f"(got {type(input_data).__name__})"
            )
        beside = params if isinstance(params, dict) else {}
        named = [n for n in (beside.get("block"), *(beside.get("chain") or [])) if n] if isinstance(beside.get("chain") or [], list) else []
        asked = input_data.get("chain") if isinstance(input_data.get("chain"), list) else []
        if named and any(n not in named for n in (input_data.get("block"), *asked) if n):
            return self._refuse("the blocks to run are named beside the input; the request cannot add another")
        # What the request calls params is a part of its input: beside a block stands only what the product says there.
        asked_params = input_data.get("params") or {}
        input_data = one_call(input_data, {k: v for k, v in beside.items() if k != "input"})
        block_name = input_data.get("block")
        if block_name is not None and (not isinstance(block_name, str) or not block_name.strip()):
            return self._refuse("block must be a non-empty string (a block name)")
        chain = input_data.get("chain")
        if chain is not None:
            if not isinstance(chain, list) or not chain or not all(
                isinstance(o, str) and o.strip() for o in chain
            ):
                return self._refuse("chain must be a non-empty list of block names")
            chain = [o.strip() for o in chain]
            if block_name and chain[0] != block_name.strip():
                chain = [block_name.strip()] + [o for o in chain if o != block_name.strip()]
        elif block_name and block_name.strip() in self.chains:
            chain = list(self.chains[block_name.strip()]["chain"])
        elif block_name:
            # No fallbacks declared or registered: the primary runs alone,
            # still under the timeout and circuit breaker; the result says
            # there was nothing to fail over to.
            chain = [block_name.strip()]
        else:
            return self._refuse("failover requires 'block' or 'chain'")
        if self.name in chain:
            return self._refuse("a failover chain cannot contain the failover block itself")
        registered_here = {*self.executors.get(block_name or chain[0], {}), *self.chains.get(block_name or "", {}).get("chain", [])}
        if problem := runs_code.refused(o for o in chain if o not in registered_here):
            return self._refuse(problem)

        payload = input_data.get("payload", {})
        step_params = beside.get("params") or {}
        if not isinstance(step_params, dict) or not isinstance(asked_params, dict):
            return self._refuse("params must be an object")
        inside = {name: value for name, value in asked_params.items() if name not in step_params}
        if inside:
            if not isinstance(payload, dict) and payload is not None:
                return self._refuse("params from the request go into the payload, and the payload is no object")
            payload = payload or {}
            twice = next((name for name, value in inside.items() if name in payload and payload[name] != value), None)
            if twice is not None:
                return self._refuse(f"{str(twice)[:60]} is said in the payload and differently in params")
            payload = {**payload, **inside}
        owner = block_name.strip() if block_name else chain[0]
        registered = self.chains.get(owner, {})
        timeout_ms = input_data.get("timeout_ms", registered.get("timeout_ms", self.DEFAULT_TIMEOUT_MS))
        if isinstance(timeout_ms, bool) or not isinstance(timeout_ms, (int, float)) or timeout_ms <= 0:
            return self._refuse("timeout_ms must be a positive number")
        try:
            threshold = int(self._tunable("circuit_breaker_threshold", 1))
            recovery = self._tunable("recovery_timeout", 0)
        except ValueError as exc:
            return self._refuse(str(exc))
        return await self.execute_with_fallback(
            owner, payload, chain=chain, params=step_params,
            timeout_ms=float(timeout_ms), threshold=threshold, recovery=recovery,
        )

    def _executor_for(self, owner: str, option: str):
        """A registered executor, else the sibling block of that name."""
        executor = self.executors.get(owner, {}).get(option)
        if executor is not None:
            return executor, None
        block = self.resolve_block(option)
        if block is None:
            return None, f"block '{option}' not found"
        return block, None

    async def _record(self, option: str, latency_ms: float, success: bool, error_type=None):
        monitoring = self.monitoring_block or self.resolve_block("monitoring")
        if monitoring is None:
            return
        self.monitoring_block = monitoring
        try:
            if option not in getattr(monitoring, "providers", {option: None}):
                await monitoring.execute({"action": "add_provider", "provider": option})
            await monitoring.execute({
                "action": "record_call", "provider": option,
                "latency_ms": round(latency_ms, 2), "success": success,
                "error_type": error_type,
            })
        except Exception as e:  # monitoring is advisory; never fail the call on it
            logger.warning("failover: could not record %s in monitoring: %s: %s",
                           option, type(e).__name__, e)
    
    async def execute_with_fallback(self, block_name: str, payload: Any, chain=None,
                                    params: Optional[Dict] = None,
                                    timeout_ms: Optional[float] = None,
                                    threshold: Optional[int] = None,
                                    recovery: Optional[float] = None) -> Dict:
        """Run the chain in order; the first option that succeeds answers."""
        if chain is None:
            chain_config = self.chains.get(block_name)
            if not chain_config:
                return self._refuse(f"No chain for {block_name}")
            chain = chain_config["chain"]
            timeout_ms = timeout_ms or chain_config.get("timeout_ms", self.DEFAULT_TIMEOUT_MS)
        timeout_ms = timeout_ms or self.DEFAULT_TIMEOUT_MS
        threshold = threshold or int(self.config.get("circuit_breaker_threshold") or 5)
        recovery = float(self.config.get("recovery_timeout") or 60) if recovery is None else recovery
        params = params or {}

        attempts: List[Dict[str, Any]] = []
        for index, option in enumerate(chain):
            now = time.time()
            open_until = (await self.circuits.of(option))["open_until"]
            if open_until > now:
                attempts.append({"option": option, "outcome": "skipped",
                                 "reason": "circuit_open",
                                 "retry_after_s": round(open_until - now, 1)})
                continue
            runner, problem = self._executor_for(block_name, option)
            if runner is None:
                attempts.append({"option": option, "outcome": "unavailable", "reason": problem})
                continue

            started = time.perf_counter()
            error = error_type = None
            result: Any = None
            try:
                if callable(runner) and not hasattr(runner, "execute"):
                    result = await asyncio.wait_for(runner(payload), timeout=timeout_ms / 1000)
                    if isinstance(result, dict) and result_is_refusal(result):
                        error = str(result.get("error") or result.get("reason") or "refused")
                else:
                    envelope = await asyncio.wait_for(
                        runner.execute(payload, dict(params)), timeout=timeout_ms / 1000
                    )
                    result = envelope.get("result") if isinstance(envelope, dict) else envelope
                    if not isinstance(envelope, dict) or envelope.get("status") == "error":
                        inner = result if isinstance(result, dict) else {}
                        error = str(inner.get("error") or inner.get("reason") or "block returned an error")
            except asyncio.TimeoutError:
                error, error_type = f"timeout after {timeout_ms:.0f} ms", "TimeoutError"
            except Exception as exc:  # an executor crash is a failed attempt
                error, error_type = str(exc), type(exc).__name__
            latency_ms = (time.perf_counter() - started) * 1000

            if error is None:
                await self.circuits.closed(option)
                attempts.append({"option": option, "outcome": "success",
                                 "latency_ms": round(latency_ms, 2)})
                await self._record(option, latency_ms, True)
                return {
                    "used": option,
                    "chain": list(chain),
                    "fallbacks": list(chain[1:]),
                    "attempt": index + 1,
                    "failed_over": index > 0,
                    "attempts": attempts,
                    "result": result,
                }

            in_a_row = await self.circuits.failed(option, threshold, recovery)
            attempts.append({"option": option, "outcome": "failed", "error": error,
                             "latency_ms": round(latency_ms, 2),
                             "consecutive_failures": in_a_row})
            await self._record(option, latency_ms, False, error_type or "error")

        return self._refuse(
            "failover_exhausted",
            chain=list(chain),
            fallbacks=list(chain[1:]),
            attempts=attempts,
            last_error=next((a.get("error") or a.get("reason") for a in reversed(attempts)), None),
        )
    
    def health(self) -> Dict[str, Any]:
        """Health check"""
        h = {"name": self.name, "version": self.version}
        h["chains_registered"] = len(self.chains)
        h["chains"] = {k: v["chain"] for k, v in self.chains.items()}
        now = time.time()
        h["open_circuits"] = sorted(k for k, one in self.circuits.state.items() if one["open_until"] > now)
        return h
