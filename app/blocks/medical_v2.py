"""Medical Block v2 - TypedBlock implementation

This is the v2 implementation that:
- Extends TypedBlock instead of UniversalContainer
- Accepts TextContent input (from pdf_v2, ocr_v2, etc.)
- Outputs MedicalAnalysis type
- Has a single process() entry point instead of action routing
- Internal methods are private (_ prefixed)
- Uses deterministic regex + math, no LLM calls, no external APIs
- Redacts PHI before returning it
"""

import re
import math
from typing import Any, Dict, List, Optional, Tuple

from app.core.domain_block_v2 import DomainBlockV2
from app.core import document_facts as df
from app.core.schema_registry import TextContent, MedicalAnalysis

from app.core.medical_knowledge import MedicalKnowledge
from app.core.http_errors import error_kind

_mk = MedicalKnowledge()


class MedicalBlockV2(DomainBlockV2):
    """
    Medical Block v2 - TypedBlock implementation for healthcare document analysis.

    Input: TextContent (extracted document text)
    Output: MedicalAnalysis (entities, clinical metrics, compliance flags, risk scores)

    PHI is detected but returned in redacted/tokenized form to avoid leaking
    patient identifiers.
    """

    name = "medical_v2"
    version = "2.0"
    description = "Healthcare document analysis with typed input/output and PHI redaction"
    layer = 3
    tags = ["domain", "medical", "healthcare", "v2", "phi-safe"]
    requires = []

    default_config = {
        "confidence_threshold": 0.85,
        "redact_phi": True,
    }

    # Input: TextContent from pdf_v2, ocr_v2, etc.
    input_schema = TextContent

    # Output: MedicalAnalysis
    output_schema = MedicalAnalysis

    # Type declarations for orchestrator
    accepted_input_types = ["TextContent", "PDFContent"]
    produced_output_types = ["MedicalAnalysis"]

    ui_schema = {
        "input": {
            "type": "text",
            "placeholder": "Paste medical document text...",
            "multiline": True,
        },
        "output": {
            "type": "table",
            "fields": [
                {"name": "bmi", "type": "number", "label": "BMI"},
                {"name": "egfr", "type": "number", "label": "eGFR", "unit": "mL/min/1.73m²"},
                {"name": "cardiac_risk", "type": "percentage", "label": "Cardiac Risk"},
                {"name": "glasgow_score", "type": "number", "label": "GCS"},
                {"name": "readmission_risk", "type": "number", "label": "Readmission Risk"},
                {"name": "medication_error_risk", "type": "number", "label": "Med Error Risk"},
                {"name": "infection_risk", "type": "number", "label": "Infection Risk"},
                {"name": "confidence", "type": "percentage", "label": "Confidence"},
            ],
        },
        "quick_actions": [
            {"icon": "📝", "label": "Analyze Clinical Note", "prompt": "Analyze this clinical note"},
            {"icon": "🔒", "label": "Check HIPAA Compliance", "prompt": "Check this document for HIPAA compliance"},
            {"icon": "⚠️", "label": "Score Clinical Risks", "prompt": "Score clinical risks for this patient document"},
            {"icon": "💊", "label": "Extract Medications", "prompt": "Extract medications and dosages from this document"},
        ],
    }

    # ------------------------------------------------------------------
    # MAIN ENTRY POINT
    # ------------------------------------------------------------------
    # DOCUMENT VOCABULARY (labels only; values are read from the document)
    # ------------------------------------------------------------------

    FACT_METRICS = {
        "bmi": {"labels": ["bmi", "body mass index"], "kind": "number", "params": ("weight_kg", "height_m")},
        "egfr": {"labels": ["egfr", "estimated gfr", "estimated glomerular filtration rate", "gfr"],
                 "kind": "number", "params": ("creatinine", "age", "gender")},
        "cardiac_risk": {"labels": ["framingham risk", "framingham risk score", "framingham 10-year risk",
                                    "framingham cvd risk", "10-year framingham risk"], "kind": "percent",
                         "min_score": 2},
        "apgar": {"labels": ["apgar", "apgar score", "5-minute apgar", "apgar at 5 minutes"], "kind": "number",
                  "params": ("apgar",)},
        "glasgow": {"labels": ["gcs", "glasgow coma scale", "glasgow coma score"], "kind": "number",
                    "params": ("gcs",)},
        "chads2_vasc": {"labels": ["cha2ds2-vasc", "cha2ds2-vasc score", "chads2-vasc", "chads-vasc"],
                        "kind": "number"},
        "wells_score": {"labels": ["wells score", "wells criteria"], "kind": "number"},
        "child_pugh": {"labels": ["child-pugh", "child-pugh score", "child pugh score"], "kind": "number"},
        "hba1c": {"labels": ["hba1c", "hemoglobin a1c", "haemoglobin a1c", "a1c", "glycated hemoglobin"],
                  "kind": "number"},
        "ldl_cholesterol": {"labels": ["ldl", "ldl cholesterol", "ldl-c", "ldl-cholesterol"], "kind": "number"},
        "hdl_cholesterol": {"labels": ["hdl", "hdl cholesterol", "hdl-c"], "kind": "number"},
        "total_cholesterol": {"labels": ["total cholesterol", "cholesterol, total"], "kind": "number"},
        "triglycerides": {"labels": ["triglycerides", "trig"], "kind": "number"},
        "creatinine": {"labels": ["creatinine", "serum creatinine", "scr", "creat"], "kind": "number"},
        "glucose": {"labels": ["glucose", "fasting glucose", "fasting plasma glucose", "blood glucose", "fpg"],
                    "kind": "number"},
        "hemoglobin": {"labels": ["hemoglobin", "haemoglobin", "hgb", "hb"], "kind": "number"},
        "potassium": {"labels": ["potassium", "k+"], "kind": "number"},
        "sodium": {"labels": ["sodium", "na+"], "kind": "number"},
        "white_cell_count": {"labels": ["wbc", "white blood cell count", "white cell count", "leukocytes"],
                             "kind": "number"},
        "platelets": {"labels": ["platelets", "platelet count", "plt"], "kind": "number"},
        "inr": {"labels": ["inr", "pt/inr"], "kind": "number"},
        "blood_pressure": {"labels": ["bp", "blood pressure", "nibp", "arterial pressure"], "kind": "pressure"},
        "troponin": {"labels": ["troponin", "troponin i", "troponin t", "hs-troponin", "hs troponin",
                                "high-sensitivity troponin", "hs-ctni", "hs-ctnt", "ctni", "ctnt", "tni", "tnt"],
                     "kind": "number"},
        "heart_rate": {"labels": ["heart rate", "pulse", "hr"], "kind": "number"},
        "oxygen_saturation": {"labels": ["spo2", "oxygen saturation", "o2 sat", "sao2"], "kind": "percent"},
        "temperature": {"labels": ["temperature", "temp"], "kind": "number"},
        "respiratory_rate": {"labels": ["respiratory rate", "resp rate", "rr"], "kind": "number"},
        "ejection_fraction": {"labels": ["ejection fraction", "lvef", "ef"], "kind": "percent"},
        "weight": {"labels": ["weight", "body weight"], "kind": "number"},
        "length_of_stay": {"labels": ["length of stay", "los"], "kind": "duration"},
    }

    FACT_IDENTIFIERS = (
        ("mrn", r"\b(?:MRN|Medical Record (?:No\.?|Number)|Med Rec #)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,15})\b", None),
        ("patient_id", r"\bPatient\s*(?:ID|No\.?|Number|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,15})\b", None),
        ("member_id", r"\b(?:Member|Subscriber|Policy|Insurance)\s*(?:ID|No\.?|Number|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,20})\b", None),
        ("claim_number", r"\bClaim\s*(?:No\.?|Number|ID|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,20})\b", None),
        ("account_number", r"\b(?:Account|Acct|Encounter|Visit|FIN)\s*(?:No\.?|Number|ID|#)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,20})\b", None),
        ("prior_authorization", r"\b(?:Prior Auth(?:orization)?|PA|Authorization)\s*(?:No\.?|Number|#|ID)\s*[:#]?\s*([A-Z0-9][A-Z0-9-]{4,20})\b", None),
        ("npi", r"\bNPI\s*(?:No\.?|Number|#)?\s*[:#]?\s*(\d{10})\b", df.npi_ok),
        ("icd10", r"\b(?:ICD-?10(?:-CM)?|Dx|Diagnosis(?: code)?)\s*[:#]?\s*((?:[A-TV-Z]\d{2}(?:\.[A-Z0-9]{1,4})?)(?:\s*,\s*[A-TV-Z]\d{2}(?:\.[A-Z0-9]{1,4})?)*)", None),
        ("icd10", r"\(([A-TV-Z]\d{2}(?:\.[A-Z0-9]{1,4})?)\)", None),
        ("cpt", r"\b(?:CPT|HCPCS)(?:\s*code)?\s*[:#]?\s*(\d{5}|[A-V]\d{4})\b", None),
        ("ndc", r"\bNDC\s*[:#]?\s*(\d{4,5}-\d{3,4}-\d{1,2})\b", None),
        ("clinical_trial_id", r"\b(NCT\d{8})\b", None),
    )
    _PHI_IDENTIFIERS = ("mrn", "patient_id", "member_id", "claim_number", "account_number",
                        "prior_authorization")
    _CLINICIAN_ROLES = ("attending", "attending physician", "physician", "provider", "referring physician",
                        "ordering physician", "surgeon", "consultant", "nurse", "primary care physician", "pcp",
                        "rendering provider", "facility", "hospital", "payer", "insurer", "health plan",
                        "pharmacy", "laboratory", "lab", "prescriber", "radiologist", "pathologist")

    FACT_ROLES = ("patient", "patient name", "member", "subscriber", "guarantor", "insured",
                  *_CLINICIAN_ROLES)

    CONCLUSION_RULES = (
        {"category": "deceased", "label": "Patient deceased",
         "patterns": [r"\b(?:patient )?(?:expired|deceased|pronounced dead)\b", r"\bdischarge disposition\s*:\s*expired\b"]},
        {"category": "claim_denied", "label": "Claim / authorization denied",
         "patterns": [r"\b(?:claim|request|authori[sz]ation|service)\b[^.]{0,60}\b(?:is|has been|was) denied\b",
                      r"\bdenial reason\b", r"\bnot medically necessary\b"]},
        {"category": "claim_approved", "label": "Claim / authorization approved",
         "patterns": [r"\b(?:claim|request|authori[sz]ation|service)\b[^.]{0,60}\b(?:is|has been|was) approved\b",
                      r"\bauthori[sz]ation (?:status\s*:\s*)?approved\b"]},
        {"category": "transferred", "label": "Transferred",
         "patterns": [r"\btransferred to\b", r"\bdischarge disposition\s*:\s*transfer"]},
        {"category": "admitted", "label": "Admitted",
         "patterns": [r"\b(?:was |is |will be )?admitted to\b", r"\bdisposition\s*:\s*admit"]},
        {"category": "discharged_home", "label": "Discharged home",
         "patterns": [r"\bdischarged (?:to )?home\b", r"\bdischarge disposition\s*:\s*home\b",
                      r"\bdischarged in (?:good|stable|satisfactory) condition\b"]},
        {"category": "normal_findings", "label": "No acute / normal findings",
         "patterns": [r"\bno acute (?:abnormality|findings?|process|disease|intracranial)\b",
                      r"\b(?:within normal limits|unremarkable study|normal study)\b"]},
    )

    CONCLUSION_FLAGS = (
        ("critical_value", r"\bcritical (?:value|result)\b"),
        ("readmission", r"\breadmi(?:tted|ssion)\b"),
        ("follow_up", r"\bfollow[- ]up (?:in|with|appointment)\b"),
    )

    # ------------------------------------------------------------------

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        """
        Main entry point - analyze healthcare document text.

        Input: TextContent dict (or string for backward compatibility)
        Output: MedicalAnalysis dict
        """
        params = params or {}

        # Extract text from TextContent format (or plain string)
        text = self._extract_text(input_data)
        if not text:
            return self._empty_analysis("No text provided")

        # Load any user-supplied custom rules
        custom_rules = params.get("custom_rules") or params.get("rules")
        # Per-request knowledge instance: custom rules must never leak
        # across requests through a shared module singleton.
        knowledge = MedicalKnowledge()
        if custom_rules:
            knowledge.set_custom_rules(custom_rules)
        # Per-request slot: fresh instance every process() call, so a
        # reused block instance never leaks one request's rules into the
        # next (the old module-level singleton did).
        self._request_knowledge = knowledge

        # Determine analysis type from params or auto-detect
        document_type = params.get("document_type") or params.get("analysis_type") or self._detect_document_type(text)

        # Run analysis based on type
        if document_type == "clinical_note":
            return await self._analyze_clinical_note(text, params)
        elif document_type == "discharge_summary":
            return await self._analyze_discharge_summary(text, params)
        elif document_type == "lab_report":
            return await self._analyze_lab_report(text, params)
        elif document_type == "radiology_report":
            return await self._analyze_radiology_report(text, params)
        elif document_type == "pathology_report":
            return await self._analyze_pathology_report(text, params)
        elif document_type == "prescription":
            return await self._analyze_prescription(text, params)
        elif document_type == "insurance_claim":
            return await self._analyze_insurance_claim(text, params)
        elif document_type == "consent_form":
            return await self._analyze_consent_form(text, params)
        elif document_type == "clinical_trial":
            return await self._analyze_clinical_trial(text, params)
        else:
            return await self._analyze_generic(text, params)

    # ------------------------------------------------------------------
    # TEXT EXTRACTION
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # DOCUMENT TYPE DETECTION
    # ------------------------------------------------------------------

    def _detect_document_type(self, text: str) -> str:
        """Auto-detect medical document type from content."""
        text_lower = text[:5000].lower()

        # Clinical note — checked before prescription because notes contain medication terms
        if any(kw in text_lower for kw in ["soap", "subjective", "objective", "assessment", "plan", "hpi", "ros", "physical exam", "clinical note"]):
            return "clinical_note"

        # Prescription
        prescription_keywords = ["prescription", "dispense", "refills", "pharmacy"]
        if any(kw in text_lower for kw in prescription_keywords):
            return "prescription"
        if re.search(r"\b(rx|sig)\b", text_lower):
            return "prescription"

        # Insurance claim
        if any(kw in text_lower for kw in ["claim", "cpt", "icd-10", "diagnosis code", "procedure code", "prior authorization", "eob", "explanation of benefits"]):
            return "insurance_claim"

        # Clinical trial
        if any(kw in text_lower for kw in ["protocol", "inclusion criteria", "exclusion criteria", "adverse event", "ctcae", "sponsor", "principal investigator", "clinical trial"]):
            return "clinical_trial"

        # Consent form
        if any(kw in text_lower for kw in ["informed consent", "risks", "benefits", "alternatives", "patient signature", "witness"]):
            return "consent_form"

        # Discharge summary
        if any(kw in text_lower for kw in ["discharge", "admission date", "discharge date", "hospital course", "discharge instructions", "follow-up"]):
            return "discharge_summary"

        # Lab report
        if any(kw in text_lower for kw in ["laboratory", "cbc", "bmp", "cmp", "lipid panel", "hemoglobin", "wbc", "glucose", "reference range"]):
            return "lab_report"

        # Radiology report
        if any(kw in text_lower for kw in ["radiology", "x-ray", "ct", "mri", "ultrasound", "impression", "findings", "contrast"]):
            return "radiology_report"

        # Pathology report
        if any(kw in text_lower for kw in ["pathology", "histology", "biopsy", "specimen", "diagnosis", "margins", "grade", "stage"]):
            return "pathology_report"

        # Clinical note
        if any(kw in text_lower for kw in ["soap", "subjective", "objective", "assessment", "plan", "hpi", "ros", "physical exam"]):
            return "clinical_note"

        return "generic"

    # ------------------------------------------------------------------
    # ANALYSIS METHODS (private)
    # ------------------------------------------------------------------

    async def _analyze_clinical_note(self, text: str, params: Dict) -> Dict:
        """Analyze clinical note text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "clinical_note"
        return self._finalize_result(result, params)

    async def _analyze_discharge_summary(self, text: str, params: Dict) -> Dict:
        """Analyze discharge summary text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "discharge_summary"
        return self._finalize_result(result, params)

    async def _analyze_lab_report(self, text: str, params: Dict) -> Dict:
        """Analyze lab report text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "lab_report"
        return self._finalize_result(result, params)

    async def _analyze_radiology_report(self, text: str, params: Dict) -> Dict:
        """Analyze radiology report text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "radiology_report"
        return self._finalize_result(result, params)

    async def _analyze_pathology_report(self, text: str, params: Dict) -> Dict:
        """Analyze pathology report text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "pathology_report"
        return self._finalize_result(result, params)

    async def _analyze_prescription(self, text: str, params: Dict) -> Dict:
        """Analyze prescription text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "prescription"
        return self._finalize_result(result, params)

    async def _analyze_insurance_claim(self, text: str, params: Dict) -> Dict:
        """Analyze insurance claim text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "insurance_claim"
        return self._finalize_result(result, params)

    async def _analyze_consent_form(self, text: str, params: Dict) -> Dict:
        """Analyze consent form text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "consent_form"
        return self._finalize_result(result, params)

    async def _analyze_clinical_trial(self, text: str, params: Dict) -> Dict:
        """Analyze clinical trial document text."""
        result = self._build_analysis(text, params)
        result["document_type"] = "clinical_trial"
        return self._finalize_result(result, params)

    async def _analyze_generic(self, text: str, params: Dict) -> Dict:
        """Generic analysis for unknown medical document types."""
        result = self._build_analysis(text, params)
        result["document_type"] = "generic"
        return self._finalize_result(result, params)

    # ------------------------------------------------------------------
    # BUILDERS
    # ------------------------------------------------------------------

    def _build_analysis(self, text: str, params: Dict) -> Dict:
        """Run all extraction passes and return a working dict."""
        self._redacting_phi = bool(params.get("redact_phi", self.default_config["redact_phi"]))
        entities = {
            "patient_id": self._extract_patient_id(text),
            "dob": self._extract_dates_of_birth(text),
            "diagnoses": self._extract_diagnoses(text),
            "medications": self._extract_medications(text),
            "allergies": self._extract_allergies(text),
            "vitals": self._extract_vitals(text),
            "procedures": self._extract_procedures(text),
            "code_status": self._extract_code_status(text),
            "providers": self._extract_providers(text),
            "facilities": self._extract_facilities(text),
        }
        clinical_metrics = self._calculate_clinical_metrics(text, params)
        compliance_flags = {
            "hipaa": self._check_hipaa(text),
            "fda_21_cfr": self._check_fda_21_cfr(text),
            "clinical_trial": self._check_clinical_trial_compliance(text),
            "gdpr": self._check_gdpr_health(text),
            "joint_commission": self._check_joint_commission(text),
        }
        risk_scores = {
            "readmission": self._score_readmission_risk(text),
            "medication_error": self._score_medication_error_risk(text),
            "infection": self._score_infection_risk(text),
            "fall": self._score_fall_risk(text),
            "mortality": self._score_mortality_risk(text),
            "overall_risk": self._compute_overall_risk(text),
        }
        risk_scores_note = (
            "heuristic keyword scoring — unvalidated, no clinical authority; "
            "not a clinical decision instrument"
        )
        custom_rule_hits = self._request_knowledge.check_custom_rules(text)
        document_date = self._extract_document_date(text)
        if document_date and self._redacting_phi:
            # dates tied to a patient are PHI; the year alone is not
            year = re.search(r"\b(?:19|20)\d{2}\b", document_date)
            document_date = year.group(0) if year else "REDACTED"

        facts = self._phi_safe_facts(self._document_facts(text), params)
        clinical_metrics = self._document_metrics(text, facts["key_figures"], clinical_metrics, params)
        self._vitals_as_metrics(entities["vitals"], clinical_metrics)

        return self._attach_facts({
            "document_type": "unknown",
            "entities": entities,
            "clinical_metrics": clinical_metrics,
            "compliance_flags": compliance_flags,
            "risk_scores": risk_scores,
            "risk_scores_note": risk_scores_note,
            "custom_rule_hits": custom_rule_hits,
            "text": text,
            "raw_text": "",
            "metadata": {
                "extracted_at": self._timestamp(),
                "entity_count": sum(len(v) for v in entities.values()),
                "metric_count": sum(1 for v in clinical_metrics.values() if v and v.get("value") is not None),
                "document_date": document_date,
                "phi_redacted": params.get("redact_phi", self.default_config["redact_phi"]),
            },
        }, facts)

    # ------------------------------------------------------------------
    # PHI-SAFE HELPERS
    # ------------------------------------------------------------------

    def _phi_safe_facts(self, facts: Dict[str, Any], params: Dict) -> Dict[str, Any]:
        """With PHI redaction on (the default), patient identifiers, patient
        names, dates and the conclusion's own sentence do not leave the block;
        clinical codes, clinicians, facilities and payers do."""
        if not params.get("redact_phi", self.default_config["redact_phi"]):
            return facts
        identifiers = {}
        for kind, values in facts["identifiers"].items():
            if kind in self._PHI_IDENTIFIERS or kind.endswith("_number") and kind not in ("npi",):
                identifiers[kind] = [{"value": "REDACTED", "count": len(values), "redacted": True}]
            else:
                identifiers[kind] = values
        clinicians = set(self._CLINICIAN_ROLES)
        parties = []
        for party in facts["parties"]:
            roles = set(party.get("roles") or [])
            if roles & clinicians or (party.get("source") == "organisation" and not roles):
                parties.append(party)
            else:
                parties.append({"name": "REDACTED", "role": party.get("role"), "roles": party.get("roles", []),
                                "source": party.get("source"), "redacted": True})
        # a figure's sentence can name the patient ("Arvid Kolstad weighs
        # 198 lbs"), and a figure read off a name ("Mr Arvid Kolstad is a
        # 58 y/o ...") is labelled with it: keep the value, not the words
        figures = [{**f, "context": ""} for f in facts["key_figures"]
                   if f.get("kind") != "date"
                   and not re.search(r"\b(?:birth|dob|age|born|zip|postcode|phone|ssn)\b", f["label"], re.IGNORECASE)
                   and not self._reads_as_person(f["label"])]
        conclusion = facts.get("conclusion")
        if conclusion:
            # the category, label and flags are clinical; the sentences that
            # state them can name the patient, dates or places
            conclusion = {**conclusion,
                          "statement": "REDACTED" if conclusion.get("statement") else None,
                          "matters": [{**m, "statement": "REDACTED",
                                       **({"subject": "REDACTED"} if m.get("subject") else {})}
                                      for m in conclusion.get("matters") or []],
                          # a finding's kind, level and reference are kept; its
                          # words (and any dates in its fields) are not
                          "findings": [{**f, "statement": "REDACTED",
                                        **{k: "REDACTED" for k in ("title", "subject", "heading") if f.get(k)},
                                        **({"fields": {k: "REDACTED" for k in f["fields"]}} if f.get("fields") else {})}
                                       for f in conclusion.get("findings") or []]}
        return {**facts, "identifiers": identifiers, "parties": parties, "key_figures": figures,
                "conclusion": conclusion}

    def _reads_as_person(self, label: str) -> bool:
        """Is a figure label a personal name: two to four capitalised words,
        none of them clinical vocabulary?"""
        words = label.split()
        if not 2 <= len(words) <= 4 or df.read_name(label, 0) != label:
            return False
        if not all(re.fullmatch(r"[A-Z][a-z'’\-]+\.?", w) for w in words):
            return False
        vocabulary = getattr(type(self), "_LABEL_VOCABULARY", None)
        if vocabulary is None:
            vocabulary = {w for spec in self.FACT_METRICS.values() for lab in spec["labels"]
                          for w in re.findall(r"[a-z0-9]+", lab)}
            vocabulary |= {"blood", "serum", "plasma", "urine", "count", "level", "levels", "test", "result",
                           "score", "rate", "index", "panel", "dose", "volume", "pressure", "ratio", "total",
                           "fasting", "random", "mean", "average", "systolic", "diastolic", "day", "week", "stay",
                           "clinic", "ward", "room", "bed", "unit", "visit", "follow", "review"}
            type(self)._LABEL_VOCABULARY = vocabulary
        return not any(w.lower().strip(".'’") in vocabulary for w in words)

    def _redacted_entity(self, entity_type: str, original_format: str = "", count: int = 1) -> Dict:
        """Return a redacted PHI entity placeholder."""
        return {
            "type": entity_type,
            "value": "REDACTED",
            "original_format": original_format,
            "count": count,
            "confidence": 0.9,
            "context": "",
            "metadata": {"redacted": True},
        }

    def _entity_context(self, text: str, start: int, end: int) -> str:
        """The text around an entity, unless PHI is being redacted: the
        neighbouring words of a clinical document are often the patient's
        name, record number or dates."""
        if getattr(self, "_redacting_phi", True):
            return ""
        return text[max(0, start):end]

    def _phi_context(self, text: str, start: int, end: int, radius: int = 0) -> str:
        """Return empty context for PHI fields (no leakage)."""
        return ""

    # ------------------------------------------------------------------
    # ENTITY EXTRACTION (private)
    # ------------------------------------------------------------------

    def _extract_patient_id(self, text: str) -> List[Dict]:
        """Detect patient identifiers and return redacted placeholders."""
        patterns = [
            r"\b(?:MRN|Medical Record Number|Patient ID|Patient #:?)\s*:?\s*\d{6,10}\b",
            r"\b\d{6,10}\s*(?:MRN|medical record)\b",
        ]
        count = 0
        for pattern in patterns:
            count += len(re.findall(pattern, text, re.IGNORECASE))
        if count:
            return [self._redacted_entity("patient_id", "MRN/Patient ID", count)]
        return []

    def _extract_dates_of_birth(self, text: str) -> List[Dict]:
        """Detect dates of birth and return redacted placeholders."""
        patterns = [
            r"\b(?:DOB|Date of Birth|Birth Date)[:\s]+\d{1,2}[/-]\d{1,2}[/-]\d{2,4}\b",
            r"\b(?:DOB|Date of Birth)[:\s]+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\.?\s+\d{1,2},?\s+\d{4}\b",
        ]
        count = 0
        for pattern in patterns:
            count += len(re.findall(pattern, text, re.IGNORECASE))
        if count:
            return [self._redacted_entity("dob", "DOB", count)]
        return []

    # Labels under which clinical documents list each kind of fact.
    _ALLERGY_LABELS = ("allergies", "allergy", "drug allergies", "known allergies", "allergic to",
                       "allergies/intolerances", "allergies and intolerances", "adverse reactions")
    _DIAGNOSIS_LABELS = ("diagnosis", "diagnoses", "problem list", "active problems", "problems",
                         "dx", "differential diagnosis")
    _MEDICATION_LABELS = ("medications", "medication", "meds", "medication list", "prescriptions",
                          "rx")
    _PROCEDURE_LABELS = ("procedure", "procedures", "procedures performed", "operation", "operations",
                         "operation performed", "interventions", "surgery performed")
    _CODE_STATUS_LABELS = ("code status", "resuscitation status", "dnr status", "resus status")
    _NONE_STATED = re.compile(r"(?i)^(?:none(?: known)?|nil(?: known)?|nkda|nka|no known (?:drug )?allergies|n/?a)$")
    _ICD10_CODE = re.compile(r"^[A-TV-Z]\d{2}(?:\.[A-Z0-9]{1,4})?$")
    _DOSE = re.compile(
        r"^(?P<name>[A-Za-z][A-Za-z0-9'\-/ ]*?)\s+(?P<dose>\d+(?:\.\d+)?\s*(?:mg|mcg|µg|ug|g|units?|iu|ml|mL|"
        r"mmol|meq|%|puffs?|tabs?|tablets?|caps?|capsules?|drops?)\b(?:\s*/\s*\w+)?)\s*(?P<rest>.*)$",
        re.IGNORECASE)
    _ROUTE = re.compile(r"(?i)\b(PO|IV|IM|SC|SQ|SL|PR|PV|TOP|INH|NEB|IT|ID|oral(?:ly)?|by mouth|intravenous(?:ly)?|"
                        r"subcutaneous(?:ly)?|intramuscular(?:ly)?|sublingual(?:ly)?|inhaled|topical(?:ly)?|"
                        r"transdermal)\b")

    # ------------------------------------------------------------------
    # CLINICAL PROSE: negation, units and the common ways notes state facts
    # ------------------------------------------------------------------

    #: Words that put a finding out of the patient's present record when
    #: they come before it in the same clause ("No history of stroke or TIA",
    #: "denies chest pain", "family history of diabetes", "r/o PE").
    _NEGATION = re.compile(
        r"(?i)\b(?:no|not|denies|denied|denying|without|negative for|free of|absence of|never|"
        r"rule out|rules out|ruled out|r/o|family (?:history|hx) of|fh of|fhx of)\b")
    #: Where a negation's reach ends.
    _NEGATION_END = re.compile(
        r"[.;:\n]|\b(?:but|however|although|though|except|aside from|apart from|which|who|"
        r"presents?|presented|presenting|reports?|reported|has|have|had|is|was|are|were|now)\b",
        re.IGNORECASE)
    _NEGATED_AFTER = re.compile(
        r"(?i)\W{0,3}(?:[\w/-]+\W+){0,3}?(?:(?:was|were|is|are|has been|have been)\s+)?"
        r"(?:ruled out|excluded|absent|not (?:present|seen|found|identified))\b")

    #: Vital signs as notes write them: a label, an optional link word
    #: ("BP was", "pulse of", "Temp:") and the reading with its unit.
    #: Abbreviations are matched in capitals only, words in any case.
    _VITAL_LINK = r"(?:\s*[:=]\s*|\s+(?:(?:was|is|of|at|measured at|recorded at|reading of|reading)\s+){1,2}|\s*)"
    _VITAL_PATTERNS = (
        ("bp", r"(?:\b(?:BP|B/P|NIBP)|(?i:\bblood pressure))",
         r"(?P<v>(?P<sys>\d{2,3})\s*/\s*(?P<dia>\d{2,3}))(?:\s*(?P<u>mm\s?Hg))?"),
        ("hr", r"(?:\bHR|(?i:\bheart rate|\bpulse(?: rate)?))",
         r"(?P<v>\d{2,3})(?:\s*(?P<u>bpm|beats(?: per |/)min(?:ute)?|/min))?\b"),
        ("temp", r"(?:\bT(?:max)?(?=\s*[:=]?\s*\d)|(?i:\btemp(?:erature)?))",
         r"(?P<v>\d{2,3}(?:\.\d+)?)\s*(?:°\s*|deg(?:rees)?\s+)?(?P<u>[CF](?![A-Za-z])|(?i:celsius|fahrenheit))?"),
        ("rr", r"(?:\bRR|(?i:\bresp(?:iratory)? rate|\brespirations?|\bresps))",
         r"(?P<v>\d{1,2})(?:\s*(?P<u>breaths(?: per |/)min(?:ute)?|/min))?\b"),
        ("spo2", r"(?:\b(?:SpO2|SaO2|O2 [Ss]ats?)|(?i:\bo2 saturation|\boxygen saturation|\bsats?|\bsaturating|"
                 r"\bpulse ox(?:imetry)?))",
         r"(?P<v>\d{2,3})\s*(?P<u>%)?"),
        ("weight", r"(?i:\b(?:body weight|weight|wt|weighs|weighing))",
         r"(?P<v>\d+(?:\.\d+)?)\s*(?P<u>(?i:kgs?|kilograms?|lbs?|pounds?))\b"),
        ("height", r"(?i:\b(?:height|ht|measures|stands))",
         r"(?:(?P<ft>\d)\s*(?:'|’|ft\b|feet\b|foot\b)\s*(?:(?P<inch>\d{1,2}(?:\.\d+)?)\s*(?:\"|”|''|in\b|inches\b)?)?"
         r"|(?P<v>\d+(?:\.\d+)?)\s*(?P<u>(?i:cm|centimet(?:er|re)s?|met(?:er|re)s?|m|in|inches)\b|\"))"),
    )
    #: Lab labels for the values the calculators use; a reading may come
    #: after a link word ("creatinine of 1.4", "creatinine was 124 umol/L").
    _LAB_UNIT = r"(?P<u>mg/dl|mg/l|µmol/l|μmol/l|umol/l|mmol/l|g/dl|g/l|mcmol/l)?"
    _LAB_LABELS = {
        "creatinine": r"(?:serum creatinine|creatinine|creat|\bSCr|\bScr|\bCr)(?!\s*clearance)",
        "total_cholesterol": r"(?:total cholesterol|cholesterol,? total|cholesterol|\bTC)(?!\s*/)",
        "hdl": r"(?:hdl(?:-c| cholesterol| chol)?)",
        "bilirubin": r"(?:total bilirubin|bilirubin,? total|t\.? ?bili(?:rubin)?|bilirubin|bili)",
        "albumin": r"(?:serum albumin|albumin|\balb)",
        "inr": r"(?:\binr|pt/inr)",
    }
    #: Medicines given in prose: a drug word right before its dose, with a
    #: route, a frequency or a giving verb around it ("start ceftriaxone 1 g
    #: IV daily"). Concentrations (mg/dL) are lab results, not doses.
    _PROSE_DOSE = re.compile(
        r"\b(?P<name>[A-Za-z][a-z]{3,}(?:-[a-z]{3,})?)\s+"
        r"(?P<dose>\d+(?:\.\d+)?\s*(?:mg|mcg|µg|ug|g|units?|iu|IU|mL|ml|meq|mEq|puffs?|tabs?|tablets?|caps?)"
        r"(?:/(?:kg|day|d|hr|h|min|dose))?)(?![A-Za-z/])"
        r"(?:\s+(?P<route>PO|IV|IM|SC|SQ|SL|PR|INH|NEB|(?i:orally|by mouth|intravenously|subcutaneously|"
        r"intramuscularly|sublingually|inhaled|topically)))?"
        r"(?:\s*,?\s*(?P<freq>(?i:once daily|twice daily|three times daily|four times daily|once a day|"
        r"twice a day|daily|nightly|at night|weekly|bid|b\.i\.d\.|tid|t\.i\.d\.|qid|q\.i\.d\.|qd|qhs|qam|prn|"
        r"as needed|stat|every \d+ hours|q\d+h|q\d+ ?hrs?)))?")
    _GIVING_VERB = re.compile(
        r"(?i)\b(?P<verb>start(?:ed|ing)?|continu(?:e|ed|ing)|resum(?:e|ed)|give|given|giving|takes?|taking|took|"
        r"on|receiv(?:e|ed|es|ing)|administer(?:ed)?|prescrib(?:e|ed)|increas(?:e|ed)|decreas(?:e|ed)|"
        r"switch(?:ed)? to|change(?:d)? to|hold|held|stop(?:ped)?|discontinu(?:e|ed)|load(?:ed)? with)"
        r"\s+(?:\w+\s+)?$")
    _NOT_DRUG_WORDS = frozenset({
        "weight", "weighs", "height", "total", "dose", "about", "approximately", "bolus", "over", "plus",
        "then", "from", "each", "every", "last", "first", "initial", "loading", "maintenance", "intake",
        "output", "urine", "fluid", "fluids", "with", "after", "before", "until", "daily", "given", "start",
        "started", "takes", "taking", "received", "receives", "increase", "increased", "decrease", "hold",
        "dropped", "lost", "gained", "blood", "loss", "glucose", "lactate", "creatinine", "sodium",
        "potassium", "hemoglobin", "haemoglobin", "albumin", "bilirubin", "protein", "estimated",
    })
    #: Allergies stated in prose.
    _ALLERGIC_TO = re.compile(
        r"(?i)\ballergic (?:reaction )?to (?P<name>[a-z][\w\-]*(?: [a-z][\w\-]*){0,2}?)"
        r"(?=\s*(?:,|\(|\.|;|\band\b|\bwhich\b|\bcausing\b|\bwith\b|\bresulting\b|\bleading\b|$))"
        r"(?:\s*\((?P<paren>[^)]{1,40})\)|,?\s*(?:which (?:causes|caused|gives|gave|results in|resulted in)|causing|"
        r"resulting in|leading to|with)\s+(?P<reaction>[a-z][\w\- ]{1,30}?)(?=\s*(?:[,.;)]|\band\b|$)))?")
    _NAMED_ALLERGY = re.compile(
        r"(?i)\b(?P<name>[a-z][\w\-]{2,30}(?: [a-z][\w\-]{2,30})?) (?:allergy|intolerance|hypersensitivity)\b"
        r"(?:\s*\((?P<paren>[^)]{1,40})\)|\s*(?:-|–|:)\s*(?P<reaction>[a-z][\w\- ]{1,30}?)(?=[,.;)\n]|$))?")
    _ALLERGY_TO = re.compile(
        r"(?i)\b(?:allergy|intolerance|hypersensitivity) to (?P<name>[a-z][\w\-]*(?: [a-z][\w\-]*)?)"
        r"(?:\s*\((?P<paren>[^)]{1,40})\))?")
    _ALLERGY_FILLER = frozenset({"a", "an", "the", "known", "reported", "documented", "severe", "mild", "drug",
                                 "food", "seasonal", "environmental", "medication", "any", "no", "with", "and",
                                 "has", "have", "reports", "of", "history", "possible", "probable", "suspected"})
    #: Diagnoses stated in prose ("history of type 2 diabetes and
    #: hypertension", "diagnosed with COPD", "PMH significant for CKD 3").
    _HISTORY_OF = re.compile(
        r"(?i)\b(?:(?:past )?(?:medical )?history (?:of|significant for|includes?)|pmh(?: of| significant for| includes?)?"
        r"|h/o|hx of|diagnosed with|known (?:case|history) of|background of)\s+"
        r"(?P<list>.+?)(?=[.;\n]|\s+(?:presents?|presenting|presented|who|admitted|is|was|now|here|with (?:a |an )?"
        r"(?:\d|two|three|several|new|worsening|acute))\b|$)")
    _ASSESSMENT_HEADING = re.compile(
        r"(?im)^\s*(?:assessment(?:\s*(?:and|&|/)\s*plan)?|impression(?:\s*(?:and|&|/)\s*plan)?|a\s*/\s*p|a\s*&\s*p|"
        r"problem list|active problems|plan)\s*:?\s*$|^\s*(?:assessment(?:\s*(?:and|&|/)\s*plan)?|impression|a/p|a&p)\s*:\s*(?=\S)")
    _ASSESSMENT_ITEM = re.compile(r"^\s*(?:#\s*\d*|\d{1,2}[.)]|[-•*])\s+(?P<item>\S.*)$")

    #: The CHA2DS2-VASc items: stroke risk in atrial fibrillation
    #: (Lip et al., Chest 2010). Words match in any case, abbreviations in
    #: capitals, both at word boundaries and only where not negated.
    _AF_WORDS = (r"atrial fibrillation", r"atrial flutter", r"a\.? ?fib", r"a-fib", r"afib", r"paf")
    _AF_ABBREV = (r"AF", r"AFib", r"PAF", r"AFL")
    _CHA2DS2_VASC_ITEMS = (
        ("heart_failure", 1, (r"congestive heart failure", r"heart failure", r"cardiac failure",
                              r"lv(?:ef)? dysfunction", r"left ventricular dysfunction",
                              r"reduced ejection fraction"), (r"CHF", r"HF", r"HFrEF", r"HFpEF", r"CCF")),
        ("hypertension", 1, (r"hypertension", r"hypertensive", r"high blood pressure"), (r"HTN",)),
        ("diabetes", 1, (r"(?<!pre-)(?<!pre)(?<!gestational )diabetes(?! insipidus)", r"diabetic", r"t[12]dm",
                         r"n?iddm"), (r"DM", r"T2DM", r"T1DM")),
        ("stroke_tia_thromboembolism", 2, (r"stroke", r"transient isch(?:a)?emic attack", r"thromboembolism",
                                           r"systemic embol\w*", r"cerebrovascular accident",
                                           r"cerebral infarct\w*"), (r"TIA", r"CVA")),
        ("vascular_disease", 1, (r"myocardial infarction", r"peripheral (?:arterial|artery|vascular) disease",
                                 r"aortic plaque", r"coronary artery disease"),
         (r"MI", r"NSTEMI", r"STEMI", r"PAD", r"PVD", r"CAD")),
    )
    #: Medicines that lower blood pressure: Framingham uses the treated
    #: systolic coefficient for patients on them.
    _ANTIHYPERTENSIVE = re.compile(
        r"(?i)\b(?:\w+(?:pril|sartan|dipine|olol|alol)|hydrochlorothiazide|hctz|chlorthalidone|indapamide|"
        r"spironolactone|eplerenone|furosemide|torsemide|bumetanide|doxazosin|prazosin|terazosin|hydralazine|"
        r"clonidine|methyldopa|verapamil|diltiazem|minoxidil)\b|\b(?:on|taking) antihypertensives?\b|"
        r"\btreated hypertension\b")

    def _field_labels(self) -> Tuple[str, ...]:
        """Every label this block reads: in a paragraph that runs its fields
        together, one field's value ends where the next of them begins."""
        cached = getattr(type(self), "_FIELD_LABELS", None)
        if cached is None:
            cached = tuple({*self._ALLERGY_LABELS, *self._DIAGNOSIS_LABELS, *self._MEDICATION_LABELS,
                            *self._PROCEDURE_LABELS, *self._CODE_STATUS_LABELS, *self.FACT_ROLES,
                            *(lab for spec in self.FACT_METRICS.values() for lab in spec["labels"]),
                            "vitals", "vital signs", "labs", "laboratory", "plan", "assessment", "impression",
                            "history", "disposition", "follow-up", "condition"})
            type(self)._FIELD_LABELS = cached
        return cached

    def _labelled_clinical(self, text: str, labels, kind: str) -> List[Dict]:
        """The clinical facts a document lists under its own labels
        ("Allergies: Penicillin (anaphylaxis)", "Secondary Diagnoses: ...",
        a bulleted "Discharge Medications:" section)."""
        found = []
        for item in df.labelled_items(text, labels, self._field_labels()):
            value = item["value"]
            entity: Dict[str, Any] = {"type": kind, "value": value, "confidence": 0.9,
                                      "context": "" if getattr(self, "_redacting_phi", True) else item["line"],
                                      "metadata": {"label": item["label"]}}
            if item["details"]:
                entity["metadata"]["details"] = item["details"]
            found.append(entity)
        return found

    def _extract_diagnoses(self, text: str) -> List[Dict]:
        """Diagnoses the document lists under its own labels (with codes),
        states in prose ("history of type 2 diabetes and hypertension",
        "diagnosed with COPD") or numbers under its assessment; ICD-10 codes;
        and common conditions the note asserts (not "No history of stroke")."""
        found = []
        for entity in self._labelled_clinical(text, self._DIAGNOSIS_LABELS, "diagnosis"):
            if self._NONE_STATED.match(entity["value"]):
                continue
            codes = [d for d in entity["metadata"].get("details", []) if self._ICD10_CODE.match(d)]
            if codes:
                entity["metadata"]["icd10"] = codes
            label = entity["metadata"]["label"].lower()
            rank = next((r for r in ("principal", "primary", "secondary", "admitting", "discharge", "final",
                                     "differential") if r in label), None)
            if rank:
                entity["metadata"]["rank"] = rank
            found.append(entity)

        redact = getattr(self, "_redacting_phi", True)

        def add(value, source, start, end, confidence=0.85):
            value = re.sub(r"\s+", " ", value).strip(" ,;:-–—")
            value = re.sub(r"(?i)^(?:a|an|the|known|chronic history of)\s+", "", value)
            if not (3 <= len(value) <= 80) or value[0].isdigit() or self._NONE_STATED.match(value):
                return
            low = value.lower()
            if any(re.search(rf"\b{re.escape(low)}\b", f["value"].lower())
                   or re.search(rf"\b{re.escape(f['value'].lower())}\b", low) for f in found):
                return  # the same problem, already read ("type 2 diabetes mellitus")
            found.append({"type": "diagnosis", "value": value, "confidence": confidence,
                          "context": "" if redact else self._entity_context(text, start - 30, end + 30),
                          "metadata": {"source": source}})

        # prose: "history of X, Y and Z", "diagnosed with X"
        for m in self._HISTORY_OF.finditer(text):
            if self._negated(text, m.start(), m.start() + 1):
                continue
            for item in re.split(r",\s*(?:and\s+|or\s+)?|;\s*|\s+and\s+|\s+as well as\s+", m.group("list")):
                add(item, "history", m.start("list"), m.end("list"))
        # the assessment's numbered / bulleted problems: "1. Community-
        # acquired pneumonia, right lower lobe - start ceftriaxone ..."
        lines = text.split("\n")
        for idx, line in enumerate(lines):
            if not self._ASSESSMENT_HEADING.match(line):
                continue
            for follow in lines[idx + 1:idx + 30]:
                if not follow.strip():
                    continue
                item = self._ASSESSMENT_ITEM.match(follow)
                if not item:
                    break
                problem = re.split(r"\s[-–—]\s|:\s|\.\s|\.$|\s+(?:-|–|—)?\s*(?:start|continue|plan|treat|hold)\b",
                                   item.group("item"), maxsplit=1)[0]
                pos = text.find(follow)
                add(problem, "assessment", pos, pos + len(follow), 0.9)

        listed_codes = {c for e in found for c in e["metadata"].get("icd10", [])}
        listed = " | ".join(e["value"].lower() for e in found)

        icd_pattern = r"\b[A-Z]\d{2}(?:\.\d{1,2})?\b"
        for match in re.finditer(icd_pattern, text):
            code = match.group(0)
            if code in listed_codes:
                continue  # already given with the diagnosis it codes
            if code[0].isalpha() and code[0].upper() not in {"I", "O", "U", "X", "Y", "Z"} or code[0].upper() in {"A", "B", "C", "D", "E", "F", "G", "H", "J", "K", "L", "M", "N", "P", "Q", "R", "S", "T", "V", "W"}:
                found.append({
                    "type": "icd10",
                    "value": code,
                    "confidence": 0.9,
                    "context": self._entity_context(text, match.start() - 30, match.end() + 30),
                })

        common_diagnoses = [
            "type 1 diabetes", "type 2 diabetes", "diabetes", "hypertension",
            "copd", "chf", "congestive heart failure", "cancer", "asthma",
            "pneumonia", "sepsis", "stroke", "myocardial infarction", "atrial fibrillation",
            "depression", "anxiety", "chronic kidney disease", "ckd", "anemia"
        ]
        for dx in common_diagnoses:
            if dx in listed:
                continue  # part of a diagnosis the document lists
            m = self._asserted(text, (re.escape(dx),))
            if m:
                listed += " | " + dx
                found.append({
                    "type": "diagnosis",
                    "value": dx,
                    "confidence": 0.8,
                    "context": self._entity_context(text, m.start() - 30, m.end() + 30),
                })

        return self._deduplicate_entities(found)

    def _extract_medications(self, text: str) -> List[Dict]:
        """Medication names with dose, route and frequency: the document's
        own medication list, then medicines named in prose ("takes metformin
        1000 mg twice daily", "start ceftriaxone 1 g IV daily")."""
        common_meds = [
            "metformin", "lisinopril", "atorvastatin", "amoxicillin", "azithromycin",
            "omeprazole", "levothyroxine", "amlodipine", "metoprolol", "losartan",
            "albuterol", "gabapentin", "hydrochlorothiazide", "sertraline", "fluoxetine",
            "ibuprofen", "acetaminophen", "aspirin", "warfarin", "apixaban",
            "insulin", "furosemide", "pantoprazole", "prednisone", "tramadol",
            "oxycodone", "morphine", "ondansetron", "cephalexin", "ciprofloxacin"
        ]
        found = []
        for entity in self._labelled_clinical(text, self._MEDICATION_LABELS, "medication"):
            if self._NONE_STATED.match(entity["value"]):
                continue
            m = self._DOSE.match(entity["value"])
            if m:
                rest = m.group("rest")
                route = self._ROUTE.search(rest)
                frequency = rest[route.end():] if route else rest
                entity["metadata"]["line"] = entity["value"]
                entity["value"] = m.group("name").strip()
                entity["metadata"]["dose"] = m.group("dose").strip()
                if route:
                    entity["metadata"]["route"] = route.group(1)
                if frequency.strip(" ,;"):
                    entity["metadata"]["frequency"] = frequency.strip(" ,;")
            found.append(entity)

        def listed(name):
            return any(re.search(rf"\b{re.escape(name.lower())}\b", e["value"].lower()) for e in found)

        # medicines given in prose, each read with the dose, route and
        # frequency that follow it
        for m in self._PROSE_DOSE.finditer(text):
            name = m.group("name")
            low = name.lower()
            if low in self._NOT_DRUG_WORDS or listed(low) or self._in_allergy_statement(text, m.start(), m.end()):
                continue
            verb = self._GIVING_VERB.search(text[max(0, m.start() - 40):m.start()])
            if not (m.group("route") or m.group("freq") or verb or low in common_meds):
                continue
            metadata = {"dose": re.sub(r"\s+", " ", m.group("dose"))}
            if m.group("route"):
                metadata["route"] = m.group("route")
            if m.group("freq"):
                metadata["frequency"] = m.group("freq")
            if verb:
                metadata["action"] = verb.group("verb").lower()
            found.append({"type": "medication", "value": low if name[0].islower() else name,
                          "confidence": 0.85 if low not in common_meds else 0.9,
                          "context": self._entity_context(text, m.start() - 20, m.end() + 20),
                          "metadata": metadata})

        # well-known medicines named without a dose
        text_lower = text.lower()
        for med in common_meds:
            if listed(med):
                continue
            match = next((hit for hit in re.finditer(rf"\b{med}\b", text_lower)
                          if not self._in_allergy_statement(text, hit.start(), hit.end())), None)
            if match:
                window = text[match.end():match.end() + 60]
                metadata = {}
                freq_match = re.search(r"((?:once|twice|three times|four times|daily|bid|tid|qid|q\d+h|prn|nightly)"
                                       r"\s*(?:daily|a day|per day)?)", window, re.IGNORECASE)
                if freq_match and not re.search(r"[.;\n]", window[:freq_match.start()]):
                    metadata["frequency"] = freq_match.group(1)
                verb = self._GIVING_VERB.search(text[max(0, match.start() - 40):match.start()])
                if verb:
                    metadata["action"] = verb.group("verb").lower()
                found.append({"type": "medication", "value": med, "confidence": 0.8,
                              "context": self._entity_context(text, match.start() - 20, match.end() + 60),
                              "metadata": metadata})

        return self._deduplicate_entities(found)

    _ALLERGY_WORD = re.compile(r"(?i)\b(?:allerg\w*|intoleran\w*|hypersensitiv\w*|adverse (?:drug )?reactions?|"
                               r"anaphyla\w*)")

    def _in_allergy_statement(self, text: str, start: int, end: int) -> bool:
        """Is a medicine named at text[start:end] the subject of an allergy
        ("Allergies: amoxicillin (rash)", "allergic to codeine", "a
        penicillin allergy") rather than a medicine the patient takes? The
        allergy wording must be in the same sentence, with no other field's
        "Label:" between it and the name."""
        if re.match(r"\s*(?:\([^)]{0,40}\)\s*)?(?:allergy|intolerance|hypersensitivity)\b", text[end:end + 60],
                    re.IGNORECASE):
            return True
        head = text[max(0, start - 200):start]
        head = re.split(r"[.;\n](?!\d)\s*", head)[-1]
        hits = list(self._ALLERGY_WORD.finditer(head))
        if not hits:
            return False
        after = head[hits[-1].end():]
        # the allergy wording introduces a list the name is in
        if not re.match(r"\s*(?:[:=(\-–]|to\b|includ\w*|consist\w* of\b|are\b|were\b|is\b|was\b)", after,
                        re.IGNORECASE):
            return False
        return not re.search(r"[A-Za-z][\w/-]*\s*:\s", after.lstrip(" \t:"))

    def _extract_allergies(self, text: str) -> List[Dict]:
        """Allergies with their reactions: the document's allergy list, and
        prose ("allergic to penicillin, which causes hives", "a sulfa
        allergy (rash)", "intolerance to codeine")."""
        found = []
        text_lower = text.lower()
        if "nkda" in text_lower or "no known drug allergies" in text_lower or "no known allergies" in text_lower:
            found.append({"type": "allergy", "value": "No known drug allergies", "confidence": 0.95,
                          "context": ""})

        for entity in self._labelled_clinical(text, self._ALLERGY_LABELS, "allergy"):
            if self._NONE_STATED.match(entity["value"]):
                if not any(f["value"] == "No known drug allergies" for f in found):
                    found.append({"type": "allergy", "value": "No known drug allergies", "confidence": 0.95,
                                  "context": ""})
                continue
            details = entity["metadata"].pop("details", [])
            if details:
                entity["metadata"]["reaction"] = "; ".join(details)
            found.append(entity)

        def add(name, reaction, m):
            words = name.split()
            while words and words[0].lower() in self._ALLERGY_FILLER:
                words.pop(0)
            name = " ".join(words).strip(" ,.;")
            if len(name) < 3 or name.lower() in self._ALLERGY_FILLER or self._negated(text, m.start(), m.end()):
                return
            if any(f["value"].lower() == name.lower() for f in found):
                return
            entity = {"type": "allergy", "value": name, "confidence": 0.85,
                      "context": self._entity_context(text, m.start() - 20, m.end() + 20)}
            if reaction:
                entity["metadata"] = {"reaction": reaction.strip(" ,.;")}
            found.append(entity)

        for rx in (self._ALLERGIC_TO, self._NAMED_ALLERGY, self._ALLERGY_TO):
            for m in rx.finditer(text):
                add(m.group("name"), m.groupdict().get("paren") or m.groupdict().get("reaction"), m)
        return self._deduplicate_entities(found)

    def _negated(self, text: str, start: int, end: int) -> bool:
        """Is the mention at text[start:end] negated, hypothetical or
        someone else's? Looks back through its own clause and a few words
        ahead ("stroke was ruled out")."""
        head = text[max(0, start - 160):start]
        stops = list(self._NEGATION_END.finditer(head))
        if stops:
            head = head[stops[-1].end():]
        if self._NEGATION.search(" ".join(head.split()[-10:])):
            return True
        tail = re.split(r"[.;\n]", text[end:end + 60], maxsplit=1)[0]
        return bool(self._NEGATED_AFTER.match(tail))

    def _asserted(self, text: str, words=(), abbreviations=()):
        """The first mention that is not negated: ``words`` (regex
        fragments) in any case, ``abbreviations`` in capitals, both at word
        boundaries; or None."""
        patterns = []
        if words:
            patterns.append(re.compile(r"(?i)\b(?:" + "|".join(words) + r")\b"))
        if abbreviations:
            patterns.append(re.compile(r"\b(?:" + "|".join(abbreviations) + r")\b"))
        hits = sorted((m for rx in patterns for m in rx.finditer(text)), key=lambda m: m.start())
        for m in hits:
            if not self._negated(text, m.start(), m.end()):
                return m
        return None

    def _smoking_status(self, text: str) -> Optional[str]:
        """current / former / never, as the note states it, or None when it
        says nothing. Only a current smoker counts as a smoker for risk
        equations."""
        status = None
        for m in re.finditer(r"(?i)\b(?:smok\w*|tobacco|cigarettes?|cigs|pack[- ]years?|nicotine)\b", text):
            clause = re.split(r"[.;\n]", text[max(0, m.start() - 60):m.start()])[-1] + \
                re.split(r"[.;\n]", text[m.start():m.end() + 40])[0]
            low = clause.lower()
            if re.search(r"\b(?:former|ex-?|previous|past|quit|stopped|gave up|until)\b|\bex-?smok", low):
                kind = "former"
            elif re.search(r"\b(?:non-?|never)[\s-]?smok|\bnever smoked\b|\bdoes not smoke\b|\bdoesn't smoke\b", low) \
                    or self._negated(text, m.start(), m.end()):
                kind = "never"
            else:
                kind = "current"
            if kind == "current":
                return "current"
            status = status or kind
        return status

    def _vital(self, kind: str, m) -> Optional[Dict[str, Any]]:
        groups = m.groupdict()
        unit = (groups.get("u") or "").strip()
        if kind == "height" and groups.get("ft"):
            inches = float(groups["ft"]) * 12 + float(groups.get("inch") or 0)
            metres = round(inches * 0.0254, 3)
            raw = f"{groups['ft']} ft" + (f" {groups['inch']} in" if groups.get("inch") else "")
            return {"value": raw, "unit": "ft/in", "si_value": metres, "si_unit": "m"} if 0.5 <= metres <= 2.5 else None
        value = groups.get("v")
        if value is None:
            return None
        if kind == "bp":
            systolic, diastolic = int(groups["sys"]), int(groups["dia"])
            if not (50 <= systolic <= 300 and 20 <= diastolic <= 200 and systolic > diastolic):
                return None
            return {"value": value.replace(" ", ""), "unit": "mmHg", "systolic": systolic, "diastolic": diastolic}
        number = float(value)
        low = unit.lower()
        if kind == "temp":
            if not low:
                if m.group(0).lstrip()[:1] == "T" and not m.group(0).lower().lstrip().startswith("temp"):
                    return None  # a bare "T 37" is not certainly a temperature
                low = "c" if 30 <= number <= 45 else "f" if 86 <= number <= 113 else ""
            celsius = number if low.startswith("c") else (number - 32) * 5 / 9 if low.startswith("f") else None
            if celsius is None or not 30 <= celsius <= 45:
                return None
            return {"value": value, "unit": "C" if low.startswith("c") else "F", "si_value": round(celsius, 1),
                    "si_unit": "C"}
        if kind == "weight":
            kg = number * 0.45359237 if low.startswith(("lb", "pound")) else number
            if not 0.3 <= kg <= 400:
                return None
            return {"value": value, "unit": "lb" if low.startswith(("lb", "pound")) else "kg",
                    "si_value": round(kg, 2), "si_unit": "kg"}
        if kind == "height":
            if low.startswith("c"):
                metres, unit = number / 100, "cm"
            elif low in ("in", "inches", '"'):
                metres, unit = number * 0.0254, "in"
            else:
                metres, unit = number, "m"
            if not 0.3 <= metres <= 2.5:
                return None
            return {"value": value, "unit": unit, "si_value": round(metres, 3), "si_unit": "m"}
        limits = {"hr": (20, 300), "rr": (4, 80), "spo2": (50, 100)}[kind]
        if not limits[0] <= number <= limits[1]:
            return None
        return {"value": value, "unit": {"hr": "bpm", "rr": "/min", "spo2": "%"}[kind]}

    def _lab(self, text: str, name: str) -> Optional[Dict[str, Any]]:
        """The first reading of a lab the calculators use, with its unit
        when the note gives one ("creatinine 1.4 mg/dL", "Cr of 124
        umol/L", "Total cholesterol: 5.2 mmol/L")."""
        pattern = (r"(?i:" + self._LAB_LABELS[name] + r")\b\s*(?:\([^)]{0,12}\)\s*)?"
                   r"(?:[:=]\s*|\s+(?:(?:was|is|of|at|level|levels|now)\s+){1,2}|\s*)"
                   r"(?P<v>\d+(?:\.\d+)?)\s*(?i:" + self._LAB_UNIT + r")(?![A-Za-z])")
        for m in re.finditer(pattern, text):
            return {"value": float(m.group("v")), "unit": (m.group("u") or "").replace("μ", "µ") or None}
        return None

    def _lab_in(self, text: str, name: str, unit: str) -> Optional[Dict[str, Any]]:
        """A lab reading converted to the unit a calculator needs. A value
        with no unit is read in the unit its size implies (creatinine 124
        can only be umol/L) and the basis is recorded."""
        lab = self._lab(text, name)
        if lab is None:
            return None
        value, given = lab["value"], (lab["unit"] or "").lower().replace("µ", "u").replace("mcmol", "umol")
        factors = {  # to the calculator's unit
            ("creatinine", "umol/l"): 1 / 88.42, ("total_cholesterol", "mmol/l"): 38.67, ("hdl", "mmol/l"): 38.67,
            ("bilirubin", "umol/l"): 1 / 17.1, ("albumin", "g/l"): 0.1,
        }
        basis = "stated"
        if not given:
            implied = {"creatinine": (20, "umol/l"), "total_cholesterol": (25, "mmol/l"), "hdl": (5, "mmol/l"),
                       "bilirubin": (40, "umol/l"), "albumin": (10, "g/l")}.get(name)
            if implied and (value > implied[0]) == (implied[1] in ("umol/l", "g/l")):
                given, basis = implied[1], "implied_by_magnitude"
            else:
                given, basis = unit.lower(), "implied_by_magnitude" if implied else "unitless"
        factor = factors.get((name, given), 1.0 if given in (unit.lower(), "") else None)
        if factor is None:
            return None
        return {"value": round(value * factor, 3), "unit": unit, "as_stated": value,
                "stated_unit": lab["unit"], "unit_basis": basis}

    def _clinical_grade(self, text: str, word: str):
        """(points, description) for ascites or encephalopathy in Child-Pugh
        terms: none 1, mild / grade 1-2 / controlled 2, moderate-severe /
        grade 3-4 / tense / refractory 3; None when not mentioned."""
        for m in re.finditer(r"(?i)\b" + word + r"\b", text):
            clause = re.split(r"[.;\n]", text[max(0, m.start() - 40):m.start()])[-1] + \
                re.split(r"[.;\n]", text[m.start():m.end() + 40])[0]
            low = clause.lower()
            if self._negated(text, m.start(), m.end()) or re.search(
                    word + r"\s*[:=]?\s*(?:none|absent|nil|no)\b", low):
                return 1, "none"
            if re.search(r"\b(?:severe|moderate|tense|large|massive|refractory|grade\s*(?:iii|iv|3|4)|coma)\b", low):
                return 3, "moderate-severe"
            if re.search(r"\b(?:mild|slight|small|trace|minimal|controlled|grade\s*(?:i|ii|1|2)|on (?:diuretics|lactulose))\b",
                         low):
                return 2, "mild"
            return 2, "present, grade not stated"
        return None

    _VITAL_METRICS = {"bp": "blood_pressure", "hr": "heart_rate", "temp": "temperature", "rr": "respiratory_rate",
                      "spo2": "oxygen_saturation", "weight": "weight", "height": "height"}

    def _vitals_as_metrics(self, vitals: List[Dict], metrics: Dict[str, Any]) -> None:
        """A vital sign the note states in prose ("pulse of 96", "T 38.6 C",
        "BP was 142/88") is a stated metric too, where no labelled figure
        gave it."""
        for vital in vitals:
            name = self._VITAL_METRICS[vital["type"]]
            if (metrics.get(name) or {}).get("value") is not None:
                continue
            metric = {"name": name, "source": "document", "unit": vital.get("unit"), "confidence": 0.85,
                      "context": vital.get("context", "")}
            if vital["type"] == "bp":
                metric.update({"value": vital["value"], "systolic": vital["systolic"], "diastolic": vital["diastolic"]})
            elif vital["type"] == "height" and vital.get("unit") == "ft/in":
                metric.update({"value": vital["si_value"], "unit": "m", "as_stated": vital["value"]})
            else:
                metric["value"] = float(vital["value"])
            if vital.get("si_value") is not None and vital.get("si_unit") != vital.get("unit"):
                metric["si_value"], metric["si_unit"] = vital["si_value"], vital["si_unit"]
            metrics[name] = metric

    def _extract_vitals(self, text: str) -> List[Dict]:
        """Vital signs with their units, as labelled lines or prose ("BP was
        142/88", "pulse of 96", "T 38.6 C", "weighs 180 lbs", "Ht 5'7\"").
        ``value`` is the reading as written; ``si_value`` is in kg, m or °C."""
        found = []
        for kind, label, reading in self._VITAL_PATTERNS:
            for m in re.finditer(label + self._VITAL_LINK + reading, text):
                vital = self._vital(kind, m)
                if vital:
                    vital.update({"type": kind, "confidence": 0.9,
                                  "context": self._entity_context(text, m.start() - 20, m.end() + 20)})
                    found.append(vital)
        return found

    def _extract_procedures(self, text: str) -> List[Dict]:
        """Extract CPT codes and procedure keywords."""
        found = [e for e in self._labelled_clinical(text, self._PROCEDURE_LABELS, "procedure")
                 if not self._NONE_STATED.match(e["value"])]

        # CPT codes (5 digits)
        cpt_pattern = r"\b\d{5}\b"
        for match in re.finditer(cpt_pattern, text):
            code = match.group(0)
            # Avoid years / room numbers by requiring CPT context
            ctx = text[max(0, match.start() - 40):match.end() + 40]
            if re.search(r"\b(cpt|procedure|surgery|code)\b", ctx, re.IGNORECASE):
                found.append({
                    "type": "cpt",
                    "value": code,
                    "confidence": 0.85,
                    "context": ctx,
                })

        # Procedure keywords
        procedure_keywords = ["surgery", "biopsy", "endoscopy", "catheterization", "injection", "colonoscopy", "laparoscopy"]
        text_lower = text.lower()
        for kw in procedure_keywords:
            if kw in text_lower:
                idx = text_lower.find(kw)
                found.append({
                    "type": "procedure",
                    "value": kw,
                    "confidence": 0.8,
                    "context": self._entity_context(text, idx - 30, idx + len(kw) + 30),
                })

        return self._deduplicate_entities(found)

    def _extract_code_status(self, text: str) -> List[Dict]:
        """The resuscitation (code) status the document records."""
        return self._deduplicate_entities(
            self._labelled_clinical(text, self._CODE_STATUS_LABELS, "code_status"))

    def _extract_providers(self, text: str) -> List[Dict]:
        """Clinician names (stopping at the end of the name, never on the
        next line) and NPIs."""
        found = []
        for match in re.finditer(r"\b(?:Dr\.?|Doctor)[ \t]+(?=[A-Z])", text):
            name = df.read_name(text, match.end(), max_words=4)
            if not name or len(name) <= 2:
                continue
            cred = re.match(r",?[ \t]*(MD|DO|NP|PA-C|PA|RN|PharmD|MBBS|FRCP)\b", text[match.end() + len(name):])
            found.append({"type": "provider", "value": f"{name} ({cred.group(1) if cred else 'MD/DO'})",
                          "confidence": 0.85,
                          "context": self._entity_context(text, match.start() - 20, match.end() + len(name) + 20),
                          "metadata": {"credential": cred.group(1) if cred else "MD/DO"}})
        named = {f["value"].split(" (")[0] for f in found}
        for match in re.finditer(r"\b([A-Z][a-zA-Z\-']+(?:[ \t]+[A-Z][a-zA-Z\-']+){0,2}),?[ \t]+"
                                 r"(MD|DO|NP|PA-C|PA|RN|PharmD|MBBS)\b", text):
            name = match.group(1)
            if name in named or any(name in n for n in named) or name.split()[0].lower() in df.LABEL_WORDS:
                continue
            found.append({"type": "provider", "value": f"{name} ({match.group(2)})", "confidence": 0.85,
                          "context": self._entity_context(text, match.start() - 20, match.end() + 20),
                          "metadata": {"credential": match.group(2)}})

        for match in re.finditer(r"(?:NPI|national provider identifier)[:\s]+(\d{10})", text, re.IGNORECASE):
            found.append({"type": "npi", "value": match.group(1), "confidence": 0.95, "context": ""})
        return self._deduplicate_entities(found)

    def _extract_facilities(self, text: str) -> List[Dict]:
        """Facility names: capitalised words on one line ending in a
        facility word ("Larchmont Valley Regional Hospital"), never the
        sentence or heading before them."""
        found = []
        word = r"(?:[A-Z][A-Za-z0-9'&\.\-]*|of|the|and|for|&)"
        suffix = (r"(?:Hospital|Clinic|Medical Cent(?:er|re)|Health System|Health Cent(?:er|re)|Laboratory|Lab|"
                  r"Urgent Care|Rehab(?:ilitation Cent(?:er|re))?|Infirmary|Hospice|Surgery Cent(?:er|re))")
        for match in re.finditer(rf"\b([A-Z][A-Za-z0-9'&\.\-]*(?:[ \t]+{word})*?[ \t]+{suffix})\b", text):
            words = match.group(1).split()
            while len(words) > 1 and (words[0].rstrip(":").lower() in df.LABEL_WORDS
                                      or words[0].lower() in ("the", "at", "to", "from")):
                words.pop(0)  # a heading or label word before the name
            name = " ".join(words)
            if len(name) > 3 and len(words) > 1:
                found.append({"type": "facility", "value": name, "confidence": 0.8,
                              "context": self._entity_context(text, match.start() - 30, match.end() + 30)})
        return self._deduplicate_entities(found)

    def _extract_document_date(self, text: str) -> Optional[str]:
        """Extract document date if explicitly labeled."""
        patterns = [
            r"(?:date|document date|report date)[:\s]+(\d{4}-\d{1,2}-\d{1,2}|\d{1,2}/\d{1,2}/\d{2,4})",
        ]
        for pattern in patterns:
            match = re.search(pattern, text, re.IGNORECASE)
            if match:
                return match.group(1)
        return None

    # ------------------------------------------------------------------
    # CLINICAL METRICS & CALCULATIONS (private)
    # ------------------------------------------------------------------

    def _calculate_clinical_metrics(self, text: str, params: Dict) -> Dict[str, Any]:
        """Calculate clinical metrics from explicit params or extracted values."""
        vitals = self._extract_vitals(text)

        weight_kg = params.get("weight_kg")
        height_m = params.get("height_m")
        if weight_kg is None:
            weight_kg = self._extract_weight_kg(vitals, text)
        if height_m is None:
            height_m = self._extract_height_m(vitals, text)

        creatinine = params.get("creatinine")
        creatinine_read = None if creatinine is not None else self._lab_in(text, "creatinine", "mg/dL")
        if creatinine_read:
            creatinine = creatinine_read["value"]
        age = params.get("age") or self._extract_age(text)
        gender = params.get("gender") or self._extract_gender(text)

        cholesterol, hdl = params.get("cholesterol"), params.get("hdl")
        if cholesterol is None:
            cholesterol = (self._lab_in(text, "total_cholesterol", "mg/dL") or {}).get("value")
        if hdl is None:
            hdl = (self._lab_in(text, "hdl", "mg/dL") or {}).get("value")
        bp = params.get("bp") or self._extract_bp_systolic(text)
        smoking = self._smoking_status(text)
        smoker = params.get("smoker", smoking == "current")
        diabetes = params.get("diabetes", self._asserted(text, *self._CHA2DS2_VASC_ITEMS[2][2:]) is not None)
        bp_treated = params.get("bp_treated", bool(self._ANTIHYPERTENSIVE.search(text)))

        egfr = self._extract_egfr(creatinine, age, gender)
        if creatinine_read and egfr.get("value") is not None:
            egfr["inputs"]["creatinine_as_stated"] = creatinine_read["as_stated"]
            egfr["inputs"]["creatinine_unit_as_stated"] = creatinine_read["stated_unit"]
            egfr["inputs"]["creatinine_unit_basis"] = creatinine_read["unit_basis"]
        cardiac = self._extract_cardiac_risk(age, cholesterol, hdl, bp, smoker, diabetes, gender, bp_treated)
        cardiac.setdefault("inputs", {})["smoking_status"] = smoking

        return {
            "bmi": self._extract_bmi(weight_kg, height_m),
            "egfr": egfr,
            "cardiac_risk": cardiac,
            "apgar": self._extract_apgar_score(params.get("apgar")),
            "glasgow": self._extract_glasgow_coma_score(params.get("gcs")),
            "wells_score": self._extract_wells_score(text, params, vitals),
            "chads2_vasc": self._extract_chads2_vasc_score(text, params, age, gender),
            "child_pugh": self._extract_child_pugh_score(text, params),
        }

    def _extract_weight_kg(self, vitals: List[Dict], text: str) -> Optional[float]:
        for v in vitals:
            if v["type"] == "weight" and v.get("si_value") is not None:
                return v["si_value"]
        return None

    def _extract_height_m(self, vitals: List[Dict], text: str) -> Optional[float]:
        for v in vitals:
            if v["type"] == "height" and v.get("si_value") is not None:
                return v["si_value"]
        return None

    def _extract_lab_value(self, text: str, labels: List[str]) -> Optional[float]:
        label_pattern = "|".join(re.escape(label) for label in labels)
        pattern = rf"(?:{label_pattern})[:\s]+([\-]?\d+(?:\.\d+)?)"
        for match in re.finditer(pattern, text, re.IGNORECASE):
            try:
                return float(match.group(1))
            except ValueError:
                continue
        return None

    def _extract_age(self, text: str) -> Optional[int]:
        patterns = (
            r"(?i)\b(\d{1,3})[\s-]*(?:year|yr)s?[\s-]*old\b",
            r"(?i)\b(\d{1,3})\s*(?:y/o|y\.o\.?|yo|yrs?\.? old)(?![A-Za-z])",
            r"(?i)\b(?:age|aged)\s*[:=]?\s*(\d{1,3})\b",
            r"\b(\d{1,3})\s?[FM]\b(?=\s*,|\s+(?:with|presents?|presenting|who|admitted|here|s/p|w/|h/o|pmh)\b)",
        )
        for pattern in patterns:
            match = re.search(pattern, text)
            if match and 0 < int(match.group(1)) <= 120:
                return int(match.group(1))
        return None

    def _extract_gender(self, text: str) -> Optional[str]:
        """The patient's sex as the note records it: a Sex/Gender field, a
        "67-year-old woman" / "54 y/o M" description, then sex words, then
        pronouns only when they all point one way."""
        def norm(word):
            return "female" if word.lower() in ("female", "f", "woman", "lady", "girl") else "male"
        m = re.search(r"(?i)\b(?:sex|gender)\s*[:=/]?\s*(female|male|woman|man|f|m)\b", text)
        if m:
            return norm(m.group(1))
        m = re.search(r"(?i)\b\d{1,3}[\s-]*(?:year|yr)s?[\s-]*old[\s-]+(female|male|woman|man|lady|gentleman|girl|boy)\b",
                      text) or re.search(r"\b\d{1,3}\s*(?:y/o|y\.o\.?|yo|yrs?)\s*(F|M|female|male)\b", text) \
            or re.search(r"\b\d{1,3}\s?(F|M)\b(?=\s*,|\s+(?:with|presents?|presenting|who|admitted|here|s/p|w/|h/o|pmh)\b)",
                         text)
        if m:
            return norm(m.group(1))
        female = len(re.findall(r"(?i)\b(?:female|woman|lady|girl)\b", text))
        male = len(re.findall(r"(?i)\b(?:male|man|gentleman|boy)\b", text))
        if female != male and (female == 0 or male == 0):
            return "female" if female else "male"
        she = len(re.findall(r"(?i)\b(?:she|her|hers|herself)\b", text))
        he = len(re.findall(r"(?i)\b(?:he|him|his|himself)\b", text))
        if she >= 3 * he and she:
            return "female"
        if he >= 3 * she and he:
            return "male"
        return None

    def _extract_bp_systolic(self, text: str) -> Optional[int]:
        for kind, label, reading in self._VITAL_PATTERNS:
            if kind == "bp":
                m = re.search(label + self._VITAL_LINK + reading, text)
                if m:
                    return int(m.group("sys"))
        return None

    def _extract_bmi(self, weight_kg: Optional[float], height_m: Optional[float]) -> Dict[str, Any]:
        if weight_kg is None or height_m is None or height_m <= 0:
            return {"name": "bmi", "value": None, "inputs": {"weight_kg": weight_kg, "height_m": height_m}, "error": "Missing weight or height"}
        bmi = weight_kg / (height_m ** 2)
        interpretation = "normal"
        if bmi < 18.5:
            interpretation = "underweight"
        elif bmi < 25:
            interpretation = "normal"
        elif bmi < 30:
            interpretation = "overweight"
        else:
            interpretation = "obese"
        return {"name": "bmi", "value": round(bmi, 2), "inputs": {"weight_kg": weight_kg, "height_m": height_m}, "unit": "kg/m²", "interpretation": interpretation, "confidence": 1.0}

    def _extract_egfr(self, creatinine: Optional[float], age: Optional[int], gender: Optional[str]) -> Dict[str, Any]:
        """eGFR using 2021 CKD-EPI race-free equation."""
        if creatinine is None or age is None or gender is None:
            return {"name": "egfr", "value": None, "inputs": {"creatinine": creatinine, "age": age, "gender": gender}, "error": "Missing creatinine, age, or gender"}
        try:
            female = gender.lower() == "female"
            # 2021 CKD-EPI creatinine equation
            if female:
                kappa = 0.7
                alpha = -0.241
                female_factor = 1.012
            else:
                kappa = 0.9
                alpha = -0.302
                female_factor = 1.0

            min_term = min(creatinine / kappa, 1.0)
            max_term = max(creatinine / kappa, 1.0)
            egfr = 142.0 * (min_term ** alpha) * (max_term ** -1.200) * (0.9938 ** age) * female_factor
            interpretation = "normal"
            if egfr < 60:
                interpretation = "decreased"
            if egfr < 30:
                interpretation = "severe"
            return {"name": "egfr", "value": round(egfr, 2), "inputs": {"creatinine": creatinine, "age": age, "gender": gender}, "unit": "mL/min/1.73m²", "interpretation": interpretation, "confidence": 1.0}
        except Exception as exc:
            return {"name": "egfr", "value": None, "inputs": {"creatinine": creatinine, "age": age, "gender": gender}, "error": str(exc), "error_kind": error_kind(exc)}

    def _extract_cardiac_risk(self, age: Optional[int], cholesterol: Optional[float], hdl: Optional[float],
                              bp: Optional[int], smoker: bool, diabetes: bool, gender: Optional[str],
                              bp_treated: bool = False) -> Dict[str, Any]:
        """10-year general cardiovascular risk, Framingham Heart Study
        (D'Agostino et al., Circulation 2008), lipid model: total and HDL
        cholesterol in mg/dL, systolic BP (treated or not), smoking,
        diabetes; defined for ages 30-74."""
        inputs = {"age": age, "cholesterol": cholesterol, "hdl": hdl, "bp": bp, "bp_treated": bp_treated,
                  "smoker": smoker, "diabetes": diabetes, "gender": gender}
        if age is None or cholesterol is None or hdl is None or bp is None or gender is None:
            return {"name": "cardiac_risk", "value": None, "inputs": inputs, "error": "Missing cardiac risk inputs"}
        if not 30 <= age <= 74:
            return {"name": "cardiac_risk", "value": None, "inputs": inputs,
                    "error": "Framingham 10-year risk is defined for ages 30-74"}
        try:
            female = gender.lower() == "female"
            if female:
                b_age, b_tc, b_hdl, b_sbp, b_sbp_t, b_smoke, b_dm, s0, mean = (
                    2.32888, 1.20904, -0.70833, 2.76157, 2.82263, 0.52873, 0.69154, 0.95012, 26.1931)
            else:
                b_age, b_tc, b_hdl, b_sbp, b_sbp_t, b_smoke, b_dm, s0, mean = (
                    3.06117, 1.12370, -0.93263, 1.93303, 1.99881, 0.65451, 0.57367, 0.88936, 23.9802)
            total = (b_age * math.log(age) + b_tc * math.log(cholesterol) + b_hdl * math.log(hdl)
                     + (b_sbp_t if bp_treated else b_sbp) * math.log(bp)
                     + (b_smoke if smoker else 0.0) + (b_dm if diabetes else 0.0))
            risk_pct = (1 - s0 ** math.exp(total - mean)) * 100
            interpretation = "high" if risk_pct >= 20 else "intermediate" if risk_pct >= 10 else "low"
            return {"name": "cardiac_risk", "value": round(risk_pct, 1), "inputs": inputs, "unit": "%",
                    "method": "Framingham general CVD (2008), lipid model", "interpretation": interpretation,
                    "confidence": 0.9}
        except Exception as exc:
            return {"name": "cardiac_risk", "value": None, "inputs": inputs, "error": str(exc),
                    "error_kind": error_kind(exc)}

    def _extract_apgar_score(self, apgar: Optional[Any]) -> Dict[str, Any]:
        """APGAR score 0-10."""
        if apgar is not None:
            try:
                score = int(apgar)
                return {"name": "apgar", "value": score, "inputs": {"apgar": apgar}, "interpretation": "normal" if score >= 7 else "low", "confidence": 1.0}
            except (ValueError, TypeError):
                pass
        return {"name": "apgar", "value": None, "inputs": {"apgar": apgar}, "error": "No APGAR provided"}

    def _extract_glasgow_coma_score(self, gcs: Optional[Any]) -> Dict[str, Any]:
        """Glasgow Coma Scale 3-15."""
        if gcs is not None:
            try:
                score = int(gcs)
                interpretation = "severe" if score <= 8 else ("moderate" if score <= 12 else "mild")
                return {"name": "glasgow", "value": score, "inputs": {"gcs": gcs}, "interpretation": interpretation, "confidence": 1.0}
            except (ValueError, TypeError):
                pass
        return {"name": "glasgow", "value": None, "inputs": {"gcs": gcs}, "error": "No GCS provided"}

    def _extract_wells_score(self, text: str, params: Dict, vitals: Optional[List[Dict]] = None) -> Dict[str, Any]:
        """Wells criteria for pulmonary embolism (Wells et al., 2000), from
        params or the note. Scored only where the note is weighing PE or DVT:
        an unmentioned criterion is not an absent one in any other note."""
        if "wells" in params:
            return {"name": "wells_score", "value": float(params["wells"]), "inputs": {"wells": params["wells"]},
                    "confidence": 1.0}
        # "PE" alone is as often the physical examination, so it counts
        # only where the note is ruling it in or out
        context = self._asserted(text, (r"pulmonary embol\w*", r"deep (?:vein|venous) thrombosis", r"wells"),
                                 (r"DVT", r"VTE")) or re.search(
            r"(?i)(?:\b(?:r/o|rule out|ruled out|query|suspected|concern for|evaluate for|workup for)\s+|\?\s*)"
            r"(?:pe\b|dvt\b|pulmonary embol)", text)
        if not context:
            return {"name": "wells_score", "value": None, "inputs": {},
                    "error": "Insufficient inputs: the document does not assess pulmonary embolism or DVT"}
        criteria = (
            ("clinical_signs_of_dvt", 3.0, (r"clinical signs of dvt", r"(?:unilateral |calf |leg )swelling",
                                           r"(?:calf|leg) (?:tenderness|pain)", r"pitting edema of the (?:left|right) leg"), ()),
            ("pe_most_likely_diagnosis", 3.0, (r"pe (?:is )?(?:the )?most likely", r"pulmonary embolism (?:is )?(?:the )?most likely",
                                               r"alternative diagnosis (?:is )?less likely"), ()),
            ("immobilization_or_recent_surgery", 1.5, (r"immobili[sz](?:ed|ation)", r"bed-?ridden", r"bedbound",
                                                       r"(?:recent |post-?operative |post-?op )surgery",
                                                       r"surgery (?:within|in) the (?:past|last) (?:4|four) weeks",
                                                       r"post-?operative day"), ()),
            ("previous_dvt_or_pe", 1.5, (r"(?:previous|prior|history of|h/o) (?:dvt|pe|pulmonary embol\w*|deep vein thrombosis|vte)",), ()),
            ("hemoptysis", 1.0, (r"ha?emoptysis", r"coughing (?:up )?blood"), ()),
            ("malignancy", 1.0, (r"malignancy", r"active cancer", r"metastatic", r"on chemotherapy",
                                 r"(?:\w+ )?carcinoma"), ()),
        )
        score, found = 0.0, []
        for name, points, words, abbrev in criteria:
            if self._asserted(text, words, abbrev):
                score += points
                found.append(name)
        heart_rate = next((float(v["value"]) for v in vitals or [] if v["type"] == "hr"), None)
        if (heart_rate is not None and heart_rate > 100) or self._asserted(text, (r"tachycardi\w*",)):
            score += 1.5
            found.append("heart_rate_over_100")
        interpretation = "PE likely" if score > 4 else "PE unlikely"
        return {"name": "wells_score", "value": score, "inputs": {"criteria_found": found, "heart_rate": heart_rate},
                "method": "Wells criteria for PE", "interpretation": interpretation,
                "risk_tier": "high" if score > 6 else "moderate" if score >= 2 else "low", "confidence": 0.75}

    def _extract_chads2_vasc_score(self, text: str, params: Dict, age: Optional[int] = None,
                                   gender: Optional[str] = None) -> Dict[str, Any]:
        """CHA2DS2-VASc stroke risk in atrial fibrillation: heart failure 1,
        hypertension 1, age >= 75 2, diabetes 1, prior stroke/TIA/
        thromboembolism 2, vascular disease 1, age 65-74 1, female 1. Scored
        only for a patient with AF whose age and sex the note gives."""
        if "chads2_vasc" in params:
            return {"name": "chads2_vasc", "value": int(params["chads2_vasc"]),
                    "inputs": {"chads2_vasc": params["chads2_vasc"]}, "confidence": 1.0}
        age = age if age is not None else self._extract_age(text)
        gender = gender or self._extract_gender(text)
        missing = [name for name, value in (("age", age), ("sex", gender)) if value is None]
        if not self._asserted(text, self._AF_WORDS, self._AF_ABBREV):
            missing.insert(0, "atrial fibrillation")
        if missing:
            return {"name": "chads2_vasc", "value": None, "inputs": {"age": age, "gender": gender},
                    "error": "Insufficient inputs: " + ", ".join(missing) + " not documented"}
        score, found = 0, []
        for name, points, words, abbreviations in self._CHA2DS2_VASC_ITEMS:
            if self._asserted(text, words, abbreviations):
                score += points
                found.append(name)
        if age >= 75:
            score, found = score + 2, found + ["age_75_plus"]
        elif age >= 65:
            score, found = score + 1, found + ["age_65_74"]
        if gender == "female":
            score, found = score + 1, found + ["female"]
        male_threshold = 2 if gender == "male" else 3
        interpretation = "low" if score == (0 if gender == "male" else 1) else (
            "high" if score >= male_threshold else "moderate")
        return {"name": "chads2_vasc", "value": score,
                "inputs": {"criteria_found": found, "age": age, "gender": gender},
                "interpretation": interpretation, "confidence": 0.85}

    def _extract_child_pugh_score(self, text: str, params: Dict) -> Dict[str, Any]:
        """Child-Pugh score (5-15): total bilirubin, albumin, INR, ascites
        and hepatic encephalopathy, each 1-3 points; class A 5-6, B 7-9,
        C 10-15. Scored only when the note gives all five."""
        if "child_pugh" in params:
            return {"name": "child_pugh", "value": int(params["child_pugh"]),
                    "inputs": {"child_pugh": params["child_pugh"]}, "confidence": 1.0}
        bilirubin = self._lab_in(text, "bilirubin", "mg/dL")
        albumin = self._lab_in(text, "albumin", "g/dL")
        inr = self._lab(text, "inr")
        points, inputs, missing = {}, {}, []
        if bilirubin:
            b = bilirubin["value"]
            points["bilirubin"], inputs["bilirubin_mg_dl"] = (1 if b < 2 else 2 if b <= 3 else 3), b
        if albumin:
            a = albumin["value"]
            points["albumin"], inputs["albumin_g_dl"] = (1 if a > 3.5 else 2 if a >= 2.8 else 3), a
        if inr and inr["value"] < 10:
            i = inr["value"]
            points["inr"], inputs["inr"] = (1 if i < 1.7 else 2 if i <= 2.3 else 3), i
        for name, word in (("ascites", r"ascites"), ("encephalopathy", r"(?:hepatic )?encephalopathy")):
            grade = self._clinical_grade(text, word)
            if grade:
                points[name], inputs[name] = grade
        missing = [k for k in ("bilirubin", "albumin", "inr", "ascites", "encephalopathy") if k not in points]
        if missing:
            return {"name": "child_pugh", "value": None, "inputs": inputs,
                    "error": "Insufficient inputs: " + ", ".join(missing) + " not documented"}
        score = sum(points.values())
        grade = "A" if score <= 6 else "B" if score <= 9 else "C"
        meaning = {"A": "A (well-compensated)", "B": "B (significant functional compromise)",
                   "C": "C (decompensated)"}[grade]
        return {"name": "child_pugh", "value": score, "class": grade, "inputs": {**inputs, "points": points},
                "interpretation": meaning, "confidence": 0.85}

    # ------------------------------------------------------------------
    # COMPLIANCE & REGULATORY CHECKING (private)
    # ------------------------------------------------------------------

    def _check_hipaa(self, text: str) -> Dict[str, Any]:
        """Detect HIPAA-related keywords and PHI indicators."""
        text_lower = text.lower()
        keywords = ["phi", "protected health information", "patient privacy", "authorization", "minimum necessary", "covered entity", "business associate"]
        # Also detect PHI presence
        phi_indicators = ["ssn", "mrn", "date of birth", "dob", "phone", "address", "email", "fax"]
        found = [kw for kw in keywords if kw in text_lower]
        phi_found = [kw for kw in phi_indicators if kw in text_lower]
        return {
            "regulation": "hipaa",
            "detected": bool(found) or bool(phi_found),
            "keywords_found": found + phi_found,
            "confidence": round(min(1.0, (len(found) + len(phi_found)) / 4.0), 2) if (found or phi_found) else 0.0,
        }

    def _check_fda_21_cfr(self, text: str) -> Dict[str, Any]:
        """Detect FDA 21 CFR Part 11 concepts."""
        text_lower = text.lower()
        keywords = ["21 cfr part 11", "electronic records", "electronic signature", "audit trail", "part 11", "fda 21 cfr"]
        found = [kw for kw in keywords if kw in text_lower]
        return {
            "regulation": "fda_21_cfr",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 2.0), 2) if found else 0.0,
        }

    def _check_clinical_trial_compliance(self, text: str) -> Dict[str, Any]:
        """Detect clinical trial compliance concepts."""
        text_lower = text.lower()
        keywords = ["good clinical practice", "gcp", "ich e6", "irb approval", "informed consent", "adverse event", "ae reporting", "clinical protocol"]
        found = [kw for kw in keywords if kw in text_lower]
        return {
            "regulation": "clinical_trial",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _check_gdpr_health(self, text: str) -> Dict[str, Any]:
        """Detect GDPR health data concepts."""
        text_lower = text.lower()
        keywords = ["special category data", "health data processing", "data subject consent", "right to erasure", "gdpr", "data retention"]
        found = [kw for kw in keywords if kw in text_lower]
        return {
            "regulation": "gdpr_health",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _check_joint_commission(self, text: str) -> Dict[str, Any]:
        """Detect Joint Commission / NPSG concepts."""
        text_lower = text.lower()
        keywords = ["national patient safety goals", "sentinel event", "medication reconciliation", "patient identification", "joint commission", "npsg"]
        found = [kw for kw in keywords if kw in text_lower]
        return {
            "regulation": "joint_commission",
            "detected": bool(found),
            "keywords_found": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    # ------------------------------------------------------------------
    # RISK SCORING (private)
    # ------------------------------------------------------------------

    def _score_readmission_risk(self, text: str) -> Dict[str, Any]:
        """Score readmission risk."""
        text_lower = text.lower()
        indicators = ["prior admission", "readmit", "comorbidities", "social determinants", "length of stay", "discharge planning"]
        found = [kw for kw in indicators if kw in text_lower]
        score = min(1.0, len(found) / 3.0)
        return {
            "category": "readmission",
            "score": round(score, 2),
            "level": self._risk_level(score),
            "indicators": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _score_medication_error_risk(self, text: str) -> Dict[str, Any]:
        """Score medication error risk."""
        text_lower = text.lower()
        indicators = ["look-alike", "sound-alike", "high-alert medication", "dosage range", "medication error", "wrong dose"]
        found = [kw for kw in indicators if kw in text_lower]
        score = min(1.0, len(found) / 3.0)
        return {
            "category": "medication_error",
            "score": round(score, 2),
            "level": self._risk_level(score),
            "indicators": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _score_infection_risk(self, text: str) -> Dict[str, Any]:
        """Score infection risk."""
        text_lower = text.lower()
        indicators = ["hai", "mrsa", "c. diff", "catheter days", "surgical site infection", "healthcare associated infection"]
        found = [kw for kw in indicators if kw in text_lower]
        score = min(1.0, len(found) / 3.0)
        return {
            "category": "infection",
            "score": round(score, 2),
            "level": self._risk_level(score),
            "indicators": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _score_fall_risk(self, text: str) -> Dict[str, Any]:
        """Score fall risk."""
        text_lower = text.lower()
        indicators = ["morse fall scale", "age > 65", "gait", "sedative", "antihypertensive", "fall risk", "history of falls"]
        found = [kw for kw in indicators if kw in text_lower]
        score = min(1.0, len(found) / 3.0)
        return {
            "category": "fall",
            "score": round(score, 2),
            "level": self._risk_level(score),
            "indicators": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _score_mortality_risk(self, text: str) -> Dict[str, Any]:
        """Score mortality risk."""
        text_lower = text.lower()
        indicators = ["sofa score", "apache ii", "sepsis", "organ failure", "icu admission", "mechanical ventilation", "shock"]
        found = [kw for kw in indicators if kw in text_lower]
        score = min(1.0, len(found) / 3.0)
        return {
            "category": "mortality",
            "score": round(score, 2),
            "level": self._risk_level(score),
            "indicators": found,
            "confidence": round(min(1.0, len(found) / 3.0), 2) if found else 0.0,
        }

    def _compute_overall_risk(self, text: str) -> Dict[str, Any]:
        """Combine individual risk scores into an overall score."""
        readmission = self._score_readmission_risk(text)
        med = self._score_medication_error_risk(text)
        infection = self._score_infection_risk(text)
        fall = self._score_fall_risk(text)
        mortality = self._score_mortality_risk(text)
        avg = (readmission["score"] + med["score"] + infection["score"] + fall["score"] + mortality["score"]) / 5.0
        return {
            "category": "overall_risk",
            "score": round(avg, 2),
            "level": self._risk_level(avg),
            "indicators": readmission["indicators"] + med["indicators"] + infection["indicators"] + fall["indicators"] + mortality["indicators"],
            "confidence": round(min(readmission["confidence"], med["confidence"], infection["confidence"], fall["confidence"], mortality["confidence"]), 2),
        }

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------

    # ------------------------------------------------------------------
    # EMPTY RESULT
    # ------------------------------------------------------------------
