from app.core.one_call import one_call
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
import time
import statistics
from collections import deque
from datetime import datetime, timedelta, timezone
import json

class MonitoringBlock(UniversalBlock):
    """
    Provider leaderboard. Providers are registered, never assumed.
    Call add_provider. No vendor is built in.
    """
    description = (
        "Records the calls made to providers and ranks them by failures and latency, with a formula of its own. Providers and the last 1,000 calls of each are kept "
        "in one file under DATA_DIR. A provider without a recorded call has no score and is not recommended. It reroutes nothing itself."
    )
    keeps = ("providers", "latency_history", "error_history", "uptime_history", "reliability_scores", "calls_recorded")
    
    name = "monitoring"
    version = "1.0.0"
    requires = ["config", "memory"]  # Uses Memory Block for metrics storage
    layer = 2  # Monitoring layer
    tags = ["monitoring", "observability", "core"]
    default_config = {
        "track_providers": [],
        "window_size": 100,
        "prediction_threshold": 0.3
    }
    #: All three are analysis tunables, settable per call.
    call_config_keys = ("track_providers", "window_size", "prediction_threshold")
    #: Raw samples kept per provider; window_size selects how many of the
    #: most recent ones every score and prediction is computed over.
    MAX_HISTORY = 1000
    ACTIONS = ("record_call", "leaderboard", "provider_status", "recommend",
               "health_report", "predictive_failover", "add_provider")
    #: Actions that take no input payload: their work is set by the block's
    #: own state and the call's options (an orchestrated step selecting one
    #: does not consume the previous step's output).
    INPUT_FREE_ACTIONS = ('leaderboard', 'provider_status', 'recommend', 'health_report', 'predictive_failover')

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['record_call', 'leaderboard', 'provider_status', 'recommend', 'health_report', 'predictive_failover', 'add_provider'], 'default': 'record_call'}, {'name': 'track_providers', 'type': 'json', 'label': 'Track Providers', 'default': []}, {'name': 'window_size', 'type': 'number', 'label': 'Window Size', 'default': 100}, {'name': 'prediction_threshold', 'type': 'number', 'label': 'Prediction Threshold', 'default': 0.3}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict[str, Any] = None):
        super().__init__(hal_block, config)
        self.memory_block = None  # Wired by assembler
        
        # Empty until add_provider or track_providers supplies ids. No vendor default.
        self.providers = {}
        
        # provider -> its last calls
        self.latency_history = {}
        self.error_history = {}
        self.uptime_history = {}
        # provider -> how many calls were ever recorded; the histories hold the last of them
        self.calls_recorded = {}

        # Reliability scores (0-100); None until a call is recorded
        self.reliability_scores = {}
        self._register_tracked()
        
        # Auto-routing threshold
        self.degraded_threshold = 70  # Below 70% = avoid
        self.critical_threshold = 40   # Below 40% = emergency only
        
        self.last_leaderboard_update = 0
        self.leaderboard_cache = None
    
    async def _legacy_initialize(self):
        """Initialize monitoring"""
        print("📊 Monitoring Block initialized")
        print("   Tracking:", list(self.providers.keys()))
        print("   Auto-route thresholds: Degraded <70%, Critical <40%")
        return True
    
    @property
    def metrics_window(self) -> int:
        """Samples per provider that scores and predictions are computed over."""
        try:
            size = int(self.config.get("window_size") or 100)
        except (TypeError, ValueError):
            size = 100
        return max(1, min(size, self.MAX_HISTORY))

    def _window(self, history) -> List:
        items = list(history or ())
        return items[-self.metrics_window:]

    def _register_tracked(self) -> Optional[str]:
        """Register every id in track_providers; return a problem, if any."""
        tracked = self.config.get("track_providers") or []
        if isinstance(tracked, str):
            tracked = [tracked]
        if not isinstance(tracked, (list, tuple)):
            return "track_providers must be a list of provider ids"
        for provider_id in tracked:
            if not isinstance(provider_id, str) or not provider_id.strip():
                return "track_providers must be a list of non-empty strings"
            if provider_id.strip() not in self.providers:
                self.add_provider(provider_id)
        return None

    @staticmethod
    def _refuse(message: str) -> Dict[str, Any]:
        return {"status": "error", "error": message}

    def _check_tunables(self) -> Optional[str]:
        size = self.config.get("window_size")
        if isinstance(size, bool) or not isinstance(size, (int, float)) or size < 1:
            return "window_size must be a positive number"
        threshold = self.config.get("prediction_threshold")
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) \
                or not 0 < threshold <= 1:
            return "prediction_threshold must be a number in (0, 1]"
        return self._register_tracked()

    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Monitoring operations"""
        params = params if isinstance(params, dict) else {}
        if input_data is not None and not isinstance(input_data, dict):
            return self._refuse(
                f"input must be an object (got {type(input_data).__name__})"
            )
        input_data = one_call(input_data, params)
        for name in self.call_config_keys:
            if name in input_data and params.get(name) is None:
                return self._refuse(f"{name} is said only in the input; it is the product's to say, beside it")
        action = input_data.get("action")
        if action not in self.ACTIONS:
            return self._refuse(
                f"Unknown action: {action!r}. Valid actions: {', '.join(self.ACTIONS)}"
            )
        problem = self._check_tunables()
        if problem:
            return self._refuse(problem)
        self.leaderboard_cache = None  # tunables may differ per call
        
        if action == "record_call":
            return await self._record_call(input_data)
        elif action == "leaderboard":
            return await self._get_leaderboard()
        elif action == "provider_status":
            return await self._get_provider_status(input_data.get("provider"))
        elif action == "recommend":
            return await self._recommend_provider()
        elif action == "health_report":
            return await self._health_report()
        elif action == "predictive_failover":
            return await self._predictive_analysis()
        elif action == "add_provider":
            info = input_data.get("info") if isinstance(input_data.get("info"), dict) else None
            return self.add_provider(input_data.get("provider"), info)

    def add_provider(self, provider_id: Optional[str], info: Optional[Dict] = None) -> Dict:
        """Register a provider by id. Does not assume a vendor."""
        if not isinstance(provider_id, str) or not provider_id.strip():
            return {"status": "error", "error": "provider id required"}
        provider_id = provider_id.strip()
        meta = {"name": provider_id, "type": "unspecified", "region": "unspecified"}
        if info:
            for key in ("name", "type", "region"):
                if key in info and info[key]:
                    meta[key] = info[key]
        self.providers[provider_id] = meta
        self.reliability_scores.setdefault(provider_id, None)
        self.leaderboard_cache = None
        return {"status": "ok", "provider": provider_id}
    
    async def _record_call(self, data: Dict) -> Dict:
        """Record API call metrics"""
        provider = data.get("provider")
        latency_ms = data.get("latency_ms")
        success = data.get("success")
        error_type = data.get("error_type")
        timestamp = time.time()
        
        if not isinstance(provider, str) or not provider:
            return self._refuse("record_call requires 'provider'")
        if provider not in self.providers:
            return {"status": "error", "error": "Unknown provider", "provider": provider,
                    "hint": "register it with add_provider or track_providers first"}
        if isinstance(latency_ms, bool) or not isinstance(latency_ms, (int, float)) \
                or latency_ms != latency_ms or latency_ms < 0:
            return self._refuse("latency_ms must be a non-negative number")
        if not isinstance(success, bool):
            return self._refuse("success must be true or false")
        
        # Store in memory block for persistence
        if self.memory_block:
            await self.memory_block.process({
                "action": "set",
                "key": f"metrics:{provider}:{int(timestamp)}",
                "value": {
                    "latency": latency_ms,
                    "success": success,
                    "error": error_type,
                    "timestamp": timestamp
                },
                "ttl": 86400  # 24 hour retention
            })
        
        self.calls_recorded[provider] = self._recorded(provider) + 1

        # Update in-memory windows
        for history, value in ((self.latency_history, latency_ms), (self.error_history, 0 if success else 1), (self.uptime_history, 1 if success else 0)):
            history.setdefault(provider, deque(maxlen=self.MAX_HISTORY)).append(value)
        
        # Recalculate reliability score
        await self._calculate_reliability(provider)
        
        return {"recorded": True, "provider": provider}
    
    def _recorded(self, provider: str) -> int:
        """Every call of this provider; records kept before they were counted have at least their histories."""
        return max(self.calls_recorded.get(provider, 0), len(self.latency_history.get(provider) or ()))

    async def _calculate_reliability(self, provider: str):
        """Calculate provider reliability score (0-100)"""
        errors = self._window(self.error_history.get(provider))
        if not errors:
            return
        latencies = self._window(self.latency_history.get(provider))
        uptime = self._window(self.uptime_history.get(provider))
        
        # Error rate (weight: 50%)
        error_rate = sum(errors) / len(errors)
        
        # Latency score (weight: 30%) - optimal is <500ms
        avg_latency = statistics.mean(latencies) if latencies else 0
        latency_score = max(0, 100 - (avg_latency / 10))  # 1000ms = 0 score
        
        # Uptime (weight: 20%)
        uptime_rate = statistics.mean(uptime) if uptime else 1
        
        # Composite score
        reliability = (uptime_rate * 50) + (latency_score * 0.30) + ((1 - error_rate) * 20)
        self.reliability_scores[provider] = round(reliability, 2)
        
        # Invalidate leaderboard cache
        self.leaderboard_cache = None
    
    async def _get_leaderboard(self) -> Dict:
        """Get provider leaderboard - ranked by reliability"""
        # Check cache (refresh every 60s)
        if self.leaderboard_cache and (time.time() - self.last_leaderboard_update) < 60:
            return self.leaderboard_cache
        
        leaderboard = []
        
        for provider_id, info in self.providers.items():
            await self._calculate_reliability(provider_id)
            score = self.reliability_scores[provider_id]
            latencies = self._window(self.latency_history.get(provider_id))
            errors = self._window(self.error_history.get(provider_id))
            
            # Determine status
            if score is None:
                status = "no_calls"
                color = "grey"
            elif score >= 90:
                status = "excellent"
                color = "green"
            elif score >= 70:
                status = "good"
                color = "yellow"
            elif score >= 40:
                status = "degraded"
                color = "orange"
            else:
                status = "critical"
                color = "red"
            
            leaderboard.append({
                "rank": 0,  # Set later
                "provider": provider_id,
                "name": info["name"],
                "type": info["type"],
                "region": info["region"],
                "reliability_score": score,
                "avg_latency_ms": round(statistics.mean(latencies), 2) if latencies else None,
                "error_rate_percent": round(sum(errors) / len(errors) * 100, 2) if errors else None,
                "total_calls": self._recorded(provider_id),
                "calls_scored": len(latencies),  # the last window_size: score, latency and error rate are of these
                "status": status,
                "color": color,
                "recommendation": "no_calls_recorded" if score is None else "use" if score >= 70 else "avoid" if score >= 40 else "emergency_only"
            })
        
        # Sort by reliability score (descending)
        leaderboard.sort(key=lambda x: -1 if x["reliability_score"] is None else x["reliability_score"], reverse=True)
        
        # Assign ranks
        for i, entry in enumerate(leaderboard):
            entry["rank"] = i + 1
        
        # Cache result
        self.leaderboard_cache = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "leaderboard": leaderboard,
            "top_provider": leaderboard[0]["provider"] if leaderboard and leaderboard[0]["total_calls"] else None,
            "auto_route_enabled": False
        }
        self.last_leaderboard_update = time.time()
        
        return self.leaderboard_cache
    
    async def _recommend_provider(self) -> Dict:
        """The provider with the best score among those with recorded calls"""
        leaderboard = (await self._get_leaderboard())["leaderboard"]
        
        if not leaderboard:
            return {
                "recommended": None,
                "confidence": None,
                "status": "error",
                "error": "no providers registered",
                "reason": "no providers registered",
            }
        
        # Find best available provider
        for entry in leaderboard:
            if entry["recommendation"] == "use":
                return {
                    "recommended": entry["provider"],
                    "confidence": entry["reliability_score"],
                    "reason": f"Best reliability at {entry['avg_latency_ms']}ms avg latency",
                    "fallback_sequence": [e["provider"] for e in leaderboard if e["recommendation"] in ["use", "avoid"]]
                }
        
        why = ("no provider meets the use threshold" if any(e["total_calls"] for e in leaderboard)
               else "no call to any provider is recorded")
        return {
            "recommended": None,
            "confidence": None,
            "status": "error",
            "error": why,
            "reason": why,
        }
    
    async def _predictive_analysis(self) -> Dict:
        """Predict potential failures before they happen"""
        predictions = []
        threshold = float(self.config.get("prediction_threshold"))
        
        for provider in self.providers:
            latencies = self._window(self.latency_history.get(provider))
            errors = self._window(self.error_history.get(provider))
            
            if len(latencies) >= 10:
                # Check for degrading trend (increasing latency)
                recent_avg = statistics.mean(latencies[-5:])
                older_avg = statistics.mean(latencies[-10:-5])
                
                if recent_avg > older_avg * 1.5:  # 50% increase
                    predictions.append({
                        "provider": provider,
                        "prediction": "latency_spike",
                        "severity": "medium",
                        "recommendation": f"Preemptively reroute {provider} traffic",
                        "confidence": 75
                    })
                
                # Check error rate trend: the recent error rate reaching
                # prediction_threshold predicts a failure.
                recent = errors[-10:]
                recent_error_rate = sum(recent) / len(recent)
                if recent_error_rate >= threshold:
                    predictions.append({
                        "error_rate": round(recent_error_rate, 3),
                        "threshold": threshold,
                        "provider": provider,
                        "prediction": "impending_failure",
                        "severity": "high",
                        "recommendation": f"Switch {provider} to fallback immediately",
                        "confidence": 85
                    })
        
        return {
            "window_size": self.metrics_window,
            "prediction_threshold": threshold,
            "predictions": predictions,
            "preventive_actions_recommended": len(predictions) > 0,
            "analyzed_at": datetime.now(timezone.utc).isoformat()
        }
    
    async def _health_report(self) -> Dict:
        """Full system health report"""
        lb = await self._get_leaderboard()
        pred = await self._predictive_analysis()
        failing = {p["provider"] for p in pred["predictions"]
                   if p["prediction"] == "impending_failure"}
        usable = [e["provider"] for e in lb["leaderboard"]
                  if e["recommendation"] == "use" and e["provider"] not in failing]
        # A failover needs somewhere to fail over to: a primary and at least
        # one healthy fallback.
        if len(usable) >= 2:
            readiness = "ready"
        elif len(usable) == 1:
            readiness = "no_fallback"
        else:
            readiness = "unavailable"
        if not lb["leaderboard"]:
            overall = "no_providers"
        elif all(e["recommendation"] == "use" for e in lb["leaderboard"]) and not failing:
            overall = "healthy"
        else:
            overall = "degraded"
        return {
            "overall_status": overall,
            "leaderboard": lb,
            "predictions": pred,
            "failover_readiness": readiness,
            "usable_providers": usable,
            "recommendation": await self._recommend_provider()
        }
    
    async def _get_provider_status(self, provider: Optional[str]) -> Dict:
        """Get specific provider status"""
        for name in self.providers:
            await self._calculate_reliability(name)
        if not provider:
            return {"providers": {p: self.reliability_scores[p] for p in self.providers}}
        
        if provider not in self.providers:
            return {"status": "error", "error": "Unknown provider", "provider": provider}
        
        return {
            "provider": provider,
            "reliability_score": self.reliability_scores[provider],
            "metrics": {
                "latency_history": self._window(self.latency_history.get(provider))[-10:],
                "error_history": self._window(self.error_history.get(provider))[-10:]
            }
        }
    
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["providers_tracked"] = len(self.providers)
        h["metrics_retention"] = f"{self.metrics_window} calls per provider"
        h["auto_route_enabled"] = False
        return h
