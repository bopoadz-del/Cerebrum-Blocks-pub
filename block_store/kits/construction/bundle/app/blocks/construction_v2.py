"""Construction Block v2 - reads what a construction text states.

Takes TextContent (from pdf_v2, ocr_v2 ...) or plain text and gives the
quantities written in it, each with its unit and tied to the words beside it
(app/core/quantity_reader.py), the materials it names, and the terms,
activities or requirements of the kind of document.

It reads; it does not estimate. No quantity is worked out from another one, no
steel or concrete is added, and no figure is booked to a trade: what a quantity
is of is said by the words of the text, or left open.
"""

import re
from datetime import datetime, timezone
from typing import Any, Dict, List

from app.core.confidence import assess_extraction_confidence
from app.core.construction_knowledge import ConstructionKnowledge
from app.core.quantity_reader import read_quantities
from app.core.schema_registry import ConstructionAnalysis, TextContent
from app.core.typed_block import TypedBlock

_ck = ConstructionKnowledge()

#: The kinds of document a caller may name. Only the first four add something of their own.
_ANALYSIS_TYPES = ("drawing", "specification", "contract", "schedule", "generic",
                   "ncr", "rfi", "payment", "change_order", "design_review", "risk")


class ConstructionBlockV2(TypedBlock):
    """
    Input: TextContent (extracted document text) or a plain string.
    Output: ConstructionAnalysis:
      measurements          every quantity in the order written: type, value (or low and high), unit, item,
                            raw, context ...
      quantities            the same ones by kind: {"volume": [{"item": "soil", "value": 120, "unit": "m3"}]}
      materials             the materials the text names
      not_read              figures that can be read more than one way, with the reason
      figures_without_unit  figures that carry no unit, with the words beside them
    and what the kind of document adds: clauses and obligations, methods and qa_qc, activities and milestones.
    """
    
    name = "construction_v2"
    version = "2.0"
    description = "Reads the quantities of a construction text, each with its unit and the words it belongs to, and the materials and terms it names"
    layer = 3
    tags = ["domain", "construction", "aec", "v2"]
    requires = []
    
    default_config = {
        "extract_measurements": True,
        "extract_quantities": True,
        "extract_materials": True
    }
    call_config_keys = ("extract_measurements", "extract_quantities", "extract_materials")
    
    # Input: TextContent from pdf_v2, ocr_v2, etc.
    input_schema = TextContent
    
    # Output: ConstructionAnalysis
    output_schema = ConstructionAnalysis
    
    # Type declarations for orchestrator
    accepted_input_types = ["TextContent", "PDFContent"]
    produced_output_types = ["ConstructionAnalysis"]
    
    ui_schema = {
        "input": {
            "type": "text",
            "placeholder": "Paste construction document text or chain from PDF/OCR...",
            "multiline": True
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "measurements", "type": "array", "label": "Quantities as written"},
                {"name": "quantities", "type": "object", "label": "Quantities by kind"},
                {"name": "materials", "type": "array", "label": "Materials named"},
                {"name": "not_read", "type": "array", "label": "Figures not read, with the reason"},
                {"name": "figures_without_unit", "type": "array", "label": "Figures without a unit"},
                {"name": "confidence", "type": "percentage", "label": "Confidence"}
            ]
        },
        "quick_actions": [
            {"icon": "📐", "label": "Read Quantities", "prompt": "Read every quantity in this text with its unit"},
            {"icon": "📊", "label": "List Materials", "prompt": "List the materials this text names"}
        ]
    }
    
    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """
        Main entry point - analyze construction document text.
        
        Input: TextContent dict (or string for backward compatibility)
        Output: ConstructionAnalysis dict
        """
        params = params or {}
        text, refusal = self._extract_text(input_data)
        if refusal:
            return self._refused(refusal)
        analysis_type = params.get("analysis_type")
        if analysis_type is not None and analysis_type not in _ANALYSIS_TYPES:
            return self._refused(f"analysis_type must be one of: {', '.join(_ANALYSIS_TYPES)}")
        most = params.get("max_measurements", 1000)
        if isinstance(most, bool) or not isinstance(most, int) or most < 1:
            return self._refused("max_measurements must be a whole number of 1 or more")
        for flag in self.call_config_keys:
            if not isinstance(self.config.get(flag), bool):
                return self._refused(f"{flag} must be true or false")
        said = analysis_type is not None
        # Without the caller's word the kind is taken from the text's own words. It only adds the parts of
        # that kind (terms, activities ...): the quantities are read whatever it is.
        analysis_type = analysis_type or self._detect_document_type(text)
        read = read_quantities(text)
        found = [{"type": q.pop("kind"), **q} for q in read["quantities"]]
        measurements = found[:most] if self.config.get("extract_measurements") else []

        result = await self._analyze(analysis_type, text, params)
        own = result["quantities"]
        by_kind = self._by_kind(found[:most]) if self.config.get("extract_quantities") else {}
        result.update({"status": "success", "measurements": measurements, "quantities": {**by_kind, **own},
                       "not_read": read["not_read"], "figures_without_unit": read["figures_without_unit"][:most]})
        if not self.config.get("extract_materials"):
            result["materials"] = []
        result["metadata"].update({
            "analysis_type": analysis_type,
            "analysis_type_from": "the caller" if said else "the words of the text",
            "measurement_count": len(found),
            "measurements_left_out": max(0, len(found) - most),
        })
        if not found:
            result["metadata"]["note"] = "The text holds no figure with a unit this block knows."
        report = assess_extraction_confidence(result, expected_fields=["measurements", "materials"])
        result["confidence"], result["confidence_report"] = report["overall"], report
        return result

    async def _analyze(self, analysis_type: str, text: str, params: Dict) -> Dict:
        """What the kind of document adds to its quantities."""
        if analysis_type == "specification":
            result = self._analyze_specification(text)
        elif analysis_type == "contract":
            result = self._analyze_contract(text)
        elif analysis_type == "schedule":
            result = self._analyze_schedule(text)
        else:
            result = {"quantities": {}, "materials": self._extract_materials(text), "metadata": {}}
        result["raw_text"] = text[:2000] if params.get("include_raw") else ""
        result["metadata"]["extracted_at"] = self._timestamp()
        return result

    @staticmethod
    def _by_kind(measurements: List[Dict]) -> Dict[str, List[Dict]]:
        """The same quantities under their kind. Nothing is added up: the text may state one quantity twice."""
        out: Dict[str, List[Dict]] = {}
        for m in measurements:
            kept = {k: m[k] for k in ("item", "value", "low", "high", "unit", "per", "bound", "measure", "sides") if k in m}
            out.setdefault(m["type"], []).append(kept)
        return out
    
    # ─────────────────────────────────────────────────────────────────
    # TEXT EXTRACTION (handles TextContent or plain string)
    # ─────────────────────────────────────────────────────────────────
    
    def _extract_text(self, input_data: Any) -> tuple[str, str]:
        """(the text of a TextContent or a plain string, or why there is none)."""
        if input_data is None or input_data == {}:
            return "", "No text provided"
        text = input_data
        if isinstance(input_data, dict):
            text = input_data["text"] if "text" in input_data else input_data.get("content")
            if text is None:
                return "", "The input holds no text: give {'text': ...}, read from the file with a pdf or ocr block first"
        if not isinstance(text, str):
            return "", f"The text must be text, not {type(text).__name__}"
        return (text, "") if text.strip() else ("", "The text is empty")
    
    def _detect_document_type(self, text: str) -> str:
        """Auto-detect document type from content."""
        text_lower = text[:5000].lower()

        # Procedure-specific documents (checked before generic categories so a
        # contract-shaped NCR isn't mis-classified as a plain contract).
        if any(kw in text_lower for kw in ["non-conformance", "ncr", "disposition", "corrective action"]):
            return "ncr"
        if any(kw in text_lower for kw in ["request for information", "rfi", "technical query"]):
            return "rfi"
        if any(kw in text_lower for kw in ["payment request", "interim payment", "retention", "certified amount"]):
            return "payment"
        if any(kw in text_lower for kw in ["variation order", "request for modification", "rfm", "scope change"]):
            return "change_order"
        if any(kw in text_lower for kw in ["design review", "review comments", "design acceptance", "for comment"]):
            return "design_review"
        if any(kw in text_lower for kw in ["risk register", "probability", "impact", "risk score", "mitigation"]):
            return "risk"

        # Check for drawing indicators
        if any(kw in text_lower for kw in ["drawing", "plan", "elevation", "section", "scale", "dimension"]):
            return "drawing"
        
        # Check for spec indicators
        if any(kw in text_lower for kw in ["specification", "masterformat", "section", "division", "material"]):
            return "specification"
        
        # Check for contract indicators
        if any(kw in text_lower for kw in ["contract", "agreement", "clause", "shall", "party", "terms"]):
            return "contract"
        
        # Check for schedule indicators
        if any(kw in text_lower for kw in ["schedule", "gantt", "milestone", "activity", "duration", "primavera"]):
            return "schedule"
        
        return "generic"
    
    # ─────────────────────────────────────────────────────────────────
    # ANALYSIS METHODS (private - internal use only)
    # ─────────────────────────────────────────────────────────────────
    
    def _analyze_specification(self, text: str) -> Dict:
        """Materials, methods and inspection requirements of a specification."""
        materials = self._extract_materials(text)
        return {
            "quantities": {},
            "materials": materials,
            "methods": self._extract_methods(text),
            "qa_qc": self._extract_qaqc(text),
            "metadata": {"material_count": len(materials)},
        }
    
    def _analyze_contract(self, text: str) -> Dict:
        """Clauses, obligations and money terms of a contract."""
        clauses = self._extract_clauses(text)
        result: Dict[str, Any] = {
            "quantities": self._extract_financial_terms(text),
            "materials": self._extract_materials(text),
            "obligations": self._extract_obligations(text),
            "clauses": clauses,
            "metadata": {"clauses_found": len(clauses)},
        }
        violations = _ck.enforce_critical_rules(text)
        if violations:
            result["rule_violations"] = violations
        return result
    
    def _analyze_schedule(self, text: str) -> Dict:
        """Activities and milestones of a schedule."""
        activities = self._extract_activities(text)
        milestones = self._extract_milestones_from_text(text)
        return {
            "quantities": {"activities": len(activities), "milestones": len(milestones)},
            "materials": self._extract_materials(text),
            "activities": activities,
            "milestones": milestones,
            "metadata": {"activity_count": len(activities)},
        }
    
    # ─────────────────────────────────────────────────────────────────
    # EXTRACTION HELPERS (private)
    # ─────────────────────────────────────────────────────────────────
    
    def _extract_materials(self, text: str) -> List[Dict]:
        """Extract material references from text."""
        materials = []
        material_keywords = [
            "concrete", "steel", "rebar", "brick", "block", "glass", 
            "aluminum", "timber", "insulation", "membrane", "tile",
            "gypsum", "cement", "aggregate", "sand"
        ]
        
        for kw in material_keywords:
            m = self._word(kw, text)
            if m:
                materials.append({"material": kw, "context": text[max(0, m.start() - 50):m.end() + 50]})
        
        return materials[:20]
    
    @staticmethod
    def _word(keyword: str, text: str) -> Any:
        """The keyword as a word of its own: "sand" is not in "thousand", nor "tile" in "textile"."""
        return re.search(rf"\b{keyword}(?:s|es|ed|ing)?\b", text, re.IGNORECASE)
    
    def _extract_methods(self, text: str) -> List[Dict]:
        """Extract construction methods from text."""
        methods = []
        method_keywords = ["pour", "cast", "place", "install", "erect", "frame"]
        
        for kw in method_keywords:
            if self._word(kw, text):
                methods.append({"type": "method", "value": kw})
        
        return methods
    
    def _extract_qaqc(self, text: str) -> List[Dict]:
        """Extract QA/QC requirements from text."""
        qa = []
        if re.search(r'\binspection\b|\bwitness\b|\bhold point\b', text, re.IGNORECASE):
            qa.append({
                "type": "qa_qc",
                "value": "Inspection/witness requirements found"
            })
        return qa
    
    def _extract_clauses(self, text: str) -> List[Dict]:
        """Extract contract clauses from text."""
        clauses = []
        clause_patterns = {
            "payment_terms": r'(?:payment|pay|invoice)[\s\w]{0,50}(?:term|schedule|milestone)',
            "liquidated_damages": r'(?:liquidated damages|ld|delay damages)',
            "retention": r'(?:retention|retainage)',
            "termination": r'(?:terminat|cancel|end)[\s\w]{0,100}(?:notice|for cause)',
        }
        
        for clause_name, pattern in clause_patterns.items():
            matches = list(re.finditer(pattern, text, re.IGNORECASE))
            if matches:
                clauses.append({
                    "type": clause_name,
                    "found": True,
                    "count": len(matches),
                    "example": matches[0].group(0)[:200]
                })
        
        return clauses
    
    def _extract_obligations(self, text: str) -> List[Dict]:
        """Extract contractual obligations from text."""
        obligations = []
        obligation_patterns = [
            (r'(?:contractor|builder)[\s\w]{0,50}(?:shall|must|will)[\s\w]{0,100}(?:\.)', "contractor_obligation"),
            (r'(?:employer|owner|client)[\s\w]{0,50}(?:shall|must|will)[\s\w]{0,100}(?:\.)', "employer_obligation"),
        ]
        
        for pattern, obl_type in obligation_patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                obligations.append({
                    "type": obl_type,
                    "text": match.group(0)
                })
        
        return obligations[:10]
    
    def _extract_financial_terms(self, text: str) -> Dict:
        """Extract financial terms from contract text."""
        terms = {}
        currency = r"[$€£¥]|\b[A-Z]{3}\b"
        value_match = re.search(
            r"(?i:contract\s+(?:value|sum|price|amount))(?i:\s+(?:is|of|shall\s+be))?[\s:]*"
            rf"(?P<before>{currency})?\s*(?P<amount>\d[\d,]*(?:\.\d+)?)(?:\s*(?P<after>{currency}))?", text)
        if value_match:
            terms["contract_value"] = value_match.group("amount").rstrip(",")
            # As written, or None: a currency the text does not name is not assumed.
            terms["contract_value_currency"] = value_match.group("before") or value_match.group("after")
        
        retention_match = re.search(r"(?:retention|retainage)[^\d%.]{0,40}?(\d+(?:\.\d+)?)\s*%", text, re.IGNORECASE)
        if retention_match:
            terms["retention"] = f"{retention_match.group(1)}%"
        
        return terms
    
    def _extract_activities(self, text: str) -> List[Dict]:
        """Extract schedule activities from text."""
        activities = []
        activity_pattern = (r"\b(?:activity|task)\s+(?:no\.?\s*|id\s*)?(?P<id>[A-Z]{0,4}\d+)\b(?P<name>[^\n\d]{0,120}?)"
                            r"(?P<duration>\d+(?:\.\d+)?)\s*(?P<unit>days?|weeks?)\b")
        
        for match in re.finditer(activity_pattern, text, re.IGNORECASE):
            activities.append({
                "id": match.group("id"),
                "name": match.group("name").strip(" \t:,;-–"),
                "duration": match.group("duration"),
                "duration_unit": match.group("unit").lower().rstrip("s"),
                "type": "activity"
            })
        
        return activities
    
    def _extract_milestones_from_text(self, text: str) -> List[Dict]:
        """Extract milestone references from text."""
        milestones = []
        milestone_keywords = ["milestone", "substantial completion", "practical completion", "handover"]
        
        for kw in milestone_keywords:
            if kw in text.lower():
                milestones.append({
                    "type": "milestone",
                    "name": kw
                })
        
        return milestones
    
    def _refused(self, message: str) -> Dict:
        """Nothing was read, and why."""
        return {
            "status": "error",
            "error": message,
            "measurements": [],
            "quantities": {},
            "materials": [],
            "confidence": 0,
            "raw_text": "",
            "metadata": {"error": message, "extracted_at": self._timestamp()}
        }
    
    def _timestamp(self) -> str:
        """Get current ISO timestamp."""
        return datetime.now(timezone.utc).isoformat()
