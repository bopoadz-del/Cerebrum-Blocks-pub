"""Aviation Block v2 - TypedBlock implementation

This is the v2 implementation that:
- Extends TypedBlock instead of UniversalContainer
- Accepts TextContent input (from pdf_v2, ocr_v2, etc.)
- Outputs AviationAnalysis type
- Has a single process() entry point instead of action routing
- Internal methods are private (_ prefixed)
- Uses deterministic regex + math, no LLM calls, no external APIs
"""

import re
from typing import Any, Dict, List, Optional

from app.core.domain_block_v2 import DomainBlockV2
from app.core import document_facts as df
from app.core.schema_registry import TextContent, AviationAnalysis
from app.core.aviation_types import RiskScore

from app.core.aviation_knowledge import AviationKnowledge, COMPLIANCE_KEYWORDS
from app.core.http_errors import error_kind

_rk = AviationKnowledge()


class AviationBlockV2(DomainBlockV2):
    """
    Aviation Block v2 - TypedBlock implementation for aviation document analysis.

    Input: TextContent (extracted document text)
    Output: AviationAnalysis (entities, metrics, compliance flags, risk scores)
    """

    name = "aviation_v2"
    version = "2.0"
    description = "Aviation document analysis with typed input/output"
    layer = 3
    tags = ["domain", "aviation", "v2"]
    requires = []

    default_config = {
        "confidence_threshold": 0.85,
    }

    input_schema = TextContent
    output_schema = AviationAnalysis

    accepted_input_types = ["TextContent", "PDFContent"]
    produced_output_types = ["AviationAnalysis"]

    ui_schema = {
        "input": {
            "type": "text",
            "placeholder": "Paste aviation document text...",
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "utilization_rate", "type": "number", "label": "Utilization %"},
                {"name": "dispatch_reliability", "type": "number", "label": "Dispatch Reliability %"},
                {"name": "on_time_performance", "type": "number", "label": "OTP %"},
                {"name": "fuel_burn_per_hour", "type": "number", "label": "Fuel Burn / hr"},
                {"name": "airworthiness_risk", "type": "number", "label": "Airworthiness Risk"},
                {"name": "operational_risk", "type": "number", "label": "Operational Risk"},
                {"name": "maintenance_risk", "type": "number", "label": "Maintenance Risk"},
                {"name": "confidence", "type": "percentage", "label": "Confidence"},
            ],
        },
        "quick_actions": [
            {"icon": "📄", "label": "Analyze Maintenance Log", "prompt": "Analyze this maintenance log"},
            {"icon": "✈️", "label": "Check EASA Compliance", "prompt": "Check this document for EASA compliance"},
            {"icon": "⚠️", "label": "Score Aviation Risks", "prompt": "Score aviation risks for this document"},
            {"icon": "🔍", "label": "Extract Aircraft & Hours", "prompt": "Extract aircraft and hours from this document"},
        ],
    }

    # ------------------------------------------------------------------
    # MAIN ENTRY POINT
    # ------------------------------------------------------------------
    # DOCUMENT VOCABULARY (labels only; values are read from the document)
    # ------------------------------------------------------------------

    FACT_METRICS = {
        # Aircraft utilisation is block (flight) hours per aircraft per day;
        # the block computes it from the period's hours, the fleet and the
        # period's days (see _calculate_utilization).
        "utilization_rate": {"labels": ["utilization", "utilisation", "utilization rate", "utilisation rate",
                                        "aircraft utilization", "aircraft utilisation", "fleet utilization",
                                        "fleet utilisation", "average daily utilization",
                                        "average daily utilisation", "daily utilization", "daily utilisation"],
                             "kind": "number"},
        # Technical dispatch reliability: departures without a technical
        # delay or cancellation, as a share of departures.
        "dispatch_reliability": {"labels": ["dispatch reliability", "technical dispatch reliability",
                                            "operational reliability", "tdr"], "kind": "percent",
                                 "inputs": {"dispatched_flights": {"labels": ["dispatched flights",
                                                                              "flights dispatched"], "kind": "number"},
                                            "scheduled_flights": {"labels": ["scheduled flights", "scheduled departures",
                                                                             "flights scheduled"], "kind": "number"}}},
        "on_time_performance": {"labels": ["on-time performance", "on time performance", "otp",
                                           "on-time departures", "on-time arrivals", "punctuality"], "kind": "percent",
                                "inputs": {"on_time": {"labels": ["on-time flights", "flights on time",
                                                                  "on-time departures (count)", "departed on time",
                                                                  "flights departed on time", "arrived on time",
                                                                  "flights arrived on time", "operated on time",
                                                                  "flights operated on time"], "kind": "number"},
                                           "total": {"labels": ["scheduled flights", "total flights", "flights operated",
                                                                "departures", "scheduled departures",
                                                                "departures operated", "scheduled sectors",
                                                                "sectors flown"], "kind": "number"}}},
        "mtbf": {"labels": ["mtbf", "mean time between failures", "mtbur", "mean time between unscheduled removals"],
                 "kind": "number",
                 "inputs": {"total_hours": {"labels": ["flight hours", "operating hours", "total hours",
                                                       "fleet hours"], "kind": "number"},
                            "failures": {"labels": ["failures", "unscheduled removals", "component failures"],
                                         "kind": "number"}}},
        "mttr": {"labels": ["mttr", "mean time to repair"], "kind": "number"},
        "fuel_burn_per_hour": {"labels": ["fuel burn per hour", "fuel burn", "average fuel burn", "fuel flow"],
                               "kind": "number",
                               "inputs": {"total_fuel": {"labels": ["fuel uplift", "total fuel", "fuel used",
                                                                    "fuel consumed", "trip fuel", "fuel burned",
                                                                    "fuel burnt", "fuel uplifted"], "kind": "number"},
                                          "flight_hours": {"labels": ["flight time", "flight hours", "block time",
                                                                      "block hours", "hours flown"],
                                                           "kind": "number", "min_score": 2,
                                                           "near": ["block hours", "flight hours"]}}},
        "payload_utilization": {"labels": ["payload utilization", "payload utilisation", "load factor",
                                           "passenger load factor", "cargo load factor"], "kind": "percent",
                                "inputs": {"actual_payload": {"labels": ["actual payload", "payload"],
                                                              "kind": "number"},
                                           "max_payload": {"labels": ["maximum payload", "max payload"],
                                                           "kind": "number"}}},
        "lease_rate_factor": {"labels": ["lease rate factor", "lrf"], "kind": "percent",
                              "inputs": {"monthly_lease": {"labels": ["monthly rent", "monthly lease rate",
                                                                      "monthly lease rental", "basic rent"],
                                                           "kind": "currency"},
                                         "aircraft_value": {"labels": ["aircraft value", "purchase price",
                                                                       "appraised value", "agreed value"],
                                                            "kind": "currency"}}},
        "total_time": {"labels": ["total time", "tt", "airframe total time", "total time since new", "tsn",
                                  "total flight hours"], "kind": "number"},
        "total_cycles": {"labels": ["total cycles", "cycles since new", "csn", "total landings"], "kind": "number"},
        "time_since_overhaul": {"labels": ["time since overhaul", "tso", "time since shop visit", "tssv"],
                                "kind": "number"},
        # cancellations as a share of scheduled flights (a count of
        # cancellations is not a rate)
        "cancellation_rate": {"labels": ["cancellation rate", "cancellation %", "cancellations %",
                                         "cancellation factor"], "kind": "percent",
                              "formula": "_extract_cancellation_rate",
                              "inputs": {"cancellations": {"labels": ["cancellations", "cancelled flights",
                                                                      "flights cancelled", "total cancellations",
                                                                      "cancelled", "cancelled departures",
                                                                      "departures cancelled", "cancelled sectors",
                                                                      "sectors cancelled"],
                                                           "kind": "count", "min_score": 2},
                                         "scheduled": {"labels": ["scheduled flights", "scheduled departures",
                                                                  "flights scheduled", "scheduled sectors"],
                                                       "kind": "count", "min_score": 2}}},
    }

    FACT_IDENTIFIERS = (
        ("aircraft_registration",
         r"\b(?i:registration|reg\.|tail(?:\s+(?:no\.?|number))?|aircraft)\s*(?i:mark|no\.?|number)?\s*[:#]?\s*"
         r"((?:N\d{1,5}[A-HJ-NP-Z]{0,2})|(?:[A-Z]{1,2}|\d[A-Z])-[A-Z0-9]{3,5})\b", None),
        ("aircraft_registration", r"\b((?:G|D|F|C|I|M|EI|VH|ZK|9V|9H|9M|9A|9K|A6|A7|A9C|A4O|HB|OE|OO|PH|SE|LN|OY|OH|"
                                  r"EC|CS|SX|TC|VT|B|JA|HL|HS|RP|PK|XA|XB|XC|PP|PR|PT|PS|LV|CC|HK|YV|OB|HP|TG|TI|"
                                  r"ZS|5Y|5H|5N|ET|SU|CN|7T|4X|SP|OK|OM|HA|YR|LZ|UR|RA|EW|ER|UP|4K|4L|EK|EP|AP|S2|"
                                  r"9N|4R|XU|VN|ZP|CX|S5|YU|TF|LX|9G|HZ|JY|OD|YI|YK|ST|5A|TS|7O|EY|EX|EZ|4O|ES|YL|LY|"
                                  r"VP|VQ|V8|P4|A2|3B|D2|5R|ZA)"
                                  r"-(?=[A-Z0-9]{0,4}[A-Z])[A-Z0-9]{3,5})\b", None),
        ("aircraft_registration", r"\b(B-\d{4,5})\b", None),
        # US / Mexico-style marks have no hyphen: N512SW, N9375G (no I or O)
        ("aircraft_registration", r"(?<![\w-])(N[1-9]\d{0,4}[A-HJ-NP-Z]{0,2})(?![\w-])", df.n_number_ok),
        ("flight_number", r"\bFlight\s*(?:No\.?|Number|#)?\s*[:#]?\s*([A-Z0-9]{2}\s?\d{1,4}[A-Z]?)\b", None),
        ("msn", r"\b(?:MSN|Manufacturer'?s Serial Number|Airframe S/N)\s*[:#]?\s*(\d{3,6})\b", None),
        ("esn", r"\b(?:ESN|Engine Serial Number|Engine S/N)\s*[:#]?\s*([A-Z0-9-]{4,12})\b", None),
        ("part_number", r"\b(?:P/N|Part\s*(?:No\.?|Number))\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{3,20})\b", None),
        ("serial_number", r"\b(?:S/N|Serial\s*(?:No\.?|Number))\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{2,20})\b", None),
        ("airworthiness_directive", r"\b(?:AD|Airworthiness Directive)\s*(?:No\.?)?\s*[:#]?\s*((?:19|20)\d{2}-\d{2,4}(?:-\d{2})?R?\d?)\b", None),
        ("icao_airport", r"\b(?:ICAO|Departure|Arrival|Destination|Origin|From|To|Airport)\s*[:(]?\s*([A-Z]{4})\b(?=\s*[)/,\n]|\s)", None),
        ("mel_item", r"\b(?:MEL|CDL)\s*(?:item|ref(?:erence)?)?\s*[:#]?\s*(\d{2}-\d{2}(?:-\d{2}){0,2}[A-Z]?)\b", None),
        ("work_order_number", r"\b(?:W/?O|Work\s*Order|Job\s*Card|Task\s*Card)\s*(?:No\.?|Number|#)?\s*[:#]?\s*"
                       r"((?=[A-Z0-9-]*\d)[A-Z0-9][A-Z0-9-]{3,15}[A-Z0-9])\b", None),
        ("licence_number", r"\b(?i:licen[cs]e|AME|LAME|B1|B2|A&P)\s*(?:No\.?|Number|#)?\s*[:#]?\s*"
                           r"((?=[A-Z0-9-]*\d)[A-Z][A-Z0-9-]{3,15}\d)\b", None),
        ("approval_reference", r"\b([A-Z]{2,3}\.(?:145|147|66|MG|CAO|CAMO|21G|21J)\.[A-Z]?\d{2,6})\b", None),
    )

    FACT_ROLES = (
        "operator", "owner", "lessor", "lessee", "maintenance organisation", "maintenance organization",
        "approved maintenance organisation", "mro", "camo", "manufacturer", "captain", "pilot in command",
        "commander", "first officer", "co-pilot", "inspector", "certifying staff", "certifying engineer",
        "licensed engineer", "accountable manager", "auditor", "lead auditor", "customer", "repair station",
    )

    CONCLUSION_RULES = (
        {"category": "unairworthy", "label": "Not airworthy / grounded",
         "patterns": [r"\b(?:is|was|declared|remains) (?:not airworthy|unairworthy)\b", r"\baircraft on ground\b",
                      r"\b(?:is|was|remains) grounded\b", r"\bnot released to service\b", r"\bAOG\b"]},
        {"category": "level_1_finding", "label": "Level 1 finding",
         "patterns": [r"(?<!no )\blevel 1 (?:finding|non-?conformit)", r"(?<!no )\blevel one finding"]},
        {"category": "level_2_finding", "label": "Level 2 finding",
         "patterns": [r"(?<!no )\blevel 2 (?:finding|non-?conformit)", r"(?<!no )\blevel two finding"]},
        {"category": "released_to_service", "label": "Released to service",
         "patterns": [r"\b(?:considered )?ready for release to service\b", r"\bcertificate of release to service\b",
                      r"\breleased to service\b", r"\breturn(?:ed)? to service\b", r"\bairworthiness release\b"]},
        {"category": "airworthy", "label": "Airworthy",
         "patterns": [r"\b(?:is|was|found|considered|remains) airworthy\b", r"\bcertificate of airworthiness (?:is|was) "
                      r"(?:issued|valid|renewed)\b", r"\bairworthiness review certificate (?:is|was) (?:issued|extended)\b"]},
        {"category": "no_findings", "label": "No findings",
         "patterns": [r"\bno (?:level 1 or level 2 )?findings\b", r"\bno (?:non-?conformities|discrepancies) (?:were )?(?:found|raised|identified)\b"]},
    )

    CONCLUSION_FLAGS = (
        ("deferred_defect", r"\b(?:deferred defect|MEL item|deferred under MEL|carried forward)\b"),
        ("ad_overdue", r"\b(?:AD|airworthiness directive)s? (?:is |are )?overdue\b"),
        ("incident", r"\b(?:serious incident|incident report|occurrence report)\b"),
    )

    # ------------------------------------------------------------------

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """Main entry point - analyze aviation document text."""
        params = params or {}

        text = self._extract_text(input_data)
        if not text:
            return self._empty_analysis("No text provided")

        custom_rules = params.get("custom_rules") or params.get("rules")
        if custom_rules:
            _rk.set_custom_rules(custom_rules)

        document_type = params.get("document_type") or params.get("analysis_type") or self._detect_document_type(text)

        if document_type == "maintenance_log":
            return await self._analyze_maintenance_log(text, params)
        if document_type == "flight_manual":
            return await self._analyze_flight_manual(text, params)
        if document_type == "minimum_equipment_list":
            return await self._analyze_minimum_equipment_list(text, params)
        if document_type == "incident_report":
            return await self._analyze_incident_report(text, params)
        if document_type == "training_record":
            return await self._analyze_training_record(text, params)
        if document_type == "dispatch_release":
            return await self._analyze_dispatch_release(text, params)
        if document_type == "lease_agreement":
            return await self._analyze_lease_agreement(text, params)
        if document_type == "airworthiness_directive":
            return await self._analyze_airworthiness_directive(text, params)

        return await self._analyze_generic(text, params)

    # ------------------------------------------------------------------
    # TEXT EXTRACTION
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # DOCUMENT TYPE DETECTION
    # ------------------------------------------------------------------

    def _detect_document_type(self, text: str) -> str:
        """Auto-detect aviation document type from content."""
        text_lower = text[:5000].lower()

        if any(kw in text_lower for kw in ['maintenance', 'check', 'inspection', 'ad', 'sb', 'component', 'tsn', 'tso', 'overhaul']):
            return "maintenance_log"
        if any(kw in text_lower for kw in ['afm', 'poh', 'limitation', 'performance', 'weight and balance', 'v-speed', 'emergency procedure']):
            return "flight_manual"
        if any(kw in text_lower for kw in ['mel', 'cdl', 'inoperative', 'placard', 'dispatch condition', 'repair interval']):
            return "minimum_equipment_list"
        if any(kw in text_lower for kw in ['incident', 'accident', 'ntsb', 'occurrence', 'asrs', 'safety report', 'near miss']):
            return "incident_report"
        if any(kw in text_lower for kw in ['training', 'certificate', 'type rating', 'recurrent', 'sim', 'lpc', 'opc', 'check ride']):
            return "training_record"
        if any(kw in text_lower for kw in ['dispatch', 'flight plan', 'weather', 'notam', 'fuel', 'alternate', 'etops', 'mel item']):
            return "dispatch_release"
        if any(kw in text_lower for kw in ['dry lease', 'wet lease', 'acmi', 'lease rate', 'redelivery', 'maintenance reserve', 'utilization']):
            return "lease_agreement"
        if any(kw in text_lower for kw in ['ad', 'airworthiness directive', 'compliance', 'repetitive inspection', 'terminating action']):
            return "airworthiness_directive"

        return "generic"

    # ------------------------------------------------------------------
    # ANALYSIS METHODS (private)
    # ------------------------------------------------------------------

    async def _analyze_maintenance_log(self, text: str, params: Dict) -> Dict:
        """Analyze maintenance log text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "maintenance_log"
        return self._finalize_result(result, params)

    async def _analyze_flight_manual(self, text: str, params: Dict) -> Dict:
        """Analyze flight manual text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "flight_manual"
        return self._finalize_result(result, params)

    async def _analyze_minimum_equipment_list(self, text: str, params: Dict) -> Dict:
        """Analyze minimum equipment list text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "minimum_equipment_list"
        return self._finalize_result(result, params)

    async def _analyze_incident_report(self, text: str, params: Dict) -> Dict:
        """Analyze incident report text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "incident_report"
        return self._finalize_result(result, params)

    async def _analyze_training_record(self, text: str, params: Dict) -> Dict:
        """Analyze training record text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "training_record"
        return self._finalize_result(result, params)

    async def _analyze_dispatch_release(self, text: str, params: Dict) -> Dict:
        """Analyze dispatch release text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "dispatch_release"
        return self._finalize_result(result, params)

    async def _analyze_lease_agreement(self, text: str, params: Dict) -> Dict:
        """Analyze lease agreement text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "lease_agreement"
        return self._finalize_result(result, params)

    async def _analyze_airworthiness_directive(self, text: str, params: Dict) -> Dict:
        """Analyze airworthiness directive text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "airworthiness_directive"
        return self._finalize_result(result, params)

    async def _analyze_generic(self, text: str, params: Dict) -> Dict:
        """Generic analysis for unknown document types."""
        result = self._build_analysis(text, params)
        result["document_type"] = "generic"
        return self._finalize_result(result, params)

    # ------------------------------------------------------------------
    # BUILDERS
    # ------------------------------------------------------------------

    def _build_analysis(self, text: str, params: Dict) -> Dict:
        """Run all extraction passes and return a working dict."""
        entities = {
            "aircraft_registrations": self._extract_aircraft_registrations(text),
            "serial_numbers": self._extract_serial_numbers(text),
            "engine_models": self._extract_engine_models(text),
            "part_numbers": self._extract_part_numbers(text),
            "flight_hours": self._extract_flight_hours(text),
            "airports": self._extract_airports(text),
            "crew_names": self._extract_crew_names(text),
            "operators": self._extract_operators(text),
        }
        metrics = {
            "utilization_rate": self._extract_utilization_rate(**params.get("utilization_rate", {})),
            "dispatch_reliability": self._extract_dispatch_reliability(**params.get("dispatch_reliability", {})),
            "cancellation_rate": self._extract_cancellation_rate(**params.get("cancellation_rate", {})),
            "on_time_performance": self._extract_on_time_performance(**params.get("on_time_performance", {})),
            "mtbf": self._extract_mtbf(**params.get("mtbf", {})),
            "mttr": self._extract_mttr(**params.get("mttr", {})),
            "fuel_burn_per_hour": self._extract_fuel_burn_per_hour(**params.get("fuel_burn_per_hour", {})),
            "payload_utilization": self._extract_payload_utilization(**params.get("payload_utilization", {})),
            "lease_rate_factor": self._extract_lease_rate_factor(**params.get("lease_rate_factor", {})),
        }
        compliance_flags = {
            "easa": self._check_easa(text),
            "faa_part_121": self._check_faa_part_121(text),
            "icao_sms": self._check_icao_sms(text),
            "etops": self._check_etops(text),
            "carbon_offsetting": self._check_carbon_offsetting(text),
        }
        risk_scores = {
            "airworthiness_risk": self._score_airworthiness_risk(text),
            "operational_risk": self._score_operational_risk(text),
            "maintenance_risk": self._score_maintenance_risk(text),
            "financial_risk": self._score_financial_risk(text),
            "reputational_risk": self._score_reputational_risk(text),
            "overall_risk": self._compute_overall_risk(text),
        }
        custom_rule_hits = _rk.check_custom_rules(text)

        facts = self._document_facts(text)
        period_hours = self._period_hours(text, facts["key_figures"])
        if period_hours is not None:
            # the period's hours as a labelled figure ("Block hours: 1,204.5")
            entities["flight_hours"] = self._deduplicate_entities(entities["flight_hours"] + [{
                "type": "flight_hours",
                "value": str(int(period_hours["value"])) if float(period_hours["value"]).is_integer()
                else str(period_hours["value"]),
                "confidence": 0.85,
                "context": period_hours.get("context") or period_hours.get("raw"),
                "metadata": {"unit": "hours", "label": period_hours.get("label")},
            }])
        self._document_rates(text, facts["key_figures"], metrics, params)
        metrics = self._document_metrics(text, facts["key_figures"], metrics, params)

        return self._attach_facts({
            "document_type": "unknown",
            "entities": entities,
            "metrics": metrics,
            "financials": {},
            "compliance_flags": compliance_flags,
            "risk_scores": risk_scores,
            "custom_rule_hits": custom_rule_hits,
            "text": text,
            "raw_text": text[:2000] if params.get("include_raw") else "",
            "metadata": {
                "extracted_at": self._timestamp(),
                "entity_count": sum(len(v) for v in entities.values()),
                "metric_count": sum(1 for v in metrics.values() if v and v.get("value") not in (None, [], "")),
                "aircraft_type": self._extract_aircraft_type(text),
            },
        }, facts)

    def _extract_aircraft_type(self, text: str) -> Optional[str]:
        """Best-effort extraction of aircraft type."""
        pattern = r"(?:aircraft type|aircraft_type)[:\s]+([A-Z][A-Za-z0-9\s&.,-]{2,60})"
        for match in re.finditer(pattern, text, re.IGNORECASE):
            return match.group(1).strip()
        return None

    # ------------------------------------------------------------------
    # ENTITY EXTRACTION (private)
    # ------------------------------------------------------------------

    def _extract_aircraft_registrations(self, text: str) -> List[Dict]:
        """Extract aircraft registrations from text."""
        found = []
        for match in re.finditer(r"\b(N\d{1,5}[A-Z]{1,2}|[A-Z]-[A-Z]{4})\b", text, re.IGNORECASE):
            value = next((g for g in match.groups() if g is not None), None)
            if value:
                found.append({
                    "type": "aircraft_registrations",
                    "value": value.strip(),
                    "confidence": 0.85,
                    "context": text[max(0, match.start() - 20):match.end() + 20],
                })
        # marks in every national format ("ZK-MPA", "5Y-KQM", "B-30EL")
        for mark in df.extract_identifiers(text, self.FACT_IDENTIFIERS).get("aircraft_registration") or []:
            at = text.find(mark)
            found.append({
                "type": "aircraft_registrations",
                "value": mark,
                "confidence": 0.85,
                "context": text[max(0, at - 20):at + len(mark) + 20] if at >= 0 else mark,
            })
        return self._deduplicate_entities(found)

    def _extract_serial_numbers(self, text: str) -> List[Dict]:
        """Extract serial numbers from text."""
        found = []
        for match in re.finditer(r"(?:msn|serial number|line number)\s*#?\s*(\d{4,6})", text, re.IGNORECASE):
            value = next((g for g in match.groups() if g is not None), None)
            if value:
                found.append({
                    "type": "serial_numbers",
                    "value": value.strip(),
                    "confidence": 0.85,
                    "context": text[max(0, match.start() - 20):match.end() + 20],
                })
        return self._deduplicate_entities(found)

    def _extract_engine_models(self, text: str) -> List[Dict]:
        """Extract engine models from text."""
        found = []
        for match in re.finditer(r"\b(CFM56|V2500|GE90|Trent|PW4000|CF6|LEAP|GEnx)\b", text, re.IGNORECASE):
            value = next((g for g in match.groups() if g is not None), None)
            if value:
                found.append({
                    "type": "engine_models",
                    "value": value.strip(),
                    "confidence": 0.85,
                    "context": text[max(0, match.start() - 20):match.end() + 20],
                })
        return self._deduplicate_entities(found)

    def _extract_part_numbers(self, text: str) -> List[Dict]:
        """Extract part numbers from text."""
        found = []
        for match in re.finditer(r"(?:part number|ipc reference|cmm reference)\s*#?\s*([A-Z0-9\-]{5,15})", text, re.IGNORECASE):
            value = next((g for g in match.groups() if g is not None), None)
            if value:
                found.append({
                    "type": "part_numbers",
                    "value": value.strip(),
                    "confidence": 0.85,
                    "context": text[max(0, match.start() - 20):match.end() + 20],
                })
        return self._deduplicate_entities(found)

    def _extract_flight_hours(self, text: str) -> List[Dict]:
        """Hours and cycles the document states ("24,512 FH", "15,880 cycles",
        "1,204.5 flight hours"), with the whole number, thousands included."""
        found = []
        for match in re.finditer(r"(?<![\d.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
                                 r"(flight hours|block hours|fh|bh|cycles|fc|landings)\b"
                                 r"(?![ \t]*(?:/[ \t]*(?:day|d)\b|per[ \t]+(?:aircraft[ \t]+(?:per[ \t]+)?)?day\b|"
                                 r"a[ \t]+day\b|each[ \t]+day\b|daily\b))", text, re.IGNORECASE):
            if df._year_of_period(text, match.start(1)):
                continue  # "in 2031 flight hours rose": the year names the period
            found.append({
                "type": "flight_hours",
                "value": match.group(1).replace(",", ""),
                "confidence": 0.85,
                "context": text[max(0, match.start() - 20):match.end() + 20],
                "metadata": {"unit": match.group(2)},
            })
        found.extend(self._prose_flight_hours(text))
        return self._deduplicate_entities(found)

    def _extract_airports(self, text: str) -> List[Dict]:
        """Extract airports from text."""
        found = []
        # Airport codes are uppercase IATA/ICAO; require an explicit
        # airport-context keyword so prose words ("THE", "FORM") never
        # become airport entities (survey cluster finding).
        for match in re.finditer(r"\b([A-Z]{3,4})\b(?=\s+(?:airport|international))", text):
            value = next((g for g in match.groups() if g is not None), None)
            if value:
                found.append({
                    "type": "airports",
                    "value": value.strip(),
                    "confidence": 0.85,
                    "context": text[max(0, match.start() - 20):match.end() + 20],
                })
        return self._deduplicate_entities(found)

    _CREW_ROLES = ("captain", "first officer", "pilot in command", "pilot", "co-pilot", "flight engineer",
                   "cabin crew", "senior cabin crew", "purser", "commander", "mechanic", "engineer",
                   "certifying staff", "certifying engineer", "inspector", "pic", "sic", "f/o")

    def _extract_crew_names(self, text: str) -> List[Dict]:
        """Crew names after their role ("Captain: Lena Moritz", "F/O R. Patel"),
        each read up to the end of the name -- not into the next role or field."""
        found = []
        roles = "|".join(re.escape(r) for r in sorted(self._CREW_ROLES, key=len, reverse=True))
        for match in re.finditer(rf"(?<![\w/])(?i:{roles})(?![\w/])[ \t]*[\-:–]?[ \t]*", text):
            name = df.read_name(text, match.end(), max_words=4, extra_stops=self._CREW_ROLES)
            if not name or len(name) < 3:
                continue
            if name.isupper() and len(name.split()) > 1 and not re.search(r"[:\-–]", match.group(0)):
                continue  # a heading in capitals ("CAPTAIN TRAINING RECORD"), not a name
            found.append({
                "type": "crew_names",
                "value": name,
                "confidence": 0.85,
                "context": text[max(0, match.start() - 20):match.end() + len(name) + 20],
                "metadata": {"role": match.group(0).strip(" \t:-–").lower()},
            })
        return self._deduplicate_entities(found)

    def _extract_operators(self, text: str) -> List[Dict]:
        """Operators, airlines, lessors and MROs named after their role, read
        up to the end of the organisation's name."""
        found = []
        for match in re.finditer(r"\b(?i:operator|airline|carrier|mro|lessor|owner)\b[ \t]*[\-:–]?[ \t]*(?=[A-Z])",
                                 text):
            name = df.read_organisation(text, match.end())
            if not name or len(name) < 2:
                continue
            found.append({
                "type": "operators",
                "value": name,
                "confidence": 0.85,
                "context": text[max(0, match.start() - 20):match.end() + len(name) + 20],
            })
        return self._deduplicate_entities(found)

    # ------------------------------------------------------------------
    # METRICS & FORMULA EXTRACTION (private)
    # ------------------------------------------------------------------

    _PERIOD_HOURS = {"labels": ["block hours", "flight hours", "hours flown", "fleet block hours",
                                "fleet flight hours", "revenue block hours", "revenue hours", "airborne hours",
                                "flying hours"], "kind": "number", "min_score": 2,
                     "near": ["block hours", "flight hours", "hours flown"]}
    _FLEET = {"labels": ["fleet size", "number of aircraft", "aircraft in fleet", "aircraft in service",
                         "fleet count", "average aircraft in service", "operating fleet", "fleet",
                         "average fleet", "no of aircraft"], "kind": "count", "min_score": 2}
    _TECH_DELAYS = {"labels": ["technical delays", "tech delays", "technical delay", "delays technical"],
                    "kind": "count", "min_score": 2}
    _TECH_CANCELLATIONS = {"labels": ["technical cancellations", "tech cancellations", "technical cancellation",
                                      "cancellations technical"], "kind": "count", "min_score": 2}
    _DEPARTURES = {"labels": ["scheduled departures", "revenue departures", "departures", "scheduled flights",
                              "flights operated", "sectors flown", "total departures", "total flights"],
                   "kind": "count", "min_score": 2}

    _AIRCRAFT_NOUN = (r"(?:aircraft|airframes?|air(?:planes?)|aeroplanes?|planes|jets|freighters|turboprops|"
                      r"helicopters|tails)")
    #: A type designator in the plural: "ATR 72s", "Q400s", "A320neos".
    _PLURAL_TYPE = r"(?-i:(?=[A-Za-z0-9-]*\d)[A-Z0-9][A-Za-z0-9-]*?['’]?s)\b"
    _FLEET_COUNT = r"(?P<n>\d{1,4}|" + df.COUNT_WORD + r")"
    #: How reports state the size of the fleet in running text, most
    #: explicit first.
    _FLEET_PROSE = (
        # "a fleet of 14", "fleet size stood at 14", "the fleet comprised 23 aircraft"
        re.compile(r"(?i)\bfleet(?:\s+size)?\s+(?:of|was|is|stood at|comprised|comprises|comprising|consisted of|"
                   r"consists of|consisting of|numbered|numbers|totall?ed|grew to|remained at|reached|=|:)\s+"
                   r"(?:approximately\s+|about\s+|some\s+|an average of\s+)?" + _FLEET_COUNT + r"\b(?![-/.]\d)"),
        # "its 6-aircraft fleet", "a twelve aircraft fleet"
        re.compile(r"(?i)\b" + _FLEET_COUNT + r"[- ]" + _AIRCRAFT_NOUN + r"[- ]fleet\b"),
        # "14 ATR 72-600 aircraft in service", "11 aircraft were operated"
        re.compile(r"(?i)(?<![\w.,-])" + _FLEET_COUNT + r"\s+(?:[A-Z0-9][\w/-]*\s+){0,3}?" + _AIRCRAFT_NOUN +
                   r"\s+(?:in (?:service|the fleet|operation)|on (?:strength|the aoc|the register|the certificate)|"
                   r"were (?:operated|in service|active|flown)|operat(?:ed|ing))\b"),
        # "operated 14 ATR 72-600 aircraft", "the airline's 11 Boeing 737 freighters"
        re.compile(r"(?i)(?:\b(?:operat(?:ed|es|ing)|flew|flies|fly|deploy(?:ed|s)?|utili[sz](?:ed|es))\s+"
                   r"(?:with\s+)?(?:its\s+|their\s+|our\s+|a\s+total\s+of\s+)?|\b(?:its|their|our)\s+|['’]s\s+)"
                   r"(?:entire\s+|whole\s+)?" + _FLEET_COUNT + r"\s+(?:[A-Z0-9][\w/-]*\s+){0,3}?(?:" + _AIRCRAFT_NOUN +
                   r"\b|" + _PLURAL_TYPE + r")"),
    )

    def _fleet_in_prose(self, text: str) -> Optional[float]:
        """The number of aircraft in the fleet as the report states it in a
        sentence ("operated a fleet of 14", "its 6-aircraft fleet", "the
        fleet comprised twenty-three aircraft"), or None."""
        for rx in self._FLEET_PROSE:
            for m in rx.finditer(text):
                if df._starts_date(text, m.start("n")):
                    continue
                n = df.count_value(m.group("n"))
                if n:
                    return float(n)
        return None

    # -- utilisation stated in running text -------------------------------
    #: A number of hours: "212.5 flight hours", "148 hours", "84.0 hrs",
    #: "61 FH". The qualifier (flight / block / ...) marks flying time by
    #: itself; a bare "hours" needs a flying verb in its sentence.
    _HOURS_NUM = re.compile(
        r"(?<![\w.,/-])(?P<v>\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)[ \t]*"
        r"(?:(?P<q>flight|block|flying|airborne|revenue)[ \t]+)?(?P<u>hours?|hrs?\.?|h|fh|bh)(?![\w-])",
        re.IGNORECASE)
    #: "... per day", "/day", "a day", "each day", "daily", "per aircraft per day"
    _PER_DAY = re.compile(
        r"\A[ \t]*(?:(?:/|per|a|an|each|every)[ \t]*(?P<ac1>(?:aircraft|airframe|tail)[ \t]*(?:/|per|a|each)[ \t]*)?"
        r"(?:calendar[ \t]+|operating[ \t]+)?day\b|daily\b|per[ \t]+(?P<ac2>aircraft|airframe|tail)[ \t]+daily\b)",
        re.IGNORECASE)
    #: Verbs that make a bare number of hours time in the air.
    _FLYING_VERB = re.compile(
        r"(?i)\b(?:fl(?:ew|own|ies|y|ying)|logg(?:ed|ing)|accumulat(?:ed|ing)|clock(?:ed|ing)|amass(?:ed|ing)|"
        r"airborne|utili[sz](?:ed|ation|isation))\b")
    #: Hours that are not flying time in the period: work and ground time,
    #: intervals, limits and delays.
    _NOT_FLYING_BEFORE = re.compile(
        r"(?i)\b(?:man|labou?r|maintenance|duty|rest|work(?:ing)?|repair|downtime|ground|training|simulator|"
        r"sim|shop|inspection|delay(?:ed)?|late|turnaround|interval|every|within|after|before|limit|took|lasted)"
        r"[\s-]*(?:of\s+|for\s+|by\s+|time\s+|hours?\s+)?(?:about\s+|approximately\s+|some\s+|nearly\s+)?$")
    _NOT_FLYING_AFTER = re.compile(
        r"(?i)\A[\s.]*(?:of\s+(?:maintenance|work|labou?r|delay|downtime|ground|rest|training|repair|inspection)\b|"
        r"(?:late|behind|delay(?:ed)?|ago|before|after|later|earlier|prior|notice|since|tsn|tso|tsr|"
        r"remaining|left|until|overdue|interval|limit|man|labou?r)\b|to\s+go\b)")
    _HOURS_FLOWN_AFTER = re.compile(r"(?i)\A[ \t]+(?:were\s+|was\s+|have\s+been\s+|had\s+been\s+)?"
                                    r"(?:flown|logged|accumulated)\b")
    #: The length of the period a sentence speaks of: "over 30 days",
    #: "across fourteen days", "a period of 30 days", "a 21-day deployment".
    _SPAN_DAYS = re.compile(
        r"(?i)\b(?:over|across|during|in|for|within|throughout|spanning|covering)\s+(?:the\s+|a\s+|this\s+|that\s+)?"
        r"(?:(?:time\s+)?(?:period|span|window)\s+of\s+)?(?:(?:past|last|first|previous|following)\s+)?"
        r"(?P<n>\d{1,4}|" + df.COUNT_WORD + r")\s+(?:calendar\s+|consecutive\s+|operating\s+|flying\s+|reporting\s+)?"
        r"days?\b(?!\s+(?:before|after|later|earlier|ago|notice|prior|overdue|late))"
        r"|\b(?P<n2>\d{1,4}|" + df.COUNT_WORD + r")[- ]day\s+(?:[a-z]+\s+){0,2}?"
        r"(?:period|window|month|stretch|span|deployment|contract|campaign|cycle|programme|program|season|"
        r"detachment|charter|lease|trial|tour|operation)\b")
    #: Phrasings that say one aircraft flew the hours: "our sole E175",
    #: "the company's single PC-12", "one aircraft", "a lone King Air".
    _ONE_AIRCRAFT = re.compile(
        r"(?i)\b(?:single|sole|only|lone|one)\s+(?:[\w/-]+\s+){0,4}?"
        r"(?:aircraft|airframe|aeroplane|airplane|plane|jet|helicopter|freighter|turboprop|tail)\b(?!s)"
        r"|(?:\b(?:its|their|our|the|his|her)|['’]s)\s+(?:only|sole|single|lone)\s+[A-Z0-9]")
    #: A singular named type as the subject: "The King Air 350 logged",
    #: "the Cessna 208B (VH-...) accumulated" -- a capitalised name with a
    #: model designator, not followed by a plural or a fleet word.
    _NAMED_TYPE = re.compile(
        r"(?:^|(?<=\s))(?i:the|this|that|our|its|their|a|an)\s+"
        r"(?:(?:[A-Z][\w'’-]*\s+){1,3}?(?=[A-Z0-9-]*\d)|(?=[A-Za-z-]*\d)(?=[0-9-]*[A-Z]))"
        r"[A-Z0-9][A-Za-z0-9-]*(?:\s+[A-Z][a-z]+){0,2}\b(?!['’]?s\b)"
        r"(?!\s+(?i:fleet|family|series|aircraft|airframes|jets|planes|types?|operators?|variants?|and|or)\b)"
        r"(?!\s*&)")
    #: Words that put a per-day figure of hours on aircraft.
    _AIRCRAFT_CONTEXT = re.compile(
        r"(?i)\b(?:aircraft|airframes?|aeroplanes?|airplanes?|planes?|jets?|helicopters?|freighters?|turboprops?|"
        r"fleet|tails?|utili[sz]ation|utili[sz]ed|block|sorties?|sectors?)\b")
    _COMBINED = re.compile(r"(?i)\b(?:combined|altogether|in aggregate|aggregate|fleet[- ]wide|between them)\b")
    #: A name of flying time: "Block hours", "flight hours", "hours flown", "FH".
    _HOURS_LABEL = re.compile(r"(?i)\b(?:(?:flight|block|flying|airborne|revenue)\s+hours?|hours?\s+flown|fh|bh)\b")
    #: A per-day figure set beside the period it averages, in parentheses,
    #: after a comma or a dash: "over 31 days (4.6 hours per day)",
    #: "in the quarter, an average of 5.0 hours a day".
    _RATE_GLOSS = re.compile(
        r"(?i)\b(?:days?|weeks?|months?|quarter|year|period|season)\s*(?:\(|,|;|[-–—])\s*(?:i\.?e\.?,?\s+|or\s+|"
        r"(?:an?\s+|the\s+)?(?:average|mean)\s+(?:of\s+)?|averaging\s+|about\s+|approximately\s+|roughly\s+|"
        r"some\s+|nearly\s+)*$")

    def _sentence_hours(self, sentence: str) -> List[Dict[str, Any]]:
        """Hour figures in one sentence, each marked as a total for the
        period or a per-day rate; hours that are not flying time are left out."""
        out = []
        labelled = bool(self._HOURS_LABEL.search(sentence))
        last_total = None  # whether the hour figure before this one is flying time
        for m in self._HOURS_NUM.finditer(sentence):
            if df._starts_date(sentence, m.start("v")) or df._year_of_period(sentence, m.start("v")):
                continue
            before = sentence[max(0, m.start() - 40):m.start()]
            after = sentence[m.end():]
            per_day = self._PER_DAY.match(after)
            gloss = bool(per_day and self._RATE_GLOSS.search(sentence[:m.start()]))
            if self._NOT_FLYING_BEFORE.search(before) or re.search(r"[-–]\s*$", before):
                last_total = False
                continue
            if not per_day and self._NOT_FLYING_AFTER.match(after):
                last_total = False
                continue
            unit = m.group("u").lower().rstrip(".")
            qualified = bool(m.group("q")) or unit in ("fh", "bh")
            if unit == "h" and not (per_day or qualified):
                continue  # a bare "h" is too thin to be a total of flying time
            flying = qualified or bool(self._FLYING_VERB.search(sentence[:m.start()])) or bool(
                self._HOURS_FLOWN_AFTER.match(after))
            if per_day and not flying:
                # a daily figure is flying time when its sentence is about
                # aircraft or flying, or it glosses the period's flying total
                # ("Block hours: 2,184 over 28 days (78 hours per day)")
                flying = (last_total if gloss and last_total is not None else
                          bool(self._FLYING_VERB.search(sentence) or self._AIRCRAFT_CONTEXT.search(sentence)
                               or labelled))
            if not per_day:
                last_total = flying
            if not flying:
                continue
            value = float(m.group("v").replace(",", ""))
            if value <= 0:
                continue
            rate = None
            if per_day:
                rate = "per_aircraft_day" if (per_day.group("ac1") or per_day.group("ac2")) else "per_day"
            end = m.end() + (per_day.end() if per_day else 0)
            out.append({"value": value, "rate": rate, "raw": sentence[m.start():end].strip(),
                        "number": m.group("v").replace(",", ""), "start": m.start(), "end": end,
                        "unit": (m.group("q") + " hours").lower() if m.group("q") else unit})
        return out

    def _span_days(self, sentence: Optional[str]) -> Optional[Dict[str, Any]]:
        """The number of days a sentence says its figures cover, or None."""
        for m in self._SPAN_DAYS.finditer(sentence or ""):
            group = "n" if m.group("n") else "n2"
            if df._starts_date(sentence, m.start(group)):
                continue
            n = df.count_value(m.group(group))
            if n and 0 < n <= 3660:
                return {"days": int(n), "basis": "stated", "raw": m.group(0).strip()}
        return None

    def _one_aircraft(self, sentence: str, regs: List[str]) -> Optional[str]:
        """Why a sentence speaks of a single aircraft, or None."""
        named = {r for r in regs if re.search(r"(?<![\w-])" + re.escape(r) + r"(?![\w-])", sentence)}
        if len(named) == 1:
            return "one aircraft registration"
        if named:
            return None
        if self._ONE_AIRCRAFT.search(sentence):
            return "one aircraft stated"
        if self._NAMED_TYPE.search(sentence) and not re.search(
                r"(?i)\bfleet\b|\b(?:aircraft|airframes|jets|planes)\s+(?:were|have|are)\b", sentence):
            return "one named aircraft"
        return None

    def _utilisation(self, text: str, figures: List[Dict[str, Any]], hours: Optional[float],
                     fleet: Optional[float], fleet_basis: str) -> Optional[Dict[str, Any]]:
        """Utilisation as the document gives it: a per-day figure it states,
        else the period's hours over its aircraft and days.

        A single aircraft named by its registration or type, or said to be
        the only one, is a fleet of one. None when the document does not give
        enough to say."""
        regs = list(dict.fromkeys(df.extract_identifiers(text, self.FACT_IDENTIFIERS).get("aircraft_registration")
                                  or []))
        several = (fleet is not None and fleet > 1) or len(regs) > 1
        sentences = df.split_sentences(text)
        read = [(s, self._sentence_hours(s)) for s in sentences]

        # 1. a per-day figure the document states
        for sentence, found in read:
            for h in found:
                if not h["rate"]:
                    continue
                combined = h["rate"] == "per_day" and self._COMBINED.search(sentence)
                if combined and not fleet:
                    continue  # a fleet's daily hours, with no fleet to share them over
                if combined:
                    result = self._extract_utilization_rate(flight_hours=h["value"], aircraft=fleet, days=1)
                    result["inputs"].update({"aircraft_basis": fleet_basis, "period": h["raw"]})
                    result["source"] = "computed_from_document"
                    return result
                aircraft = fleet or (1.0 if not several and (len(regs) == 1 or self._one_aircraft(sentence, regs))
                                     else None)
                return {"name": "utilization_rate", "value": h["value"], "unit": "hours/day", "source": "document",
                        "label": "hours per day", "raw": h["raw"], "confidence": 0.8,
                        "inputs": {"aircraft": aircraft}}

        # 2. hours / (aircraft x days)
        totals = [(s, h["value"]) for s, found in read for h in found if not h["rate"]]
        candidates = []
        if hours is not None:
            # the sentence that states the period's hours, as a prose total
            # or as a labelled figure ("Block hours in 2031: 4,015 ...")
            candidates.append((next((s for s, v in totals if v == hours), None) or next(
                (s for s in sentences if self._states_hours(s, hours)), None), hours))
        candidates += [(s, v) for s, v in totals if v != hours]
        for sentence, value in candidates:
            aircraft, basis = fleet, fleet_basis
            if aircraft is None and not several:
                if len(regs) == 1:
                    aircraft, basis = 1.0, "one aircraft registration"
                elif sentence is not None:
                    why = self._one_aircraft(sentence, regs)
                    if why:
                        aircraft, basis = 1.0, why
            if not aircraft:
                continue
            period = self._span_days(sentence) or df.reporting_period(text, figures) or next(
                (p for p in map(self._span_days, sentences) if p), None)
            if not period:
                continue
            result = self._extract_utilization_rate(flight_hours=value, aircraft=aircraft, days=period["days"])
            result["inputs"].update({"aircraft_basis": basis, "period": period.get("raw")})
            result["source"] = "computed_from_document"
            return result
        return None

    def _states_hours(self, sentence: str, hours: float) -> bool:
        """Whether a sentence names flying time and states ``hours`` as a
        number ("4,015", "4015", "4,015.0")."""
        if not self._HOURS_LABEL.search(sentence):
            return False
        for m in re.finditer(r"(?<![\w.,])(\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+(?:\.\d+)?)(?![\w,]|\.\d)", sentence):
            if df._year_of_period(sentence, m.start(1)):
                continue
            if float(m.group(1).replace(",", "")) == hours:
                return True
        return False

    def _prose_flight_hours(self, text: str) -> List[Dict[str, Any]]:
        """Totals of flying hours stated in running text ("flew 148 hours")."""
        found = []
        for sentence in df.split_sentences(text):
            for h in self._sentence_hours(sentence):
                if h["rate"]:
                    continue
                found.append({
                    "type": "flight_hours",
                    "value": h["number"],
                    "confidence": 0.8,
                    "context": sentence[max(0, h["start"] - 20):h["end"] + 20],
                    "metadata": {"unit": h["unit"]},
                })
        return found

    def _period_hours(self, text: str, figures: List[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """The period's flying hours as a labelled figure, or None -- a
        per-day rate ("5.1 flight hours per day") is not the period's total."""
        fig = self._stated(text, figures, self._PERIOD_HOURS)
        if fig is None or not isinstance(fig.get("value"), (int, float)) or fig.get("per"):
            return None
        read = [h for sentence in df.split_sentences(text) for h in self._sentence_hours(sentence)]
        if any(h["value"] == fig["value"] and h["rate"] for h in read) and not any(
                h["value"] == fig["value"] and not h["rate"] for h in read):
            return None
        return fig

    def _count(self, text, figures, spec) -> Optional[float]:
        fig = self._stated(text, figures, spec)
        return float(fig["value"]) if fig is not None and isinstance(fig.get("value"), (int, float)) else None

    def _document_rates(self, text: str, figures: List[Dict[str, Any]], metrics: Dict[str, Any],
                        params: Dict) -> None:
        """Utilisation and technical dispatch reliability, by their standard
        definitions, from the figures the document states (a metric the
        document states itself, or the caller computed, is left as it is)."""
        if metrics["utilization_rate"].get("value") is None and "utilization_rate" not in params:
            fig = self._period_hours(text, figures)
            hours = float(fig["value"]) if fig is not None else None
            fleet = self._count(text, figures, self._FLEET)
            basis = "stated"
            if fleet is None:
                fleet = self._fleet_in_prose(text)
            result = self._utilisation(text, figures, hours, fleet, basis)
            if result is not None:
                metrics["utilization_rate"] = result
        if metrics["dispatch_reliability"].get("value") is None and "dispatch_reliability" not in params:
            departures = self._count(text, figures, self._DEPARTURES)
            delays = self._count(text, figures, self._TECH_DELAYS)
            cancels = self._count(text, figures, self._TECH_CANCELLATIONS)
            if departures and (delays is not None or cancels is not None):
                result = self._extract_dispatch_reliability(
                    departures=departures, technical_delays=delays or 0.0, technical_cancellations=cancels or 0.0)
                result["inputs"]["stated"] = [k for k, v in (("technical_delays", delays),
                                                             ("technical_cancellations", cancels)) if v is not None]
                result["source"] = "computed_from_document"
                metrics["dispatch_reliability"] = result

    def _extract_utilization_rate(self, flight_hours=None, aircraft=None, days=None) -> Dict[str, Any]:
        """Aircraft utilisation: block (flight) hours per aircraft per day,
        hours / (aircraft x days in the period)."""
        inputs = {"flight_hours": flight_hours, "aircraft": aircraft, "days": days}
        try:
            if flight_hours is None or not aircraft or not days:
                return {"name": "utilization_rate", "value": None, "inputs": inputs,
                        "error": "Insufficient inputs: period hours, aircraft and days are all needed"}
            value = self._safe_divide(flight_hours, float(aircraft) * float(days))
            return {"name": "utilization_rate", "value": round(value, 2), "unit": "hours/day", "inputs": inputs,
                    "confidence": 0.85}
        except Exception as e:
            return {"name": "utilization_rate", "value": None, "inputs": inputs, "error": str(e),
                    "error_kind": error_kind(e)}

    def _extract_dispatch_reliability(self, dispatched_flights=None, scheduled_flights=None, departures=None,
                                      technical_delays=None, technical_cancellations=None) -> Dict[str, Any]:
        """Technical dispatch reliability (%): (departures - technical delays -
        technical cancellations) / departures; or, from counts of flights
        dispatched without a technical interruption, dispatched / scheduled."""
        try:
            if departures and (technical_delays is not None or technical_cancellations is not None):
                interrupted = (technical_delays or 0) + (technical_cancellations or 0)
                value = self._safe_divide(departures - interrupted, departures, scale=100)
                inputs = {"departures": departures, "technical_delays": technical_delays,
                          "technical_cancellations": technical_cancellations}
                return {"name": "dispatch_reliability", "value": round(value, 2), "unit": "%", "inputs": inputs,
                        "confidence": 0.85}
            if dispatched_flights is None or scheduled_flights is None:
                return {"name": "dispatch_reliability", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            value = self._safe_divide(dispatched_flights, scheduled_flights, scale=100)
            return {"name": "dispatch_reliability", "value": round(value, 2), "unit": "%",
                    "inputs": {"dispatched_flights": dispatched_flights, "scheduled_flights": scheduled_flights},
                    "confidence": 0.85}
        except Exception as e:
            return {"name": "dispatch_reliability", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    def _extract_cancellation_rate(self, cancellations=None, scheduled=None) -> Dict[str, Any]:
        """Cancellation rate (%): cancelled flights / scheduled flights."""
        inputs = {"cancellations": cancellations, "scheduled": scheduled}
        try:
            if cancellations is None or not scheduled:
                return {"name": "cancellation_rate", "value": None, "inputs": inputs, "error": "Insufficient inputs"}
            value = self._safe_divide(cancellations, scheduled, scale=100)
            return {"name": "cancellation_rate", "value": round(value, 2), "unit": "%", "inputs": inputs,
                    "confidence": 0.85}
        except Exception as e:
            return {"name": "cancellation_rate", "value": None, "inputs": inputs, "error": str(e),
                    "error_kind": error_kind(e)}

    def _extract_on_time_performance(self, on_time=None, total=None) -> Dict[str, Any]:
        """Calculate on time performance."""
        try:
            value = self._safe_divide(on_time, total, scale=100) if (on_time is not None and total is not None) else None
            if value is None:
                return {"name": "on_time_performance", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            return {"name": "on_time_performance", "value": round(value, 2), "inputs": {k: v for k, v in locals().items() if k not in ("value", "self")}, "confidence": 0.85}
        except Exception as e:
            return {"name": "on_time_performance", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    def _extract_mtbf(self, total_hours=None, failures=None) -> Dict[str, Any]:
        """Calculate mtbf."""
        try:
            value = self._safe_divide(total_hours, failures) if (total_hours is not None and failures is not None) else None
            if value is None:
                return {"name": "mtbf", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            return {"name": "mtbf", "value": round(value, 2), "inputs": {k: v for k, v in locals().items() if k not in ("value", "self")}, "confidence": 0.85}
        except Exception as e:
            return {"name": "mtbf", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    def _extract_mttr(self, total_repair_time=None, repairs=None) -> Dict[str, Any]:
        """Calculate mttr."""
        try:
            value = self._safe_divide(total_repair_time, repairs) if (total_repair_time is not None and repairs is not None) else None
            if value is None:
                return {"name": "mttr", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            return {"name": "mttr", "value": round(value, 2), "inputs": {k: v for k, v in locals().items() if k not in ("value", "self")}, "confidence": 0.85}
        except Exception as e:
            return {"name": "mttr", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    def _extract_fuel_burn_per_hour(self, total_fuel=None, flight_hours=None) -> Dict[str, Any]:
        """Calculate fuel burn per hour."""
        try:
            value = self._safe_divide(total_fuel, flight_hours) if (total_fuel is not None and flight_hours is not None) else None
            if value is None:
                return {"name": "fuel_burn_per_hour", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            return {"name": "fuel_burn_per_hour", "value": round(value, 2), "inputs": {k: v for k, v in locals().items() if k not in ("value", "self")}, "confidence": 0.85}
        except Exception as e:
            return {"name": "fuel_burn_per_hour", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    def _extract_payload_utilization(self, actual_payload=None, max_payload=None) -> Dict[str, Any]:
        """Calculate payload utilization."""
        try:
            value = self._safe_divide(actual_payload, max_payload, scale=100) if (actual_payload is not None and max_payload is not None) else None
            if value is None:
                return {"name": "payload_utilization", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            return {"name": "payload_utilization", "value": round(value, 2), "inputs": {k: v for k, v in locals().items() if k not in ("value", "self")}, "confidence": 0.85}
        except Exception as e:
            return {"name": "payload_utilization", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    def _extract_lease_rate_factor(self, monthly_lease=None, aircraft_value=None) -> Dict[str, Any]:
        """Calculate lease rate factor."""
        try:
            value = self._safe_divide(monthly_lease, aircraft_value, scale=100) if (monthly_lease is not None and aircraft_value is not None) else None
            if value is None:
                return {"name": "lease_rate_factor", "value": None, "inputs": {}, "error": "Insufficient inputs"}
            return {"name": "lease_rate_factor", "value": round(value, 2), "inputs": {k: v for k, v in locals().items() if k not in ("value", "self")}, "confidence": 0.85}
        except Exception as e:
            return {"name": "lease_rate_factor", "value": None, "inputs": {}, "error": str(e), "error_kind": error_kind(e)}

    # ------------------------------------------------------------------
    # REGULATORY & COMPLIANCE CHECKING (private)
    # ------------------------------------------------------------------

    def _check_easa(self, text: str) -> Dict[str, Any]:
        """Check easa compliance."""
        found = [kw for kw in COMPLIANCE_KEYWORDS["easa"] if kw in text.lower()]
        return {
            "regulation": "easa",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _check_faa_part_121(self, text: str) -> Dict[str, Any]:
        """Check faa part 121 compliance."""
        found = [kw for kw in COMPLIANCE_KEYWORDS["faa_part_121"] if kw in text.lower()]
        return {
            "regulation": "faa_part_121",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _check_icao_sms(self, text: str) -> Dict[str, Any]:
        """Check icao sms compliance."""
        found = [kw for kw in COMPLIANCE_KEYWORDS["icao_sms"] if kw in text.lower()]
        return {
            "regulation": "icao_sms",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _check_etops(self, text: str) -> Dict[str, Any]:
        """Check etops compliance."""
        found = [kw for kw in COMPLIANCE_KEYWORDS["etops"] if kw in text.lower()]
        return {
            "regulation": "etops",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _check_carbon_offsetting(self, text: str) -> Dict[str, Any]:
        """Check carbon offsetting compliance."""
        found = [kw for kw in COMPLIANCE_KEYWORDS["carbon_offsetting"] if kw in text.lower()]
        return {
            "regulation": "carbon_offsetting",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    # ------------------------------------------------------------------
    # RISK SCORING (private)
    # ------------------------------------------------------------------

    def _score_airworthiness_risk(self, text: str) -> RiskScore:
        """Score airworthiness risk."""
        data = _rk.check_risk_keywords(text).get("airworthiness_risk", {})
        score = data.get("score", 0.0)
        indicators = data.get("indicators", [])
        level = "high" if score >= 0.7 else "medium" if score >= 0.4 else "low"
        return RiskScore(
            category="airworthiness_risk",
            score=round(score, 2),
            level=level,
            indicators=indicators[:5],
            confidence=data.get("confidence", 0.0),
        )

    def _score_operational_risk(self, text: str) -> RiskScore:
        """Score operational risk."""
        data = _rk.check_risk_keywords(text).get("operational_risk", {})
        score = data.get("score", 0.0)
        indicators = data.get("indicators", [])
        level = "high" if score >= 0.7 else "medium" if score >= 0.4 else "low"
        return RiskScore(
            category="operational_risk",
            score=round(score, 2),
            level=level,
            indicators=indicators[:5],
            confidence=data.get("confidence", 0.0),
        )

    def _score_maintenance_risk(self, text: str) -> RiskScore:
        """Score maintenance risk."""
        data = _rk.check_risk_keywords(text).get("maintenance_risk", {})
        score = data.get("score", 0.0)
        indicators = data.get("indicators", [])
        level = "high" if score >= 0.7 else "medium" if score >= 0.4 else "low"
        return RiskScore(
            category="maintenance_risk",
            score=round(score, 2),
            level=level,
            indicators=indicators[:5],
            confidence=data.get("confidence", 0.0),
        )

    def _score_financial_risk(self, text: str) -> RiskScore:
        """Score financial risk."""
        data = _rk.check_risk_keywords(text).get("financial_risk", {})
        score = data.get("score", 0.0)
        indicators = data.get("indicators", [])
        level = "high" if score >= 0.7 else "medium" if score >= 0.4 else "low"
        return RiskScore(
            category="financial_risk",
            score=round(score, 2),
            level=level,
            indicators=indicators[:5],
            confidence=data.get("confidence", 0.0),
        )

    def _score_reputational_risk(self, text: str) -> RiskScore:
        """Score reputational risk."""
        data = _rk.check_risk_keywords(text).get("reputational_risk", {})
        score = data.get("score", 0.0)
        indicators = data.get("indicators", [])
        level = "high" if score >= 0.7 else "medium" if score >= 0.4 else "low"
        return RiskScore(
            category="reputational_risk",
            score=round(score, 2),
            level=level,
            indicators=indicators[:5],
            confidence=data.get("confidence", 0.0),
        )

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    def _compute_overall_risk(self, text: str) -> RiskScore:
        """Compute overall risk from individual risk scores."""
        risks = _rk.check_risk_keywords(text)
        total = sum(r.get("score", 0.0) for r in risks.values())
        count = len(risks) or 1
        score = total / count
        level = "high" if score >= 0.7 else "medium" if score >= 0.4 else "low"
        return RiskScore(
            category="overall_risk",
            score=round(score, 2),
            level=level,
            indicators=[],
            confidence=round(min(1.0, score + 0.1), 2),
        )
