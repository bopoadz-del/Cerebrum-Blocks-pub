"""Adaptive Router Block - picks a provider by what was recorded of it

It keeps the results it is told (``record_result``) in a file under DATA_DIR (or ``store_path``), scores each provider on its
success rate, latency and cost, weighs the hour of the week, and now and then tries another one. Arithmetic, no model. What
nobody recorded it does not state: without records an estimate is null. A cost keeps its currency, and costs of two
currencies are never averaged or weighed against each other.
"""

from app.core.universal_base import UniversalBlock
from typing import Dict, Any, List, Optional
from collections import deque, defaultdict
from datetime import datetime
import time
import random


class AdaptiveRouterBlock(UniversalBlock):
    """
    Routing and scoring over the results recorded with it.
    """
    name = "adaptive_router"
    version = "1.0.0"
    description = (
        "Picks a provider by the results recorded with it: success rate, latency and cost, by hour of the week. Records are kept in a "
        "file under DATA_DIR. Without records it says so and gives no estimate; costs keep their currency."
    )
    requires = []
    layer = 2  # Core layer
    tags = ["ai", "optimization", "smart", "routing"]
    
    default_config = {
        "history_window": 100,  # last N requests to learn from
        "exploration_rate": 0.1,  # 10% try new providers
        "min_samples": 10,  # Min samples before trusting score
        "time_aware": True,  # Consider time of day
    }
    keeps = ("history", "provider_scores", "time_patterns", "ab_assignments")
    one_call = True

    ui_schema = {
        'input': {'type': 'json', 'accept': None, 'placeholder': 'Task, quality tier, budget, provider constraints...', 'multiline': True},
        'output': {'type': 'json', 'fields': [{'name': 'result', 'type': 'json', 'label': 'Result'}]},
        'params': [{'name': 'action', 'type': 'select', 'label': 'Action', 'options': ['select_provider', 'record_result', 'get_recommendation', 'forecast_issues', 'get_scores', 'reset_scores', 'ab_test', 'explain_choice'], 'default': 'select_provider'}],
        'quick_actions': [],
    }
    
    def __init__(self, hal_block=None, config: Dict = None):
        super().__init__(hal_block, config)
        # Performance history: provider -> list of results
        self.history: Dict[str, List[Dict]] = defaultdict(list)
        # Provider scores: provider -> score data
        self.provider_scores: Dict[str, Dict] = {}
        # Time patterns: (hour, day) -> provider performance
        self.time_patterns: Dict[tuple, Dict[str, float]] = {}
        # A/B test assignments
        self.ab_assignments: Dict[str, str] = {}
        
    async def process(self, input_data: Dict, params: Dict = None) -> Dict:
        """Execute adaptive routing actions"""
        input_data = {**(input_data if isinstance(input_data, dict) else {}), **{k: v for k, v in (params or {}).items() if v is not None}}
        action = input_data.get("action")
        
        actions = {
            "select_provider": self._select_provider,
            "record_result": self._record_result,
            "get_recommendation": self._get_recommendation,
            "forecast_issues": self._forecast,
            "get_scores": self._get_scores,
            "reset_scores": self._reset_scores,
            "ab_test": self._ab_test,
            "explain_choice": self._explain_choice
        }
        
        if action in actions:
            return await actions[action](input_data)
            
        return {"error": f"Unknown action: {action}", "available": list(actions.keys())}
        
    async def _select_provider(self, data: Dict) -> Dict:
        """Select best provider for a task"""
        task_type = data.get("task")  # "chat", "embed", "image"
        required_quality = data.get("quality", "standard")  # fast, standard, premium
        budget = data.get("budget_cents")  # Cost constraint
        exclude = data.get("exclude", [])  # Providers to exclude
        
        # The product's list; without one, those recorded for the task and the platform's own
        providers = data.get("providers") or self._get_providers_for_task(task_type)
        if not isinstance(providers, list) or not all(isinstance(p, str) and p for p in providers):
            return {"error": "providers must be a list of names"}
        providers = [p for p in providers if p not in exclude]
        
        if not providers:
            return {"error": "No providers available for this task"}
            
        # Exploration: sometimes try non-optimal providers
        if random.random() < self.config["exploration_rate"]:
            selected = random.choice(providers)
            reason = "exploration"
            confidence = 0.5
        else:
            # Exploitation: pick best provider
            scores = []
            
            for provider in providers:
                score_data = self._calculate_provider_score(
                    provider, task_type, required_quality, budget, data.get("currency")
                )
                scores.append((provider, score_data))
                
            # Sort by score
            scores.sort(key=lambda x: x[1]["score"], reverse=True)
            
            selected = scores[0][0]
            confidence = scores[0][1]["confidence"]
            reason = scores[0][1]["reason"]
            
        # Get estimated metrics
        estimates = self._estimate_metrics(selected, task_type)
        
        return {
            "selected_provider": selected,
            "confidence": round(confidence, 2),
            "reason": reason,
            "samples": estimates["samples"],
            "estimated_latency_ms": estimates["latency"],
            # As it was recorded, per recorded result: this block does not know the size of a request.
            "estimated_cost": estimates["cost"],
            "cost_currency": estimates["currency"],
            **({"note": estimates["note"]} if estimates["note"] else {}),
            "fallback_recommended": self._get_fallback(selected, providers)
        }
        
    async def _record_result(self, data: Dict) -> Dict:
        """Record result for learning feedback loop"""
        provider = data.get("provider")
        task_type = data.get("task_type")
        success = data.get("success")
        latency_ms = data.get("latency_ms")
        cost = data.get("cost")
        error = data.get("error")
        
        if not isinstance(provider, str) or not provider:
            return {"error": "provider required"}
        if not isinstance(success, bool):
            return {"error": "success required: true or false; what became of the call is not assumed"}
        for name, value in (("latency_ms", latency_ms), ("cost", cost)):
            if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < float("inf")):
                return {"error": f"{name} must be a number, zero or more"}

        # Create result record
        result = {
            "timestamp": time.time(),
            "provider": provider,
            "task_type": task_type,
            "success": success,
            "latency_ms": latency_ms,
            "cost": cost,
            "currency": str(data["currency"]).strip().upper() if data.get("currency") else None,
            "error": error,
            "hour": datetime.utcnow().hour,
            "day": datetime.utcnow().weekday()
        }
        
        # Add to history
        self.history[provider].append(result)
        
        # Trim history
        max_history = self.config["history_window"]
        if len(self.history[provider]) > max_history:
            self.history[provider] = self.history[provider][-max_history:]
            
        # Update scores
        self._update_provider_score(provider)
        
        # Update time patterns
        if self.config["time_aware"]:
            self._update_time_patterns(result)
            
        return {
            "recorded": True,
            "provider": provider,
            "samples_count": len(self.history[provider])
        }
        
    async def _get_recommendation(self, data: Dict) -> Dict:
        """Get routing recommendation with explanation"""
        task_type = data.get("task")
        
        selection = await self._select_provider(data)
        if "error" in selection:
            return selection
        explanation = await self._explain_choice({
            "provider": selection["selected_provider"],
            "task": task_type
        })
        
        return {
            **selection,
            "explanation": explanation.get("explanation")
        }
        
    async def _forecast(self, data: Dict) -> Dict:
        """Predict problems before they happen"""
        hours_ahead = data.get("hours", 1)
        
        # Look at time patterns
        future_time = datetime.utcnow().hour + hours_ahead
        day = datetime.utcnow().weekday()
        
        predictions = []
        
        for provider, history in self.history.items():
            if len(history) < self.config["min_samples"]:
                continue
                
            # Check historical performance at this time
            time_matches = [
                h for h in history 
                if abs(h["hour"] - (future_time % 24)) <= 1
            ]
            
            if time_matches:
                failure_rate = sum(1 for h in time_matches if not h["success"]) / len(time_matches)
                known = [h["latency_ms"] for h in time_matches if h["latency_ms"] is not None]
                avg_latency = sum(known) / len(known) if known else 0
                
                if failure_rate > 0.1 or avg_latency > 2000:
                    predictions.append({
                        "provider": provider,
                        "predicted_failure_rate": round(failure_rate, 2),
                        "predicted_latency_ms": round(avg_latency, 0) if known else None,
                        "risk_level": "high" if failure_rate > 0.3 else "medium",
                        "confidence": min(len(time_matches) / 20, 1.0)
                    })
                    
        predictions.sort(key=lambda x: x["predicted_failure_rate"], reverse=True)
        
        return {
            "forecast_time": f"+{hours_ahead}h",
            "predictions": predictions,
            "recommendation": "Consider fallback providers" if predictions
            else "No issues seen in the records" if any(len(h) >= self.config["min_samples"] for h in self.history.values())
            else f"Nothing can be said: no provider has {self.config['min_samples']} records",
        }
        
    async def _get_scores(self, data: Dict) -> Dict:
        """Get current provider scores"""
        provider = data.get("provider")
        
        if provider:
            return {
                "provider": provider,
                "score": self.provider_scores.get(provider, {}),
                "samples": len(self.history.get(provider, []))
            }
        else:
            return {
                "providers": {
                    p: {
                        "score": s.get("score", 0),
                        "samples": len(self.history.get(p, []))
                    }
                    for p, s in self.provider_scores.items()
                }
            }
            
    async def _reset_scores(self, data: Dict) -> Dict:
        """Reset learning scores"""
        provider = data.get("provider")
        
        if provider:
            self.provider_scores.pop(provider, None)
            self.history.pop(provider, None)
            for pattern in self.time_patterns.values():
                pattern.pop(provider, None)
            return {"reset": True, "provider": provider}
        else:
            self.provider_scores = {}
            self.history = defaultdict(list)
            self.time_patterns = {}
            return {"reset": True, "all": True}
            
    async def _ab_test(self, data: Dict) -> Dict:
        """A/B test provider assignment"""
        user_id = data.get("user_id")
        test_name = data.get("test_name", "default")
        variants = data.get("variants") or ["A", "B"]
        if not isinstance(variants, list):
            return {"error": "variants must be a list of names"}
        
        # Consistent assignment based on user_id hash
        if user_id:
            import hashlib
            hash_val = int(hashlib.sha256(f"{user_id}:{test_name}".encode()).hexdigest(), 16)
            variant = variants[hash_val % len(variants)]
        else:
            variant = random.choice(variants)
            
        assignment_id = f"{test_name}:{variant}"
        if user_id:
            self.ab_assignments[f"{test_name}:{user_id}"] = assignment_id
        
        return {
            "assigned_variant": variant,
            "test_name": test_name,
            "user_id": user_id,
            "assignment_id": assignment_id
        }
        
    async def _explain_choice(self, data: Dict) -> Dict:
        """Explain why a provider was selected"""
        provider = data.get("provider")
        
        if not provider or provider not in self.provider_scores:
            return {
                "explanation": "No historical data available for this provider",
                "provider": provider
            }
            
        score_data = self.provider_scores[provider]
        history = self.history.get(provider, [])
        
        # Build explanation
        factors = []
        
        metrics = score_data.get("metrics") or {}
        if metrics.get("success_rate", 0) > 0.95:
            factors.append("High reliability (95%+ success rate)")
            
        if metrics.get("avg_latency_ms") is not None and metrics["avg_latency_ms"] < 500:
            factors.append("Low latency (<500ms average)")
            
        # Time pattern
        hour = datetime.utcnow().hour
        time_pattern = self.time_patterns.get((hour, datetime.utcnow().weekday()), {})
        if time_pattern.get(provider, 1.0) < 0.9:
            factors.append(f"Historically slow at {hour}:00")
            
        return {
            "provider": provider,
            "explanation": {
                "score": round(score_data.get("score", 0), 2),
                "factors": factors,
                "samples": len(history),
                "last_used": history[-1]["timestamp"] if history else None
            }
        }
        
    # Helper methods
    def _get_providers_for_task(self, task_type: str) -> List[str]:
        """Get providers that support a task type"""
        # Default providers
        providers = {
            "chat": ["kimi"],
            "embed": ["local"],
            "image": ["stability"]
        }

        recorded = [p for p, h in self.history.items() if any(r["task_type"] == task_type for r in h)]
        return list(dict.fromkeys(providers.get(task_type, [] if recorded else ["kimi"]) + recorded))
        
    def _calculate_provider_score(
        self, 
        provider: str, 
        task_type: str, 
        quality: str, 
        budget: Optional[float],
        currency: Optional[str] = None
    ) -> Dict:
        """Calculate composite score for provider"""
        history = self.history.get(provider, [])
        
        if len(history) < self.config["min_samples"]:
            return {
                "score": 0.5,  # Neutral score for unknown
                "confidence": 0.3,
                "reason": "insufficient_data"
            }
            
        # Calculate metrics
        success_rate = sum(1 for h in history if h["success"]) / len(history)
        latencies = [h["latency_ms"] for h in history if h["latency_ms"] is not None]
        avg_latency = sum(latencies) / len(latencies) if latencies else None
        avg_cost, cost_currency, _ = self._cost(history)
        
        # Base score from success rate
        score = success_rate * 0.5
        
        # Adjust for latency (lower is better)
        latency_score = max(0, 1 - (avg_latency / 5000)) if avg_latency is not None else 0  # 5s = 0 score
        score += latency_score * 0.3
        
        # Adjust for cost if budget constrained: the budget is in cents, so only for a cost in a currency that was said
        weighed = bool(budget) and avg_cost is not None and cost_currency is not None and currency in (None, cost_currency)
        if weighed:
            score += max(0, 1 - avg_cost * 100 / budget) * 0.2
            
        # Time-based adjustment
        if self.config["time_aware"]:
            hour = datetime.utcnow().hour
            day = datetime.utcnow().weekday()
            time_factor = self.time_patterns.get((hour, day), {}).get(provider, 1.0)
            score *= time_factor
            
        # Quality preference
        if quality == "fast":
            score = latency_score * 0.7 + success_rate * 0.3
        elif quality == "premium":
            score = success_rate * 0.8 + latency_score * 0.2
            
        return {
            "score": round(score, 3),
            "confidence": min(len(history) / 100, 1.0),
            "reason": f"success_rate={success_rate:.2f}, latency={'not recorded' if avg_latency is None else f'{avg_latency:.0f}ms'}"
                      + ("" if weighed or not budget else ", budget not weighed: no cost in its currency is recorded"),
            "metrics": {
                "success_rate": round(success_rate, 2),
                "avg_latency_ms": None if avg_latency is None else round(avg_latency, 0),
                "avg_cost": avg_cost,
                "cost_currency": cost_currency
            }
        }
        
    def _update_provider_score(self, provider: str):
        """Update cached score for provider"""
        score_data = self._calculate_provider_score(
            provider, "chat", "standard", None
        )
        self.provider_scores[provider] = score_data
        
    def _update_time_patterns(self, result: Dict):
        """Update time-based performance patterns"""
        hour = result["hour"]
        day = result["day"]
        provider = result["provider"]
        
        key = (hour, day)
        
        if key not in self.time_patterns:
            self.time_patterns[key] = {}
            
        # Calculate multiplier (1.0 = normal, <1.0 = worse)
        if result["success"]:
            if result["latency_ms"] is None:
                return  # nothing measured, nothing learned of the hour
            latency_factor = max(0.5, 1 - (result["latency_ms"] / 2000))
            self.time_patterns[key][provider] = (
                self.time_patterns[key].get(provider, 1.0) * 0.9 + latency_factor * 0.1
            )
        else:
            # Failure reduces score
            self.time_patterns[key][provider] = (
                self.time_patterns[key].get(provider, 1.0) * 0.8
            )
            
    def _estimate_metrics(self, provider: str, task_type: str) -> Dict:
        """The averages of what was recorded; null where nothing was."""
        history = self.history.get(provider, [])
        latencies = [h["latency_ms"] for h in history if h["latency_ms"] is not None]
        cost, currency, note = self._cost(history)
        return {
            "samples": len(history),
            "latency": round(sum(latencies) / len(latencies), 0) if latencies else None,
            "cost": cost,
            "currency": currency,
            "note": note if history else "nothing is recorded of this provider: no estimate",
        }

    @staticmethod
    def _cost(history: List[Dict]) -> tuple:
        """(average cost, its currency, why there is none)."""
        costs = [(h["cost"], h.get("currency")) for h in history if h["cost"] is not None]
        currencies = {c for _, c in costs}
        if len(currencies) > 1:
            return None, None, f"costs are recorded in {', '.join(sorted(str(c or 'no currency') for c in currencies))}: they are not averaged"
        if not costs:
            return None, None, "no cost is recorded"
        return round(sum(v for v, _ in costs) / len(costs), 6), costs[0][1], None if costs[0][1] else "the cost was recorded without a currency"

    def _get_fallback(self, primary: str, providers: List[str]) -> Optional[str]:
        """Get recommended fallback provider"""
        others = [p for p in providers if p != primary]
        if not others:
            return None
            
        # Pick second best
        scores = [(p, self.provider_scores.get(p, {}).get("score", 0)) for p in others]
        scores.sort(key=lambda x: x[1], reverse=True)
        
        return scores[0][0] if scores else None
        
    def health(self) -> Dict:
        h = {"name": self.name, "version": self.version}
        h["providers_tracked"] = len(self.history)
        h["total_samples"] = sum(len(v) for v in self.history.values())
        h["time_patterns_learned"] = len(self.time_patterns)
        return h
