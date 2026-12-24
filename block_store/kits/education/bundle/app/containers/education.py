"""Education Container - education domain container v1.0.

Wraps EducationBlockV2 and routes domain actions. Accepts user custom rules
injection through params["custom_rules"].
"""

import logging
from typing import Any, Callable, Dict

from app.containers.base import DomainContainer

logger = logging.getLogger(__name__)


class EducationContainer(DomainContainer):
    """
    Education Container: education document analysis, entity extraction,
    metrics, compliance checks, and risk scoring.
    """

    name = "education"
    version = "1.0"
    description = "Education document analysis, compliance, and risk scoring"
    layer = 3
    tags = ["domain", "container", "education"]
    requires = ["education_v2"]
    one_call = True

    #: The parts of a reading. A narrower action gives its own and leaves the others; what the block says of the reading
    #: itself (what is missing, the sentence behind a score) goes with every part.
    PARTS = ("entities", "metrics", "financials", "compliance_flags", "custom_rule_hits", "risk_scores")

    default_config = {
        "confidence_threshold": 0.85,
    }

    ui_schema = {
        "input": {
            "type": "text",
            "placeholder": "Paste education document text or chain from PDF/OCR...",
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "gpa", "type": "number", "label": "GPA"},
                {"name": "completion_rate", "type": "number", "label": "Completion Rate %"},
                {"name": "retention_rate", "type": "number", "label": "Retention Rate %"},
                {"name": "graduation_rate", "type": "number", "label": "Graduation Rate %"},
                {"name": "academic_risk", "type": "number", "label": "Academic Risk"},
                {"name": "compliance_risk", "type": "number", "label": "Compliance Risk"},
                {"name": "financial_risk", "type": "number", "label": "Financial Risk"},
                {"name": "confidence", "type": "percentage", "label": "Confidence"},
            ],
        },
        "quick_actions": [
            {"icon": "📄", "label": "Analyze Transcript", "prompt": "Analyze this transcript"},
            {"icon": "🎓", "label": "Check FERPA Compliance", "prompt": "Check this document for FERPA compliance"},
            {"icon": "⚠️", "label": "Score Education Risks", "prompt": "Score education risks for this document"},
            {"icon": "🔍", "label": "Extract Courses & Grades", "prompt": "Extract courses and grades from this document"},
        ],
    }

    def get_actions(self) -> Dict[str, Callable]:
        """Return action name → handler mapping."""
        return {
            "analyze": self._analyze,
            "extract_entities": self._extract_entities,
            "calculate_metrics": self._calculate_metrics,
            "check_compliance": self._check_compliance,
            "score_risk": self._score_risk,
            "health": self._health,
        }

    # ------------------------------------------------------------------
    # HANDLERS
    # ------------------------------------------------------------------

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Route by the action, also where the call says everything in its input and nothing beside it."""
        inside = input_data if isinstance(input_data, dict) else {}
        return await super().process(input_data, {**inside, **(params or {})})

    async def _analyze(self, input_data: Any, params: Dict) -> Dict:
        """Run full EducationBlockV2 analysis."""
        block = self._resolve_block("education_v2")
        if block is None:
            return {"status": "error", "error": "%s_v2 block unavailable" % self.name}
        return await block.process(input_data, params)

    async def _extract_entities(self, input_data: Any, params: Dict) -> Dict:
        """Extract education entities only."""
        result = await self._analyze(input_data, params)
        if result.get("status") == "error":
            return result
        return self._only(result, "entities")

    async def _calculate_metrics(self, input_data: Any, params: Dict) -> Dict:
        """Calculate education metrics only."""
        result = await self._analyze(input_data, params)
        if result.get("status") == "error":
            return result
        return self._only(result, "metrics", "financials")

    async def _check_compliance(self, input_data: Any, params: Dict) -> Dict:
        """Check compliance flags only."""
        result = await self._analyze(input_data, params)
        if result.get("status") == "error":
            return result
        return self._only(result, "compliance_flags", "custom_rule_hits")

    async def _score_risk(self, input_data: Any, params: Dict) -> Dict:
        """Score education risks only."""
        result = await self._analyze(input_data, params)
        if result.get("status") == "error":
            return result
        return self._only(result, "risk_scores")

    def _only(self, result: Dict, *parts: str) -> Dict:
        """The asked parts of a reading and all that the block says about it."""
        return {name: value for name, value in result.items() if name in parts or name not in self.PARTS}

    async def _health(self, input_data: Any, params: Dict) -> Dict:
        """Container health check: healthy only where the block that does the reading is there."""
        if self._resolve_block("education_v2") is None:
            return {"status": "error", "error": "education_v2 block unavailable"}
        return {
            "status": "healthy",
            "container": self.name,
            "version": self.version,
        }
