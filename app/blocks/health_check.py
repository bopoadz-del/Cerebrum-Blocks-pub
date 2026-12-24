"""Health Check Block - Deep health checks beyond basic ping

Features:
- Database connectivity tests
- External API health checks
- Disk space and resource monitoring
- Dependency health aggregation
"""

from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
from datetime import datetime
from urllib.parse import urlparse
import time
import asyncio
import logging
from app.core.http_errors import error_kind
from app.core.url_guard import validate_public_url


class HealthCheckBlock(UniversalBlock):
    """
    Deep health checks beyond basic ping.
    Tests database connections, external APIs, disk space.
    """
    name = "health_check"
    version = "1.0.0"
    requires = ["database", "memory", "config"]
    layer = 1
    tags = ["observability", "infra", "reliability", "health"]
    description = (
        "Health on demand: disk space, the database and memory blocks where they are wired, the external addresses in the product's config, and probes. "
        "A probe (http or tcp) is kept in one file under DATA_DIR and really asked at each check. What was not checked is listed and never called healthy. "
        "Nothing runs on its own: the product calls deep_check on its own timer. A probe address that stands only in the request must be a public one."
    )
    keeps = ("probes", "check_history")
    
    default_config = {
        "check_interval": 30,  # seconds
        "deep_check_interval": 300,  # 5 min
        "timeout_per_check": 5,
        "alert_on_failure": True,
        "max_probe_history": 100
    }

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'status', 'type': 'text', 'label': 'Health status'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['ping', 'deep_check', 'check_dependency', 'register_probe', 'unregister_probe', 'get_status', 'get_history', 'simulate_failure'], 'default': 'ping'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.probes: Dict[str, Dict] = {}  # probe_id -> probe config
        self.check_history: List[Dict] = []  # Recent check results
        
    async def _legacy_initialize(self) -> bool:
        """Initialize health checker"""
        print("🏥 Health Check Block initializing...")
        print(f"   Check interval: {self.config['check_interval']}s")
        print(f"   Deep check interval: {self.config['deep_check_interval']}s")
        
        self.initialized = True
        return True
        
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Execute health check actions"""
        beside = params or {}
        data = one_call(input_data, beside)
        data["_target_is_the_product_s"] = beside.get("target") is not None
        data["_probe_named_by_the_product"] = beside.get("probe_id") is not None
        action = data.get("action")
        
        actions = {
            "ping": self._ping,
            "deep_check": self._deep_check,
            "check_dependency": self._check_dependency,
            "register_probe": self._register_probe,
            "unregister_probe": self._unregister_probe,
            "get_status": self._get_status,
            "get_history": self._get_history,
            "simulate_failure": self._simulate_failure
        }
        
        if action in actions:
            return await actions[action](data)
            
        return {"error": f"Unknown action: {action}", "available": list(actions.keys())}
        
    async def _ping(self, data: Dict) -> Dict:
        """Lightweight liveness check"""
        return {
            "status": "alive",
            "timestamp": time.time(),
            "service": "cerebrum-blocks",
            "version": "1.0.0"
        }
        
    async def _deep_check(self, data: Dict) -> Dict:
        """Full system diagnostic"""
        checks = {}
        start_time = time.time()
        
        # Check database
        checks["database"] = await self._check_database()
        
        # Check memory/storage
        checks["memory"] = await self._check_memory()
        
        # Check external APIs
        checks["external_apis"] = await self._check_external_apis()
        
        # Check registered probes
        for probe_id, probe in self.probes.items():
            checks[f"probe:{probe_id}"] = await self._run_probe(probe)
            
        # Check disk space
        checks["disk"] = await self._check_disk()
        
        # Overall health
        not_checked = [k for k, v in checks.items() if v.get("simulated") or v.get("healthy") is None]
        failed = [k for k, v in checks.items() if k not in not_checked and not v.get("healthy")]
        all_healthy = len(failed) == 0
        
        result = {
            "healthy": all_healthy,
            "timestamp": datetime.utcnow().isoformat(),
            "response_time_ms": round((time.time() - start_time) * 1000, 2),
            "checks": checks,
            "failed_checks": failed,
            "not_checked": not_checked,
            "status": "healthy" if all_healthy else "degraded"
        }
        
        # Store in history
        self.check_history.append({
            "timestamp": result["timestamp"],
            "healthy": all_healthy,
            "failed": failed
        })
        
        # Trim history
        if len(self.check_history) > self.config["max_probe_history"]:
            self.check_history = self.check_history[-self.config["max_probe_history"]:]
            
        return result
        
    async def _check_dependency(self, data: Dict) -> Dict:
        """Check health of a specific dependency"""
        dependency = data.get("dependency")
        
        if dependency == "database":
            return await self._check_database()
        elif dependency == "memory":
            return await self._check_memory()
        elif dependency in self.probes:
            return await self._run_probe(self.probes[dependency])
        else:
            return {
                "error": f"Unknown dependency: {dependency}",
                "available": ["database", "memory"] + list(self.probes.keys())
            }
            
    async def _register_probe(self, data: Dict) -> Dict:
        """Register a custom health probe"""
        probe_id = data.get("probe_id")
        name = data.get("name", probe_id)
        check_type = data.get("check_type", "http")  # http, tcp, custom
        target = data.get("target")
        timeout = data.get("timeout", self.config["timeout_per_check"])

        if not probe_id or not target:
            return {"error": "probe_id and target required"}
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not 0 < timeout <= 30:
            return {"error": "timeout must be a number of seconds, at most 30"}
        there = self.probes.get(probe_id)
        if there and not there["public_only"] and not (data["_target_is_the_product_s"] or data["_probe_named_by_the_product"]):
            return {"error": f"probe {probe_id!r} is the product's; a request does not put another in its place"}
        wrong = self._unfit(check_type, str(target), data["_target_is_the_product_s"])
        if wrong:
            return {"error": wrong}
            
        probe = {
            "id": probe_id,
            "name": name,
            "type": check_type,
            "target": target,
            "timeout": timeout,
            "public_only": not data["_target_is_the_product_s"],
            "registered_at": datetime.utcnow().isoformat(),
            "last_check": None,
            "consecutive_failures": 0
        }
        
        self.probes[probe_id] = probe
        
        return {
            "registered": True,
            "probe_id": probe_id,
            "name": name,
            "type": check_type,
            **({"replaced": there["target"]} if there else {}),
        }
        
    async def _unregister_probe(self, data: Dict) -> Dict:
        """Unregister a health probe"""
        probe_id = data.get("probe_id")
        
        if probe_id not in self.probes:
            return {"error": "Probe not found"}
        if not self.probes[probe_id]["public_only"] and not data["_probe_named_by_the_product"]:
            return {"error": f"probe {probe_id!r} is the product's; the product takes it away by naming it beside the input"}

        del self.probes[probe_id]
        
        return {"unregistered": True, "probe_id": probe_id}
        
    async def _get_status(self, data: Dict) -> Dict:
        """Get current health status summary"""
        # Quick check vs deep check
        quick = data.get("quick", True)
        
        if quick:
            # Nothing is asked here: the last deep check is what is known
            last = self.check_history[-1] if self.check_history else None
            return {
                "healthy": last["healthy"] if last else None,
                "last_deep_check": last["timestamp"] if last else None,
                "timestamp": datetime.utcnow().isoformat(),
                "mode": "quick",
                "registered_probes": len(self.probes)
            }
        else:
            return await self._deep_check(data)
            
    async def _get_history(self, data: Dict) -> Dict:
        """Get health check history"""
        limit = data.get("limit", 20)
        
        return {
            "history": self.check_history[-limit:],
            "total_checks": len(self.check_history),
            "uptime_percentage": self._calculate_uptime()
        }
        
    async def _simulate_failure(self, data: Dict) -> Dict:
        """This block can make nothing fail, and says so."""
        return {"error": "nothing was simulated: this block cannot make a component fail"}

    # Helper methods
    @staticmethod
    def _unfit(check_type: Any, target: str, by_the_product: bool) -> Optional[str]:
        """Why this probe cannot be asked, or None."""
        if check_type not in ("http", "tcp"):
            return f"check_type {str(check_type)[:40]!r} cannot be asked; it takes http or tcp"
        address = target if check_type == "http" else f"http://{target}"
        if not address.startswith(("http://", "https://")):
            return "the target of an http probe is an address that starts with http:// or https://"
        try:
            port = urlparse(address).port
            if check_type == "tcp" and not port:
                return "the target of a tcp probe is host:port"
            if not by_the_product:
                validate_public_url(address)
        except ValueError as exc:
            return f"the target cannot be used: {exc}"
        return None

    async def _check_database(self) -> Dict:
        """Check database connectivity"""
        start = time.time()
        
        try:
            if hasattr(self, 'database_block') and self.database_block:
                # Try a simple query
                result = await self.database_block.execute({
                    "action": "health"
                })
                
                return {
                    "healthy": result.get("healthy", result.get("status") == "success"),
                    "response_time_ms": round((time.time() - start) * 1000, 2),
                    "component": "database"
                }
            else:
                return {
                    "healthy": None,
                    "note": "not checked: no database block is wired",
                    "component": "database"
                }
        except Exception as e:
            return {
                "healthy": False,
                "error": str(e), "error_kind": error_kind(e),
                "component": "database"
            }
            
    async def _check_memory(self) -> Dict:
        """Check memory/storage status"""
        try:
            if hasattr(self, 'memory_block') and self.memory_block:
                result = await self.memory_block.execute({
                    "action": "stats"
                })
                
                return {
                    "healthy": result.get("status") != "error",
                    "stats": result,
                    "component": "memory"
                }
            else:
                return {
                    "healthy": None,
                    "note": "not checked: no memory block is wired",
                    "component": "memory"
                }
        except Exception as e:
            return {
                "healthy": False,
                "error": str(e), "error_kind": error_kind(e),
                "component": "memory"
            }
            
    async def _check_external_apis(self) -> Dict:
        """Probe configured endpoints, or say plainly that no probe ran.

        Endpoints come only from config key ``external_apis`` (name -> url).
        Nothing is hardcoded. An empty config is simulated, not healthy.
        """
        endpoints = self.config.get("external_apis") or {}
        if not isinstance(endpoints, dict) or not endpoints:
            return {
                "simulated": True,
                "healthy": False,
                "apis": {},
                "component": "external_apis",
                "note": "external API checks are not configured; no HTTP request was made",
            }

        timeout = min(10.0, float(self.config.get("timeout_per_check") or 5))
        results = {}
        all_healthy = True
        for name, url in endpoints.items():
            results[name] = await self._probe_http(str(name), str(url), timeout)
            if not results[name].get("healthy"):
                all_healthy = False
        return {
            "simulated": False,
            "healthy": all_healthy,
            "apis": results,
            "component": "external_apis",
        }

    async def _probe_http(self, name: str, url: str, timeout: float) -> Dict:
        """One bounded HTTP GET. Failures are logged, never swallowed."""
        logger = logging.getLogger("cerebrum.blocks.health_check")

        def _get() -> int:
            import urllib.error
            import urllib.request

            class _NoRedirect(urllib.request.HTTPRedirectHandler):
                """The address that was allowed is the one that is asked."""

                def redirect_request(self, *args, **kwargs):
                    return None

            req = urllib.request.Request(url, method="GET")
            try:
                with urllib.request.build_opener(_NoRedirect).open(req, timeout=timeout) as resp:
                    return int(resp.status)
            except urllib.error.HTTPError as answered:
                return int(answered.code)

        try:
            status = await asyncio.wait_for(asyncio.to_thread(_get), timeout=timeout + 1)
        except Exception as exc:
            logger.warning(
                "external api probe failed name=%s error=%s",
                name, type(exc).__name__,
            )
            return {
                "healthy": False,
                "url": url,
                "status": None,
                "error": type(exc).__name__,
                "simulated": False,
            }
        return {
            "healthy": 200 <= status < 400,
            "url": url,
            "status": status,
            "simulated": False,
        }
        
    async def _check_disk(self) -> Dict:
        """Check disk space"""
        # In production, use shutil.disk_usage
        import shutil
        
        try:
            usage = shutil.disk_usage("/")
            free_gb = usage.free / (1024**3)
            total_gb = usage.total / (1024**3)
            used_percent = (usage.used / usage.total) * 100
            
            healthy = free_gb > 1.0  # Alert if less than 1GB free
            
            return {
                "healthy": healthy,
                "free_gb": round(free_gb, 2),
                "total_gb": round(total_gb, 2),
                "used_percent": round(used_percent, 1),
                "component": "disk"
            }
        except Exception as e:
            return {
                "healthy": False,
                "error": str(e), "error_kind": error_kind(e),
                "component": "disk"
            }
            
    async def _run_probe(self, probe: Dict) -> Dict:
        """Run a single health probe"""
        start = time.time()
        
        try:
            wrong = self._unfit(probe["type"], probe["target"], not probe.get("public_only", True))
            if wrong:
                raise ValueError(wrong)
            if probe["type"] == "http":
                answer = await self._probe_http(probe["name"], probe["target"], probe["timeout"])
            else:
                host, _, port = probe["target"].rpartition(":")
                _, writer = await asyncio.wait_for(asyncio.open_connection(host.strip("[]"), int(port)), probe["timeout"])
                writer.close()
                answer = {"healthy": True}
            probe["last_check"] = datetime.utcnow().isoformat()
            probe["consecutive_failures"] = 0 if answer["healthy"] else probe["consecutive_failures"] + 1

            return {
                "status": "checked",  # the probe was asked; healthy says what it found
                "healthy": answer["healthy"],
                "http_status": answer.get("status"),
                "failure": answer.get("error"),
                "consecutive_failures": probe["consecutive_failures"],
                "response_time_ms": round((time.time() - start) * 1000, 2),
                "probe_id": probe["id"]
            }

        except Exception as e:
            probe["consecutive_failures"] += 1
            
            return {
                "status": "checked",
                "healthy": False,
                "failure": str(e) or type(e).__name__, "error_kind": error_kind(e),
                "consecutive_failures": probe["consecutive_failures"],
                "probe_id": probe["id"]
            }
            
    def _calculate_uptime(self) -> Optional[float]:
        """Share of the kept checks that were healthy; None when there were none"""
        if not self.check_history:
            return None
            
        healthy_count = sum(1 for h in self.check_history if h.get("healthy"))
        return round((healthy_count / len(self.check_history)) * 100, 2)
        
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["registered_probes"] = len(self.probes)
        h["check_history_length"] = len(self.check_history)
        h["uptime_percentage"] = self._calculate_uptime()
        return h
