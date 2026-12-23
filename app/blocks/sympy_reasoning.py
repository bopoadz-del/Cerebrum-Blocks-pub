"""Sympy Reasoning for the Store. The code is the block's own, in block_registry/sympy_reasoning/bill_check; this class
only gives it the Store's way of being called."""

from typing import Any, Dict

from app.core.universal_base import UniversalBlock
from block_registry.sympy_reasoning.bill_check import answer


class SymPyReasoningBlock(UniversalBlock):
    name = "sympy_reasoning"
    version = "1.2.0"
    description = (
        "Compares each item of a bill with a benchmark cost and with the quantity on the drawings, and works a plain "
        "arithmetic expression: exact variance, z-score and cost impact, with the formulas used"
    )
    layer = 3
    tags = ["domain", "construction", "reasoning", "math", "symbolic", "sympy"]
    requires = []

    default_config = {"variance_threshold_pct": 10.0}

    ui_schema = {
        "input": {
            "type": "json",
            "placeholder": (
                '{"boq_data": [{"item_key": "c30", "quantity": 100, "unit": "m3", "rate": 300}], '
                '"drawing_data": {"c30": {"qty": 130, "unit": "m3"}}, "historical_benchmarks": {"c30": {"avg_cost": 280, "std_dev": 15}}}'
            ),
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "recommendations", "type": "list", "label": "Recommendations"},
                {"name": "variances", "type": "list", "label": "Variances"},
                {"name": "cost_impacts", "type": "list", "label": "Cost Impacts"},
                {"name": "not_compared", "type": "list", "label": "Not compared"},
                {"name": "formulas", "type": "json", "label": "Formulas"},
            ],
        },
        "quick_actions": [
            {"icon": "📊", "label": "Analyze BOQ", "prompt": "Analyze BOQ vs historical benchmarks"},
            {"icon": "⚠️", "label": "Find Variances", "prompt": "Find cost variances above 10%"},
        ],
    }

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        given = {"variance_threshold_pct": self.config.get("variance_threshold_pct", 10.0), **(params or {})}
        return answer(input_data, given)
