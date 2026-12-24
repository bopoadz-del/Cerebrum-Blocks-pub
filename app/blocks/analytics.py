"""Analytics Block - Metrics aggregation, reporting, and trend of a metric

Events are kept by the shared base in one file (``store_path`` or DATA_DIR);
without either in memory only. Prices are the product's: a provider whose price
it did not give has an unknown cost, never a cost of nothing. No timer runs.
"""
from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
from collections import defaultdict, deque
import time
import math
import statistics
from datetime import datetime


class AnalyticsBlock(UniversalBlock):
    """
    Analytics Block - Time-series metrics and their trend
    
    Features:
    - Time-series data collection
    - Provider performance tracking
    - Usage analytics
    - Trend of a provider's latency against a limit
    - Cost analysis with the product's prices
    """
    name = "analytics"
    version = "1.0.0"
    requires = ["database", "monitoring"]
    layer = 2  # Core layer
    tags = ["metrics", "reporting", "analytics", "platform"]
    default_config = {
        "retention_hours": 168,  # 7 days
        "prediction_window": 10,  # samples for prediction
        # USD for 1,000 requests of each provider. The product's to give: none is known here.
        "cost_per_1k_requests": {},
    }
    # Said beside the input only.
    call_config_keys = ("retention_hours", "prediction_window", "cost_per_1k_requests")
    keeps = ("time_series", "dropped", "predictions")
    one_call = True
    MOST_EVENTS = 10000  # of one metric

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'JSON payload for the selected action', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['track_event', 'leaderboard', 'usage_report', 'predict_failure', 'cost_analysis', 'get_metrics', 'compare_providers'], 'default': 'track_event'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        self.time_series: Dict[str, deque] = {}
        self.dropped: Dict[str, int] = {}  # events of a metric that are no longer here
        self.predictions: Dict[str, Dict] = {}
        
    async def _legacy_initialize(self) -> bool:
        """Initialize analytics with time-series storage"""
        print("📈 Analytics Block initialized")
        print(f"   Retention: {self.config.get('retention_hours', 168)} hours")

        self.initialized = True
        return True
    
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Handle analytics actions"""
        action = (params or {}).get("action") or (input_data.get("action") if isinstance(input_data, dict) else None)
        input_data = input_data if isinstance(input_data, dict) else {}

        if action == "track_event":
            return await self._track_event(input_data)
        elif action == "leaderboard":
            return await self._provider_leaderboard(input_data)
        elif action == "usage_report":
            return await self._usage_analytics(input_data)
        elif action == "predict_failure":
            return await self._predictive_analysis(input_data)
        elif action == "cost_analysis":
            return await self._cost_analysis(input_data)
        elif action == "get_metrics":
            return await self._get_metrics(input_data)
        elif action == "compare_providers":
            return await self._compare_providers(input_data)
            
        return {"error": f"Unknown action: {action}"}
    
    async def _track_event(self, data: Dict) -> Dict:
        """Track time-series event"""
        metric_name = data.get("metric")
        value = data.get("value")
        tags = data.get("tags", {})
        timestamp = data.get("timestamp", time.time())
        
        if not metric_name or value is None:
            return {"error": "metric and value required"}
        for name, number in (("value", value), ("timestamp", timestamp)):
            if isinstance(number, bool) or not isinstance(number, (int, float)) or not math.isfinite(number):
                return {"error": f"{name} must be a number"}
        
        event = {
            "timestamp": timestamp,
            "value": value,
            "tags": tags
        }
        
        series = self.time_series.setdefault(metric_name, deque())
        series.append(event)
        oldest = time.time() - self.config.get("retention_hours", 168) * 3600
        while len(series) > 1 and (len(series) > self.MOST_EVENTS or series[0]["timestamp"] < oldest):
            series.popleft()
            self.dropped[metric_name] = self.dropped.get(metric_name, 0) + 1

        return {"tracked": True, "metric": metric_name, "timestamp": timestamp}
    
    async def _provider_leaderboard(self, data: Dict) -> Dict:
        """Generate provider performance leaderboard"""
        monitoring_data = await self._monitoring("leaderboard")
        if monitoring_data is None:
            return {"error": "the leaderboard is made of the monitoring block's records, and none is wired here"}
        providers = monitoring_data.get("leaderboard", [])
        
        # Enrich with cost data
        cost_map = self.config.get("cost_per_1k_requests", {})
        
        enriched = []
        for provider in providers:
            name = provider.get("name", "unknown").lower()
            cost = cost_map.get(name)

            # Calculate value score (reliability / cost)
            reliability = provider.get("reliability_score", 0)
            value_score = None if cost is None else reliability / (cost + 0.01)  # Avoid div by zero

            enriched.append({
                **provider,
                "cost_per_1k": cost,
                "value_score": None if value_score is None else round(value_score, 2),
                "recommendation": self._get_recommendation(reliability, cost)
            })
        
        # Sort by value score
        enriched.sort(key=lambda x: (x["value_score"] is not None, x["value_score"] or 0), reverse=True)

        return {
            "cost_unknown_for": [p.get("name") for p in enriched if p["cost_per_1k"] is None],
            "leaderboard": enriched,
            "generated_at": datetime.utcnow().isoformat(),
            "criteria": "value_score (reliability / cost)"
        }
    
    async def _monitoring(self, action: str) -> Optional[Dict]:
        """What the wired monitoring block answers, or None when there is none."""
        block = getattr(self, "monitoring_block", None) or self.get_dep("monitoring")
        if not block:
            return None
        told = await block.execute({"action": action})
        return told["result"] if isinstance(told.get("result"), dict) else told

    def _get_recommendation(self, reliability: float, cost: Optional[float]) -> str:
        """Get recommendation based on reliability and cost"""
        if cost is None:
            return "Cost unknown - give its price in cost_per_1k_requests"
        if reliability > 95 and cost < 0.50:
            return "🏆 Best Value - Use as default"
        elif reliability > 90:
            return "✅ Reliable - Good for production"
        elif cost < 0.30:
            return "💰 Budget - Use for non-critical"
        else:
            return "⚠️ Expensive - Use sparingly"
    
    async def _usage_analytics(self, data: Dict) -> Dict:
        """Generate usage analytics report"""
        period = data.get("period", "24h")
        
        # Parse period
        hours = self._parse_period(period)
        since = time.time() - (hours * 3600)
        
        # Aggregate metrics
        metrics = {}
        for metric_name, events in self.time_series.items():
            recent = [e for e in events if e["timestamp"] > since]
            if recent:
                values = [e["value"] for e in recent]
                metrics[metric_name] = {
                    "count": len(values),
                    "sum": sum(values),
                    "avg": round(statistics.mean(values), 2),
                    "min": min(values),
                    "max": max(values),
                    "p95": round(self._percentile(values, 95), 2) if len(values) > 1 else values[0],
                    "earliest": recent[0]["timestamp"],
                    **({"events_no_longer_kept": self.dropped[metric_name]} if self.dropped.get(metric_name) else {}),
                }

        # Get from monitoring
        health_data = await self._monitoring("health_report")
        
        return {
            "period": period,
            "metrics": metrics,
            "health": health_data,
            "generated_at": datetime.utcnow().isoformat()
        }
    
    async def _predictive_analysis(self, data: Dict) -> Dict:
        """Predict failures based on trend analysis"""
        provider = data.get("provider")
        if not isinstance(provider, str) or not provider:
            return {"error": "provider required: whose latency is asked about"}
        window = data.get("window", self.config.get("prediction_window", 10))
        
        # Get recent latency/error data
        metric_name = f"{provider}_latency"
        events = list(self.time_series.get(metric_name, []))
        
        if len(events) < window:
            return {"error": f"Not enough data for {provider} (need {window}, have {len(events)})"}
        
        # Simple linear regression for trend
        recent = events[-window:]
        values = [e["value"] for e in recent]
        
        # Calculate trend
        trend = self._calculate_trend(values)
        
        # Predict next value
        next_value = values[-1] + trend
        
        # Calculate confidence
        volatility = statistics.stdev(values) if len(values) > 1 else 0
        confidence = max(0, 1 - (volatility / (statistics.mean(values) + 0.001)))
        
        # Determine risk level
        threshold = data.get("threshold")
        if isinstance(threshold, bool) or not isinstance(threshold, (int, float)) or threshold <= 0:
            return {"error": "threshold required: the latency, in the unit it was recorded in, that is too high for the product"}
        risk = "low"
        if next_value > threshold * 1.5:
            risk = "critical"
        elif next_value > threshold:
            risk = "high"
        elif trend > 0:
            risk = "medium"
        
        prediction = {
            "provider": provider,
            "current_avg": round(statistics.mean(values), 2),
            "predicted_next": round(next_value, 2),
            "trend": "increasing" if trend > 0 else "decreasing",
            "risk_level": risk,
            "threshold": threshold,
            "from_events": len(recent),
            "confidence": round(confidence, 2),
            "recommendation": self._get_prediction_recommendation(risk, provider)
        }
        
        self.predictions[provider] = prediction
        
        return prediction
    
    def _calculate_trend(self, values: List[float]) -> float:
        """Simple trend calculation"""
        if len(values) < 2:
            return 0
        # Average change
        changes = [values[i] - values[i-1] for i in range(1, len(values))]
        return statistics.mean(changes)
    
    def _get_prediction_recommendation(self, risk: str, provider: str) -> str:
        """Get recommendation based on prediction"""
        if risk == "critical":
            return f"🚨 Switch from {provider} immediately - predicted failure"
        elif risk == "high":
            return f"⚠️  Consider failover from {provider}"
        elif risk == "medium":
            return f"👀 Monitor {provider} closely"
        else:
            return f"✅ {provider} is stable"
    
    async def _cost_analysis(self, data: Dict) -> Dict:
        """Analyze costs across providers"""
        period = data.get("period", "30d")
        hours = self._parse_period(period)
        
        # The metric <provider>_requests holds how many requests each event stands for
        provider_usage = defaultdict(float)
        not_counted = []

        for metric_name, events in self.time_series.items():
            if metric_name.endswith("_requests") and metric_name != "_requests":
                provider = metric_name[:-len("_requests")]
                recent = [e for e in events if e["timestamp"] > time.time() - hours * 3600]
                provider_usage[provider] += sum(e["value"] for e in recent)
            elif "request" in metric_name:
                not_counted.append(metric_name)

        # Calculate costs
        cost_map = self.config.get("cost_per_1k_requests", {})
        breakdown = []
        total_cost = 0
        unknown = []

        for provider, count in provider_usage.items():
            cost_per_1k = cost_map.get(provider)
            cost = None if cost_per_1k is None else (count / 1000) * cost_per_1k
            if cost is None:
                unknown.append(provider)
            else:
                total_cost += cost

            breakdown.append({
                "provider": provider,
                "requests": int(count) if count == int(count) else count,
                "cost_per_1k": cost_per_1k,
                "total_cost": None if cost is None else round(cost, 4)
            })
        
        # Sort by cost
        breakdown.sort(key=lambda x: x["total_cost"] or 0, reverse=True)

        # A sum without one of its parts is no total.
        return {
            "period": period,
            "total_cost_usd": None if unknown else round(total_cost, 4),
            "known_cost_usd": round(total_cost, 4),
            "cost_unknown_for": unknown,
            "breakdown": breakdown,
            "counted": "the values of the metrics named <provider>_requests",
            **({"metrics_not_counted": sorted(not_counted)} if not_counted else {}),
            "projected_monthly": None if unknown else round(total_cost * (720 / hours), 2),  # 720 hours in 30 days
            "generated_at": datetime.utcnow().isoformat()
        }
    
    async def _get_metrics(self, data: Dict) -> Dict:
        """Get raw metrics"""
        metric_name = data.get("metric")
        since = data.get("since", time.time() - 3600)  # 1 hour default
        
        if metric_name:
            events = [e for e in self.time_series.get(metric_name, []) 
                     if e["timestamp"] > since]
            return {
                "metric": metric_name,
                "since": since,
                "count": len(events),
                "count_of_all_kept": len(self.time_series.get(metric_name, [])),
                "data": events
            }
        
        # Return all metrics summary
        return {
            "metrics": list(self.time_series.keys()),
            "counts": {k: len(v) for k, v in self.time_series.items()}
        }
    
    async def _compare_providers(self, data: Dict) -> Dict:
        """Compare providers by the prices the product gave"""
        providers = data.get("providers")
        if not isinstance(providers, list) or not providers or not all(isinstance(p, str) for p in providers):
            return {"error": "providers required: a list of the names to compare"}

        comparison = {}
        for provider in providers:
            provider_data = {}
            
            # Get data from monitoring
            health = await self._monitoring("health_report")
            if health is not None:
                provider_data["health"] = health
            
            # Get cost
            cost_map = self.config.get("cost_per_1k_requests", {})
            provider_data["cost_per_1k"] = cost_map.get(provider, cost_map.get(provider.lower()))
            
            comparison[provider] = provider_data
        
        unknown = [p for p, d in comparison.items() if d["cost_per_1k"] is None]
        return {
            "comparison": comparison,
            "metrics_considered": ["cost"],
            "cost_unknown_for": unknown,
            "winner": None if unknown else self._determine_winner(comparison),
            **({"why_no_winner": "a price is not known: give it in cost_per_1k_requests"} if unknown else {}),
        }
    
    def _determine_winner(self, comparison: Dict) -> str:
        """The cheapest; its price is all that is compared"""
        return min(comparison, key=lambda p: comparison[p]["cost_per_1k"])
    
    def _parse_period(self, period: str) -> int:
        """Parse period string to hours"""
        if not isinstance(period, str) or not period[:-1].isdecimal() or period[-1] not in "hdm" or int(period[:-1]) < 1:
            raise ValueError(f"period {str(period)[:20]!r} is not one: 24h, 7d or 3m (months of 30 days)")
        if period.endswith("h"):
            return int(period[:-1])
        elif period.endswith("d"):
            return int(period[:-1]) * 24
        return int(period[:-1]) * 24 * 30
    
    def _percentile(self, values: List[float], p: float) -> float:
        """Calculate percentile"""
        sorted_vals = sorted(values)
        k = (len(sorted_vals) - 1) * p / 100
        f = int(k)
        c = f + 1 if f + 1 < len(sorted_vals) else f
        return sorted_vals[f] + (k - f) * (sorted_vals[c] - sorted_vals[f])
    
    def health(self) -> Dict:
        """Analytics health"""
        h = {"name": self.name, "version": self.version}
        h["metrics_tracked"] = len(self.time_series)
        h["total_events"] = sum(len(v) for v in self.time_series.values())
        return h
