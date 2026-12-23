"""Recommendation block: findings from measured rows, the gravest first.

The whole code is the block's own folder, ``block_registry/recommendation_template/kadvise``, which is what a product
copies. This class gives it the Store's way of being called.
"""

import os
from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.recommendation_template.kadvise import SAME, TAKES, answer


class RecommendationTemplateBlock(UniversalBlock):
    name = "recommendation_template"
    version = "1.0.0"
    description = "Judges measured rows (cost, delay, tests, safety, carbon) and lists the findings, the gravest first; what to do is said by the operator's rules file"
    layer = 3
    tags = ["domain", "construction", "recommendations", "analytics", "reporting"]
    requires = []
    server_words = ()  # a word it does not know is refused, the server's too
    takes = (*TAKES, *(name for names in SAME for name in names))

    default_config = {
        "max_recommendations": 20,
        "include_action_items": True,
        "custom_rules_env": "RECOMMENDATION_RULES_PATH",
    }

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": '{"variance_data": [{"item": "concrete_c30", "variance_pct": 18.5, "cost_impact_usd": 42000}]}',
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "recommendation_text", "type": "text", "label": "Recommendation"},
                {"name": "severity", "type": "text", "label": "Severity"},
                {"name": "action_items", "type": "list", "label": "Actions from your rules"},
            ],
        },
        "quick_actions": [
            {"icon": "📋", "label": "Analyze Variances", "prompt": "Generate recommendations from variance data"},
            {"icon": "⚠️", "label": "Critical Only", "prompt": "Show only critical recommendations"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        data, refusal = self.input_object(input_data, "give {'variance_data': [{'item': ..., 'variance_pct': ...}]}")
        if refusal:
            return {"status": "error", "error": refusal}
        rules_path = os.environ.get(self.config.get("custom_rules_env") or "RECOMMENDATION_RULES_PATH", "")
        return answer(data, params, rules_path, self.config.get("max_recommendations", 20), self.config.get("include_action_items", True))
