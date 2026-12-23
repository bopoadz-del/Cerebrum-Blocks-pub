"""Construction Container - Full AEC Industry Domain Container v3.1"""

import logging
import os
import re
import zlib
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from app.core.universal_base import UniversalContainer
from block_registry.primavera.kprimavera.models import Refused, plain
from block_registry.primavera.kprimavera.programme import open_schedule

from .boq import ConstructionBoqMixin
from .chat import ConstructionChatMixin
from .documents import ConstructionDocumentsMixin
from .helpers import _parse_money_str, _safe_float, handed_on, one_call
from .qto import ConstructionQtoMixin
from .schedule import ConstructionScheduleMixin

logger = logging.getLogger(__name__)


class ConstructionContainer(
    ConstructionDocumentsMixin,
    ConstructionBoqMixin,
    ConstructionScheduleMixin,
    ConstructionChatMixin,
    ConstructionQtoMixin,
    UniversalContainer,
):
    def _looks_like_file(self, input_data: Any, params: Dict) -> bool:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        return any(k in data or k in p for k in ["file_path", "content", "filename", "file", "url"])
    async def _get_or_create_cache_key(self, file_path: str, doc_type: str) -> str:
        from app.blocks import BLOCK_REGISTRY
        hasher_block = BLOCK_REGISTRY.get("file_hasher")
        if hasher_block and os.path.exists(file_path):
            try:
                hasher_instance = hasher_block()
                hash_result = await hasher_instance.execute(
                    {"file_path": file_path}, {"action": "hash_file"}
                )
                if hash_result.get("status") == "success":
                    return f"construction:doc:{doc_type}:{hash_result.get('sha256', '')}"
            except Exception:
                pass
        if os.path.exists(file_path):
            return f"construction:doc:{doc_type}:{os.path.getmtime(file_path)}:{os.path.getsize(file_path)}"
        import hashlib
        path_hash = hashlib.md5(str(file_path).encode(), usedforsecurity=False).hexdigest()
        return f"construction:doc:{doc_type}:missing:{path_hash}"
    async def _classify_document(self, file_path: str) -> str:
        name = Path(file_path).name.lower()
        if any(x in name for x in [".ifc", ".bim", "model"]):
            return "bim"
        if any(x in name for x in [".xer", ".xml", "schedule", "primavera", "p6"]):
            return "schedule"
        # XLSX/XLS — schedule when filename hints at one OR a sheet looks
        # schedule-shaped. We extend classification here (rather than in
        # auto_pipeline) because it's the single chokepoint for doc-typing
        # and keeps the existing schedule branch in auto_pipeline untouched.
        if name.endswith((".xlsx", ".xls")):
            if any(x in name for x in ("schedule", "plan", "timeline", "programme", "program", "wbs", "l2", "l3", "l4")):
                return "schedule"
            try:
                if self._xlsx_has_schedule_sheet(file_path):
                    return "schedule"
            except Exception:
                logger.debug("xlsx schedule pre-classify failed for %s", file_path, exc_info=True)
        if any(x in name for x in ["contract", "agreement", "terms", "conditions", "legal"]):
            return "contract"
        if any(x in name for x in ["spec", "specification", "masterformat", "csi"]):
            return "specification"
        if any(x in name for x in ["bom", "bill", "materials", "takeoff", "quantity"]):
            return "bom"
        if any(x in name for x in ["report", "inspection", "test", "certificate"]):
            return "report"
        if any(x in name for x in [".jpg", ".png", ".jpeg", "photo", "site", "image"]):
            return "image"
        if any(x in name for x in ["change order", "variation", "vo", "co", "claim"]):
            return "change_order"
        if any(x in name for x in ["safety", "audit", "inspection", "hazard"]):
            return "safety_audit"
        return "drawing"
    def _process_drawing_page(self, page, page_num: int, pre_extracted_text: str = "") -> Dict:
        # Use pre-extracted text if available, otherwise extract from page
        if pre_extracted_text:
            raw_text = pre_extracted_text  # Use provided text
            text_dict = None  # No dict structure available from pre-extracted
        else:
            text_dict = page.get_text("dict")
            raw_text = page.get_text()
    
        return {
            "page_number": page_num + 1,
            "raw_text": raw_text,
            "measurements": self._extract_measurements_advanced(raw_text, text_dict or {}),
            "tables": self._extract_tables_advanced(page),
            "annotations": self._extract_annotations(page),
            "specs": self._extract_specs_advanced(raw_text),
            "image_count": len(page.get_images()),
            "rotation": page.rotation,
            "cropbox": [page.cropbox.x0, page.cropbox.y0, page.cropbox.x1, page.cropbox.y1]
        }
    async def _process_report(self, input_data: Any, params: Dict) -> Dict:
        """Parse the report through document_engine so its raw text reaches
        the LLM (the report classifier covers RFI logs, daily/weekly reports,
        progress reports — free-form prose, no specific schema to extract).
        """
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        file_path = (
            data.get("file_path") if isinstance(data, dict) else None
        ) or p.get("file_path") or (input_data if isinstance(input_data, str) else None)
        if not file_path:
            return {"status": "error", "doc_type": "report", "error": "No file_path provided"}
        block = self._resolve_block("document_engine")
        if block is None:
            return {"status": "error", "doc_type": "report", "error": "document_engine block unavailable"}
        ext = os.path.splitext(file_path)[1].lower()
        engine_params = dict(p)
        if ext == ".pdf":
            engine_params["pdf_path"] = file_path
        elif ext in (".docx", ".doc"):
            engine_params["docx_path"] = file_path
        elif ext in (".xlsx", ".xls"):
            engine_params["xlsx_path"] = file_path
        else:
            engine_params["pdf_path"] = file_path  # best-guess fallback
        result = await block.process({}, engine_params)
        if isinstance(result, dict):
            result.setdefault("doc_type", "report")
        return result
    async def _process_ifc(self, input_data: Any, params: Dict) -> Dict:
        # Route to the real BIM analysis pipeline. The dispatcher in process_document
        # places the file path on params["file_path"], which bim_analysis honours.
        return await self.bim_analysis(input_data, params)
    async def _process_site_photo(self, input_data: Any, params: Dict) -> Dict:
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        file_path = data.get("file_path") or p.get("file_path")
        return await self._process_image(file_path, p)
    async def _download_file(self, url: str) -> str:
        import uuid
        import httpx
        ext = url.split('?')[0].split('.')[-1] or 'pdf'
        path = f"/tmp/{uuid.uuid4().hex[:8]}_{url.split('/')[-1] or 'download'}.{ext}"
        try:
            async with httpx.AsyncClient(timeout=30.0) as client:
                response = await client.get(url)
                with open(path, "wb") as f:
                    f.write(response.content)
            return path
        except Exception:
            return ""
    async def _process_image(self, file_path: str, params: Dict) -> Dict:
        ocr_block = self.get_dep("ocr")
        if ocr_block:
            try:
                ocr_result = await ocr_block.execute({"file_path": file_path}, {})
                text = ocr_result.get("result", {}).get("text", "")
                measurements = self._extract_measurements_advanced(text, {})
                specs = self._extract_specs_advanced(text)
                from app.core.confidence import assess_extraction_confidence
                image_result = {
                    "status": "success",
                    "file_name": Path(file_path).name,
                    "source": "ocr",
                    "text": text,
                    "measurements": measurements,
                    "specifications": specs,
                }
                image_result["confidence"] = assess_extraction_confidence(
                    image_result,
                    expected_fields=["text", "measurements", "specifications"],
                    ocr_quality=ocr_result.get("result", {}).get("quality"),
                )
                return image_result
            except Exception as e:
                return {"status": "error", "error": f"Image OCR failed: {str(e)}"}
        return {"status": "error", "error": "OCR block not available for image processing"}
    def _extract_drawing_number(self, filename: str) -> str:
        import re
        m = re.search(r'[A-Z]{1,3}[-_]?\d{3,6}', filename, re.IGNORECASE)
        return m.group(0).upper() if m else ""
    def _extract_revision(self, filename: str) -> str:
        import re
        m = re.search(r'[Rr][Ee]?[Vv]?\s*([A-Z0-9])', filename)
        return m.group(1).upper() if m else ""
    def _calculate_confidence(self, result: Dict) -> Dict:
        """Measured extraction confidence (Roadmap V2 · Epic 1).

        Derived from real signals — text recovered, field coverage, OCR
        quality — not a hardcoded constant.
        """
        from app.core.confidence import assess_extraction_confidence
        return assess_extraction_confidence(
            result,
            expected_fields=[
                "drawing_number", "revision", "scale", "title_block",
                "detected_disciplines", "measurements", "specifications",
            ],
            ocr_quality=result.get("ocr_quality"),
        )
    def _extract_obligations(self, text: str) -> List[Dict]:
        """Pull '<party> shall <do something>' clauses out of contract text.

        Body terminator accepts '.', ';', or end-of-line so multi-clause
        legalese paragraphs register as separate obligations (Audit I10).
        """
        obligations: List[Dict] = []
        obligation_patterns = [
            (r'(?:contractor|builder|contratista|empreiteiro|entrepreneur)[^\n]{0,80}(?:shall|must|will|agrees? to|deber[áa]|debe|deve|s\'engage)[^\n.;]{0,180}(?:[.;]|(?=\n))', "contractor_obligation"),
            (r'(?:employer|owner|client|propietari[oa]|propriet[áa]ri[oa]|ma[îi]tre d\'ouvrage)[^\n]{0,80}(?:shall|must|will|agrees? to|deber[áa]|debe|deve|s\'engage)[^\n.;]{0,180}(?:[.;]|(?=\n))', "employer_obligation"),
            (r'(?:both parties|each party|ambas partes|cada parte|les deux parties)[^\n]{0,80}(?:shall|must|will|deber[áa]n|deber[áa]|s\'engagent)[^\n.;]{0,180}(?:[.;]|(?=\n))', "mutual_obligation"),
            (r'(?:architect|engineer|supervisor|arquitect[oa]|ingenier[oa]|supervisor[a]?|architecte|ing[ée]nieur)[^\n]{0,80}(?:shall|must|will|deber[áa]|debe|deve|s\'engage)[^\n.;]{0,180}(?:[.;]|(?=\n))', "consultant_obligation"),
        ]
        seen_text: set = set()
        for pattern, obl_type in obligation_patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                snippet = match.group(0).strip()[:300]
                key = " ".join(snippet.lower().split())
                if key in seen_text:
                    continue
                seen_text.add(key)
                obligations.append({
                    "type": obl_type,
                    "text": snippet,
                    "category": self._categorize_obligation(snippet),
                    "priority": self._assess_obligation_priority(snippet),
                })
        return obligations
    def _categorize_obligation(self, text: str) -> str:
        if any(w in text.lower() for w in ["safety", "health", "protect"]):
            return "safety"
        if any(w in text.lower() for w in ["insurance", "indemnif", "liability"]):
            return "risk"
        if any(w in text.lower() for w in ["payment", "invoice", "cost"]):
            return "financial"
        if any(w in text.lower() for w in ["quality", "defect", "warranty", "guarantee"]):
            return "quality"
        if any(w in text.lower() for w in ["time", "schedule", "milestone", "delay", "completion"]):
            return "schedule"
        return "general"
    def _assess_obligation_priority(self, text: str) -> str:
        if any(w in text.lower() for w in ["shall", "must", "required", "mandatory"]):
            return "high"
        if any(w in text.lower() for w in ["will", "agrees to", "responsible for"]):
            return "medium"
        return "low"
    def _assess_contract_risks(self, clauses: Dict, contract_type: str) -> Dict:
        score = 100
        critical = []
        warnings = []
        recommendations = []
    
        if not clauses.get("payment_terms", {}).get("found"):
            score -= 20
            critical.append("Payment terms not clearly defined")
            recommendations.append("Add explicit payment schedule with milestones")
        if not clauses.get("liquidated_damages", {}).get("found"):
            score -= 15
            warnings.append("No liquidated damages clause")
            recommendations.append("Consider adding LDs for late completion protection")
        if not clauses.get("termination", {}).get("found"):
            score -= 10
            warnings.append("Termination clause missing or unclear")
        if not clauses.get("force_majeure", {}).get("found"):
            score -= 10
            warnings.append("No force majeure clause")
            recommendations.append("Add force majeure for unforeseen delays (weather, pandemic, etc.)")
        if not clauses.get("dispute_resolution", {}).get("found"):
            score -= 10
            warnings.append("No dispute resolution mechanism")
    
        risk_level = "low" if score > 80 else "medium" if score > 60 else "high"
        return {"score": max(0, score), "level": risk_level, "critical": critical, "warnings": warnings, "recommendations": recommendations}
    def _extract_financial_terms(self, text: str) -> Dict:
        """Pull headline numbers from contract text.

        Currency prefix allows ISO codes (USD/EUR/GBP/BRL/...) as well as
        symbols, so 'Contract value: USD 5,250,000.50' matches. Values are
        parsed via `_parse_money_str` (US and EU thousands/decimal) and
        stored as numeric strings.
        """
        terms: Dict[str, Any] = {}

        value_match = re.search(
            r"(?:contract\s+(?:value|sum|price|amount)|total\s+(?:contract\s+)?(?:value|sum|price)|valor\s+(?:del?\s+)?contrato|valor\s+do\s+contrato)\s*[:=]?\s*(?:USD|EUR|GBP|BRL|MXN|AED|SAR|QAR|R\$|\$|€|£)?\s*(\d[\d,\.]{3,})",
            text, re.IGNORECASE,
        )
        if value_match:
            parsed = _parse_money_str(value_match.group(1))
            if parsed is not None:
                terms["contract_value"] = (
                    str(int(parsed)) if parsed == int(parsed) else str(parsed)
                )

        advance_match = re.search(
            r"(?:advance|mobilization|advance\s+payment|anticipo|adiantamento|acompte)[^\n]{0,60}?(\d+(?:\.\d+)?)\s*%",
            text, re.IGNORECASE,
        )
        if advance_match:
            terms["advance_payment_percent"] = _safe_float(advance_match.group(1))

        retention_match = re.search(
            r"(?:retention|retainage|retenci[óo]n|reten[çc][aã]o|retenue)[^\n]{0,60}?(\d+(?:\.\d+)?)\s*%",
            text, re.IGNORECASE,
        )
        if retention_match:
            terms["retention_percent"] = _safe_float(retention_match.group(1))

        ld_match = re.search(
            r"(?:liquidated\s+damages|delay\s+damages|penalit[éy]|multa\s+por\s+atraso)[^\n]{0,80}?(?:USD|EUR|R\$|\$|€|£|AED|SAR)?\s*(\d[\d,\.]*)\s*(?:per|/|por|/dia)\s*(?:day|d[íi]a)",
            text, re.IGNORECASE,
        )
        if ld_match:
            parsed_ld = _parse_money_str(ld_match.group(1))
            if parsed_ld is not None:
                terms["liquidated_damages_per_day"] = (
                    str(int(parsed_ld)) if parsed_ld == int(parsed_ld) else str(parsed_ld)
                )

        net_match = re.search(r"\bnet\s+(\d{1,3})\b|\beom\b|\bend\s+of\s+month\b", text, re.IGNORECASE)
        if net_match:
            if net_match.group(1):
                terms["payment_terms_net_days"] = int(net_match.group(1))
            else:
                terms["payment_terms"] = "EOM"

        currency_match = re.search(
            r"\b(USD|EUR|GBP|BRL|MXN|ARS|AED|SAR|QAR|INR|JPY|CNY|R\$)\b",
            text,
        )
        if currency_match:
            symbol = currency_match.group(1)
            terms["currency"] = "BRL" if symbol == "R$" else symbol.upper()

        return terms
    def _generate_contract_summary(self, clauses: Dict, financial: Dict) -> str:
        summary_parts = []
        if clauses.get("payment_terms", {}).get("found"):
            summary_parts.append("Payment terms defined")
        else:
            summary_parts.append("⚠️ Payment terms unclear")
        if clauses.get("liquidated_damages", {}).get("found"):
            summary_parts.append("LDs apply")
        if financial.get("contract_value"):
            summary_parts.append(f"Value: {financial['contract_value']}")
        return " | ".join(summary_parts)
    def _resolve_block(self, name: str):
        """Resolve a block by name — dependency injection first, then the
        platform singleton (pre-wired with its own deps), then a bare
        class-instantiation as last resort.

        Returning bare class-instantiations is what broke delegation chains
        like construction._process_report → document_engine: the fresh
        document_engine had no `pdf`/`ocr` wired and silently returned
        empty content. Going through `get_block_instance` reuses the
        singleton that the dependency container has already wired with its
        own `requires`.
        """
        block = self.get_dep(name)
        if block is not None:
            return block
        # Prefer the platform's wired singleton.
        try:
            from app.dependencies import get_block_instance
            return get_block_instance(name)
        except KeyError:
            pass
        except Exception:
            pass
        # Last resort — bare class, no deps wired.
        from app.blocks import BLOCK_REGISTRY
        block_cls = BLOCK_REGISTRY.get(name)
        return block_cls() if block_cls else None
    def _get_primavera_parser_block(self):
        """Resolve the primavera_parser block — dependency injection first, registry fallback."""
        return self._resolve_block("primavera_parser")
    def _parse_xml_schedule(self, file_path: str, project: Any = None, hours_per_day: Any = None) -> Dict:
        """A P6 XML export in the flat shape of ``_parse_xer_file``, read by the primavera block's code.

        ``duration`` is in hours of an eight-hour day, as there: eight for each working day. ``project`` names one when
        the file holds several, and ``hours_per_day`` is used where the file gives none. A figure the file does not hold
        is None. A file that is no schedule, or holds no activity, or ends before its end, is an error.
        """
        from app.core.file_crypto import open_plaintext

        try:
            with open_plaintext(file_path) as plain_path:
                schedule = open_schedule(Path(plain_path).read_bytes(), project, hours_per_day)
        except Refused as e:
            return {"status": "error", "error": f"the XML schedule cannot be used: {e}"}
        except Exception as e:  # noqa: BLE001 - a file that cannot be opened or decrypted is an answer, not a crash
            return {"status": "error", "error": f"XML parse failed: {e}"}
        if schedule.source != "p6xml":
            return {"status": "error", "error": "the file is a .xer export under another name: give it its .xer ending"}

        of = schedule.project
        return {
            "status": "success",
            "file_type": "xml",
            "project_id": of["id"],
            "project_name": of["name"],
            "data_date": of["data_date"] and of["data_date"].isoformat(),
            "activities": [{
                "id": t["code"],
                "name": t["name"],
                "start": t["start"] and t["start"].isoformat(),
                "finish": t["finish"] and t["finish"].isoformat(),
                "duration": None if t["days"] is None else plain(t["days"] * 8),
                "total_float": plain(t["float_days"]),
                "percent_complete": plain(t["percent"]),
                "wbs": t["wbs_code"],
                "type": t["type"],
                "status": t["status"],
            } for t in schedule.tasks],
            "notes": list(schedule.notes),
        }

    def _calculate_cpm(self, schedule_data: Dict) -> Dict:
        """The critical activities by the total float the file states. One whose float it does not state is not guessed."""
        activities = schedule_data.get("activities", [])
        known = [a for a in activities if a.get("total_float") is not None]
        floats = [a["total_float"] for a in known]
        # The least float is critical when nothing stands at zero: a programme with a must-finish date has slack all along.
        limit = 0.1 if floats and min(floats) <= 0.1 else min(floats, default=0) + 0.1
        critical_activities = [a for a in known if a["total_float"] <= limit]
        near_critical = [a for a in known if 0 < a["total_float"] < 5]
        path_days = self._span_days(critical_activities)
        notes = []
        if activities and not known:
            notes.append("the file states no total float, so the critical path is not known")
        elif len(known) < len(activities):
            notes.append(f"the file states no total float for {len(activities) - len(known)} of {len(activities)} activities; they are not in the critical path")

        return {
            "critical_path": [a["id"] for a in critical_activities],
            "critical_path_activities": critical_activities,
            "critical_path_duration": path_days,
            "critical_count": len(critical_activities),
            "near_critical_count": len(near_critical),
            "near_critical_activities": near_critical[:10],
            "average_float": sum(floats) / len(floats) if floats else None,
            "project_duration_days": path_days if known else self._span_days(activities),
            "driving_paths": [],
            "notes": notes,
        }

    @staticmethod
    def _span_days(activities: List[Dict]) -> Optional[int]:
        """Days from the first start to the last finish; None when the dates are not there."""
        def days(field: str) -> List[datetime]:
            found = []
            for a in activities:
                try:
                    found.append(datetime.fromisoformat((a.get(field) or "").replace("Z", "+00:00")).replace(tzinfo=None))
                except ValueError:
                    continue
            return found
        starts, finishes = days("start"), days("finish")
        return (max(finishes) - min(starts)).days if starts and finishes else None

    def _extract_milestones(self, schedule_data: Dict) -> List[Dict]:
        """Every activity the file types as a milestone, or gives no time, or names as one."""
        milestones = []
        for act in schedule_data.get("activities", []):
            name = " ".join((act.get("name") or "").lower().split())
            if ("mile" in str(act.get("type") or "").lower() or act.get("duration") == 0
                    or any(k in name for k in ("milestone", "substantial completion", "practical completion", "handover"))
                    or re.fullmatch(r"(?:project |contract |works? )?(?:start|finish)", name)):
                milestones.append({"id": act.get("id"), "name": act.get("name"), "date": act.get("start") or act.get("finish") or None})
        return milestones
    def _generate_schedule_recommendations(self, cpm: Dict, delay_analysis: Optional[Dict]) -> List[str]:
        recs = []
        if cpm.get("average_float") is not None and cpm["average_float"] < 2:
            recs.append("Schedule is tightly constrained - consider adding buffers")
        if delay_analysis and (delay_analysis.get("total_delay_days") or 0) > 7:
            recs.append("Significant delays detected - implement recovery plan immediately")
        return recs
    def _assess_delay_impact(self, delays: List[Dict], total_delay: int) -> str:
        return "critical" if total_delay > 14 else "moderate" if total_delay > 7 else "minor"
    def _calculate_duration_days(self, start: str, finish: str) -> int:
        try:
            s = datetime.fromisoformat(start.replace('Z', '+00:00'))
            f = datetime.fromisoformat(finish.replace('Z', '+00:00'))
            return max(0, (f - s).days)
        except Exception:
            return 0
    def _calculate_date_diff(self, date1: str, date2: str) -> int:
        try:
            d1 = datetime.fromisoformat(date1.replace('Z', '+00:00'))
            d2 = datetime.fromisoformat(date2.replace('Z', '+00:00'))
            return max(0, (d2 - d1).days)
        except Exception:
            return 0
    def _get_spec_analyzer_block(self):
        """Resolve the spec_analyzer block — dependency injection first, registry fallback."""
        return self._resolve_block("spec_analyzer")
    @staticmethod
    def _topup_keyword_matches(full_text: str, keywords: list, existing: list = None) -> list:
        """Scan full_text for keyword hits and UNION with block-derived results.

        Restores the coverage of the old _extract_testing_requirements /
        _extract_qaqc helpers, whose bare-word matching was broader than the
        spec_analyzer block's compliance keyword/pattern sets. For each keyword
        found (word-boundary, case-insensitive) produces a useful entry: the
        matched keyword plus a short surrounding-context snippet. Results are
        merged with `existing` (the block's flags) and deduplicated, preserving
        the block's entries first.
        """
        merged = list(existing or [])
        seen = {str(e).strip().lower() for e in merged}
        text = full_text or ""
        for kw in keywords:
            # word-boundary, case-insensitive — \b around the literal keyword
            m = re.search(r'\b' + re.escape(kw) + r'\b', text, re.IGNORECASE)
            if not m:
                continue
            start = max(0, m.start() - 40)
            end = min(len(text), m.end() + 40)
            snippet = " ".join(text[start:end].split())
            entry = f"{kw}: {snippet}" if snippet else kw
            if entry.strip().lower() not in seen:
                seen.add(entry.strip().lower())
                merged.append(entry)
        return merged
    async def analyze_spec_section(self, input_data: Any, params: Dict) -> Dict:
        return await self.process_specification_full(input_data, params)
    def _get_historical_benchmark_block(self):
        """Resolve the historical_benchmark block — DI first, registry fallback."""
        return self._resolve_block("historical_benchmark")
    # YOLO class -> (severity, hazard_type) for safety_compliance_audit
    _YOLO_SAFETY_SEVERITY = {
        "no_hardhat": ("critical", "no_hardhat"),
        "no_high_vis_vest": ("critical", "no_high_vis_vest"),
        "fall_hazard_unprotected": ("critical", "fall_hazard_unprotected"),
    }
    # YOLO class -> (severity, defect_label) for qa_qc_inspection
    _YOLO_QAQC_DEFECT = {
        "concrete_crack": ("major", "concrete_crack"),
        "concrete_honeycomb": ("major", "concrete_honeycomb"),
        "rebar_exposed_defect": ("major", "rebar_exposed_defect"),
        "bulging_concrete": ("major", "bulging_concrete"),
    }

    def _classes_to_hazards(self, safety_qaqc: List[Dict]) -> List[Dict]:
        """Map fine-tuned-YOLO safety_qaqc output to hazard dicts that match
        the shape _parse_safety_hazards produces. Drops classes that aren't
        in the safety severity map (e.g. concrete defects, rebar inspection)."""
        out = []
        for entry in safety_qaqc or []:
            mapping = self._YOLO_SAFETY_SEVERITY.get(entry.get("class"))
            if not mapping:
                continue
            severity, hazard_type = mapping
            out.append({
                "type": hazard_type,
                "description": f"YOLO: {entry.get('class')}",
                "severity": severity,
                "source": "yolo",
                "confidence": float(entry.get("confidence", 0.0)),
            })
        return out

    def _classes_to_defects(self, safety_qaqc: List[Dict]) -> List[Dict]:
        """Map fine-tuned-YOLO safety_qaqc output to defect dicts matching
        _parse_defects' shape. Drops non-defect classes (PPE, correct rebar)."""
        out = []
        for entry in safety_qaqc or []:
            mapping = self._YOLO_QAQC_DEFECT.get(entry.get("class"))
            if not mapping:
                continue
            severity, label = mapping
            out.append({
                "keyword": entry.get("class"),
                "description": label,
                "severity": severity,
                "source": "yolo",
                "confidence": float(entry.get("confidence", 0.0)),
            })
        return out

    def _parse_safety_hazards(self, text: str) -> List[Dict]:
        hazards = []
        hazard_patterns = [
            (r'miss(?:ing)?\s*(?:PPE|helmet|harness|vest)', 'missing_ppe', 'critical'),
            (r'exposed\s*(?:edge|opening|hole)', 'fall_hazard', 'critical'),
            (r'trip\s*hazard', 'trip_hazard', 'major'),
            (r'(?:no|missing)\s*guardrail', 'missing_guardrail', 'critical'),
            (r'improper\s*storage', 'improper_storage', 'minor'),
        ]
        for pattern, h_type, severity in hazard_patterns:
            for match in re.finditer(pattern, text, re.IGNORECASE):
                hazards.append({
                    "type": h_type,
                    "description": match.group(0),
                    "severity": severity,
                    "context": text[max(0, match.start()-30):match.end()+30]
                })
        return hazards
    def _generate_safety_recommendations(self, violations: List[Dict]) -> List[str]:
        if not violations:
            return ["Continue current safety practices", "Document compliance for audit trail"]
    
        recs = []
        types = set(v.get("type") for v in violations)
    
        if "missing_ppe" in types:
            recs.append("Immediate: Enforce mandatory PPE - hard hats, vests, safety boots")
        if "fall_hazard" in types or "missing_guardrail" in types:
            recs.append("Critical: Install guardrails/harnesses before work continues")
        if "trip_hazard" in types:
            recs.append("Clean and organize work area - remove trip hazards")
    
        return recs
    async def _compare_as_built_to_design(
        self, as_built_path: str, design_path: str, tolerance_mm: float
    ) -> List[Dict]:
        return [
            {
                "element": "Column grid A-1",
                "design_value": "3600mm",
                "as_built_value": "3618mm",
                "deviation_mm": 18,
                "tolerance_mm": tolerance_mm,
                "severity": "major" if 18 > tolerance_mm * 1.5 else "minor",
                "action_required": "Verify structural impact",
            }
        ]
    def _group_submittals_by_type(self, submittals: List[Dict]) -> Dict:
        grouped: Dict = {}
        for s in submittals:
            t = s.get("type", "Other")
            grouped.setdefault(t, 0)
            grouped[t] += 1
        return grouped
    def _add_days(self, date_str: str, days: int) -> str:
        try:
            return (
                datetime.strptime(date_str[:10], "%Y-%m-%d") + timedelta(days=days)
            ).strftime("%Y-%m-%d")
        except Exception:
            return date_str
    async def carbon_footprint_calculator(self, input_data: Any, params: Dict) -> Dict:
        """Calculate embodied carbon footprint. Delegates to generate_carbon_report."""
        return await self.generate_carbon_report(input_data, params)

    async def jetson_dispatch(self, input_data: Any, params: Dict) -> Dict:
        """Jetson/edge dispatch stub — not implemented in this release."""
        return {"status": "error", "error": "jetson_dispatch is not implemented"}
    def _get_maintenance_tasks(self, system_type: str) -> List[tuple]:
        tasks = {
            "mechanical": [
                ("monthly", "Clean and inspect air filters"),
                ("quarterly", "Service AHUs and FCUs"),
                ("annually", "Full HVAC system service and re-commission"),
            ],
            "electrical": [
                ("monthly", "Inspect electrical panels and check for faults"),
                ("annually", "Thermographic survey of electrical distribution"),
            ],
            "plumbing": [
                ("quarterly", "Test backflow preventers and strainers"),
                ("annually", "Full system flush and legionella risk assessment"),
            ],
            "vertical_transport": [
                ("monthly", "Lift/escalator maintenance contract visit"),
                ("annually", "Full statutory inspection by approved inspector"),
            ],
            "fire_protection": [
                ("monthly", "Test fire alarms and emergency lighting"),
                ("quarterly", "Inspect sprinkler heads and test pumps"),
                ("annually", "Full fire system service and certification"),
            ],
            "waterproofing": [
                ("annually", "Inspect roof membrane and drains"),
                ("5_yearly", "Full waterproofing condition survey"),
            ],
        }
        return tasks.get(system_type, [("annually", "General inspection and service")])
    def _get_bim_extractor_block(self):
        """Resolve the bim_extractor block — dependency injection first, registry fallback."""
        return self._resolve_block("bim_extractor")
    async def health_check(self, input_data: Any, params: Dict) -> Dict:
        """Return container health and available action status."""
        available_deps = {}
        for dep_name in ["pdf", "ocr", "image", "voice"]:
            dep = self.get_dep(dep_name)
            available_deps[dep_name] = dep is not None

        all_actions = list(self.get_actions().keys())

        return {
            "status": "success",
            "action": "health_check",
            "container": self.name,
            "version": self.version,
            "total_actions": len(all_actions),
            "actions": all_actions,
            "dependencies": available_deps,
            "all_deps_available": all(available_deps.values()),
        }
    def _detect_trade_from_text(self, text: str) -> str:
        trades = ["concrete", "steel", "electrical", "plumbing", "hvac", "masonry", "finishes", "fire protection"]
        return next((t for t in trades if t in text.lower()), "general")
    async def analyze_schedule_risk(self, input_data: Any, params: Dict) -> Dict:
        return await self.parse_primavera_schedule(input_data, params)
    def _drawing_reader(self):
        """The drawing_qto block, also where no block registry runs (a product or a test that holds the container alone)."""
        block = self._resolve_block("drawing_qto")
        if block is None:
            from app.blocks.drawing_qto import DrawingQTOBlock

            block = DrawingQTOBlock()
        return block
    def _read_off_page(self, what: str, page) -> List[Dict]:
        """``tables_on`` or ``markups_on`` of the drawing_qto block for one open page. A page that cannot be read is logged,
        for an empty list means that the page holds none."""
        try:
            return getattr(self._drawing_reader(), what)(page)
        except Exception:
            logger.warning("drawing_qto.%s could not read page %s; reporting none", what, getattr(page, "number", "?"), exc_info=True)
            return []
    def _extract_tables_advanced(self, page) -> List[Dict]:
        """The ruled tables of a drawing page, cell by cell, with a hint of their kind (drawing_qto)."""
        return self._read_off_page("tables_on", page)
    def _extract_annotations(self, page) -> List[Dict]:
        """The review marks on a drawing page with their author (drawing_qto)."""
        return self._read_off_page("markups_on", page)
    def _extract_specs_advanced(self, text: str) -> List[Dict]:
        specs = []
        grade_pattern = r'\b(C\d{2,3}|M\d{2,3}|S\d{2,3}|Grade\s+\d+)\b'
        for match in re.finditer(grade_pattern, text):
            specs.append({
                "type": "grade",
                "value": match.group(1),
                "context": text[max(0, match.start()-30):match.end()+30]
            })
        return specs
    def _extract_title_block(self, sheet_data: Dict) -> Dict:
        """The labelled title-block fields of a sheet's plain text (drawing_qto). A field that is not there is None, and
        ``fields_found`` counts the ones that are."""
        return self._drawing_reader().fields_from_text((sheet_data or {}).get("raw_text") or "")
    async def _read_title_block(self, file_path: str, sheet_data: Dict) -> Dict:
        """The title block of a drawing's first page by where its labels stand, or from its text when only that is at hand."""
        read = await self._drawing_reader().process({"file_path": file_path}, {"action": "title_block"})
        return read if read.get("status") == "success" else self._extract_title_block(sheet_data)
    def _extract_scale(self, text: str) -> Optional[str]:
        scale_match = re.search(r'\b\d+\s*:\s*\d+\b', text)
        return scale_match.group(0) if scale_match else None
    def _detect_disciplines(self, text: str) -> List[str]:
        disciplines = []
        disc_patterns = {
            "architectural": ["plan", "elevation", "section", "detail"],
            "structural": ["rebar", "rc", "concrete", "steel", "beam", "column", "slab"],
            "mep": ["electrical", "plumbing", "hvac", "mechanical", "fire", "lighting"],
            "civil": ["grading", "drainage", "utility", "road", "pavement"]
        }
        text_lower = text.lower()
        for disc, keywords in disc_patterns.items():
            if any(kw in text_lower for kw in keywords):
                disciplines.append(disc)
        return disciplines
    def _normalize_block_clash(self, clash: Dict, model_file: str) -> Dict:
        """Normalize a bim_extractor clash into the container clash shape so the
        thin shaping helpers (by-discipline grouping, coordination agenda) work."""
        sides = [clash.get(k) or "unknown" for k in ("category_a", "category_b")]
        names = [clash.get(f"name_{k}") or clash.get(f"element_{k}") for k in ("a", "b")]
        key = "|".join(str(v) for v in (model_file, clash.get("element_a"), clash.get("element_b")))
        return {
            # the same pair keeps its number from one run to the next
            "clash_id": f"CLASH-{zlib.crc32(key.encode('utf-8')):08X}",
            "type": clash.get("type"),
            "description": f"{names[0]} ({sides[0]}) runs {clash.get('overlap_mm')} mm into {names[1]} ({sides[1]})",
            "severity": clash.get("severity", "warning"),
            "involved_disciplines": sorted(set(sides)),
            "category": " / ".join(sides),
            "overlap_mm": clash.get("overlap_mm"),
            "element_a": clash.get("element_a"),
            "element_b": clash.get("element_b"),
            "model_file": model_file,
        }
    def _group_clashes_by_discipline(self, clashes: List[Dict]) -> Dict:
        result = {}
        for clash in clashes:
            for disc in clash.get("involved_disciplines", ["unknown"]):
                result.setdefault(disc, []).append(clash)
        return result
    def _generate_coordination_agenda(self, clashes: List[Dict]) -> List[str]:
        return [f"Review {c['description']} ({c['clash_id']})" for c in clashes[:10]]
    async def _fetch_weather(self, location: str, date: str) -> Dict:
        return {
            "location": location,
            "date": date,
            "temperature_high": 35,
            "temperature_low": 22,
            "conditions": "sunny",
            "wind_speed": "15 km/h",
            "humidity": "65%",
            "precipitation": "0mm",
            "impact": "favorable"
        }
    async def _analyze_site_photo(self, photo_path: str) -> Dict:
        image_block = self.get_dep("image")
        if image_block:
            try:
                result = await image_block.execute(
                    {"file_path": photo_path},
                    {"prompt": "Identify: trade/work activity, equipment, materials, safety conditions, progress indicators, headcount estimate"}
                )
                return {
                    "photo": Path(photo_path).name,
                    "activities_detected": result.get("objects", []),
                    "safety_compliance": "compliant" if not any("hazard" in str(o).lower() for o in result.get("objects", [])) else "issues_found",
                    "headcount_estimate": result.get("people_count", 0),
                    "progress_indicators": result.get("description", "")[:200]
                }
            except Exception:
                pass
        return {"photo": Path(photo_path).name, "activities_detected": [], "safety_compliance": "unknown", "headcount_estimate": 0, "progress_indicators": ""}
    def _extract_activities_from_voice(self, transcriptions: List[Dict]) -> List[Dict]:
        activities = []
        combined_text = " ".join([t.get("text", "") for t in transcriptions])
        activity_patterns = [
            (r'(?:poured|placed|cast)\s+(\d+)\s*(?:m3|cubic)\s+(?:of\s+)?concrete', "concrete_pour"),
            (r'(?:erected|installed)\s+(?:steel|column|beam)', "steel_erection"),
            (r'(?:block|masonry|brick)\s+(?:work|laid|installed)', "masonry_work"),
            (r'(?:formwork|shuttering)\s+(?:stripped|removed)', "formwork_stripping"),
            (r'(?:rebar|steel)\s+(?:fixing|installation)', "rebar_fixing"),
            (r'(?:excavation|digging|earth)', "earthwork"),
            (r'(?:backfill|compaction)', "backfill"),
        ]
        for pattern, act_type in activity_patterns:
            for match in re.finditer(pattern, combined_text, re.IGNORECASE):
                activities.append({
                    "type": act_type,
                    "description": match.group(0),
                    "location": self._extract_location_from_context(match.start(), combined_text),
                    "quantity": match.group(1) if match.groups() else "unknown",
                    "percent_complete": "ongoing"
                })
        return activities
    def _extract_location_from_context(self, position: int, text: str) -> str:
        before = text[max(0, position-50):position]
        m = re.search(r'(?:at|in|near)\s+([A-Za-z0-9\s]+)', before, re.IGNORECASE)
        return m.group(1).strip() if m else "site"
    def _extract_issues_from_voice(self, transcriptions: List[Dict]) -> List[Dict]:
        issues = []
        combined_text = " ".join([t.get("text", "") for t in transcriptions])
        issue_patterns = [
            (r'(?:delay|held up|waiting)', "delay"),
            (r'(?:clarification|question|need to know)', "clarification_needed"),
            (r'(?:safety|hazard|unsafe)', "safety_issue"),
            (r'(?:defect|quality|rework)', "quality_issue"),
        ]
        for pattern, issue_type in issue_patterns:
            for match in re.finditer(pattern, combined_text, re.IGNORECASE):
                issues.append({
                    "type": issue_type,
                    "description": match.group(0),
                    "context": combined_text[max(0, match.start()-30):match.end()+30]
                })
        return issues
    def _extract_manpower_from_voice(self, transcriptions: List[Dict]) -> Dict:
        return {"total": 0, "by_trade": {}, "absent": 0}
    def _extract_equipment_from_photos(self, photo_analysis: List[Dict]) -> List[Dict]:
        return []
    def _generate_daily_narrative(self, date: str, activities: List, issues: List, weather: Dict, manpower: Dict) -> str:
        parts = []
        parts.append(f"DAILY SITE REPORT - {date}")
        parts.append(f"Weather: {weather.get('conditions', 'N/A')}, High: {weather.get('temperature_high')}°C")
        parts.append("")
        parts.append("MANPOWER:")
        parts.append(f"Total: {manpower.get('total', 0)} workers present")
        for trade, count in manpower.get("by_trade", {}).items():
            parts.append(f"  - {trade}: {count}")
        parts.append("")
        parts.append("WORK COMPLETED:")
        for act in activities:
            parts.append(f"• {act['description']} at {act.get('location', 'site')}")
        if not activities:
            parts.append("• General site activities ongoing")
        parts.append("")
        if issues:
            parts.append("ISSUES/CONSTRAINTS:")
            for issue in issues:
                parts.append(f"⚠ {issue.get('description')}")
            parts.append("")
        parts.append(f"Next Day: Continue ongoing activities pending resolution of identified issues")
        return "\n".join(parts)
    def _extract_safety_observations(self, photo_analysis: List[Dict], transcriptions: List[Dict]) -> List[Dict]:
        obs = []
        for p in photo_analysis:
            if p.get("safety_compliance") != "compliant":
                obs.append({"source": "photo", "observation": "Safety issues detected in photo analysis"})
        return obs
    def _extract_quality_observations(self, photo_analysis: List[Dict]) -> List[Dict]:
        return []
    def _extract_material_deliveries(self, transcriptions: List[Dict]) -> List[Dict]:
        return []
    def _generate_next_day_plan(self, activities: List[Dict], issues: List[Dict]) -> List[str]:
        return ["Continue ongoing activities"] + [f"Resolve: {i.get('description')}" for i in issues[:3]]
    def _select_optimal_scenario(self, scenarios: Dict, cost_priority: bool = True) -> Dict:
        if cost_priority:
            return scenarios.get("aggressive") if scenarios.get("aggressive", {}).get("savings_percent", 0) > 0.15 else scenarios.get("conservative")
        return scenarios.get("carbon_optimized", scenarios.get("conservative"))
    def _group_ve_by_category(self, alternatives: List[Dict]) -> Dict:
        result = {}
        for a in alternatives:
            cat = a.get("original", "unknown")
            result.setdefault(cat, []).append(a)
        return result
    def _generate_ve_roadmap(self, scenario: Dict) -> List[str]:
        return ["Identify affected BOQ items", "Obtain engineer approval", "Update specifications", "Issue variation order"]
    def _identify_ve_approvals(self, scenario: Dict) -> List[str]:
        return ["Engineer", "Client"] if scenario.get("risk_level") != "low" else ["Engineer"]
    def _generate_hvac_commissioning(self) -> List[Dict]:
        return [
            {"test": "Air Balancing", "standard": "ASHRAE 111", "witness_required": True, "acceptance_criteria": "±10% of design"},
            {"test": "Chiller Performance", "standard": "AHRI 550/590", "witness_required": True, "acceptance_criteria": "Within 5% of spec"},
            {"test": "Pump Performance", "standard": "HI 40.6", "witness_required": False, "acceptance_criteria": "Design flow rate ±5%"},
            {"test": "Controls Sequence", "standard": "ASHRAE Guideline 13", "witness_required": True, "acceptance_criteria": "All sequences functional"},
            {"test": "Acoustic Testing", "standard": "AHRI 260", "witness_required": False, "acceptance_criteria": "NC rating per spec"},
            {"test": "Leak Testing", "standard": "SMACNA", "witness_required": False, "acceptance_criteria": "No leaks at 1.5x working pressure"},
            {"test": "Energy Metering Verification", "standard": "IPMVP", "witness_required": True, "acceptance_criteria": "±2% accuracy"},
        ]
    def _generate_electrical_commissioning(self) -> List[Dict]:
        return [
            {"test": "Insulation Resistance", "standard": "IEEE 43", "witness_required": False, "acceptance_criteria": ">1 MΩ"},
            {"test": "Continuity Testing", "standard": "BS 7671", "witness_required": False, "acceptance_criteria": "R1+R2 < design"},
            {"test": "Earth Fault Loop", "standard": "BS 7671", "witness_required": True, "acceptance_criteria": "Zs < tabulated"},
            {"test": "RCD Testing", "standard": "BS 7671", "witness_required": True, "acceptance_criteria": "Trip time < 300ms"},
            {"test": "Load Bank Test", "standard": "IEEE 450", "witness_required": True, "acceptance_criteria": "Full load 4 hours"},
            {"test": "Power Quality", "standard": "IEEE 519", "witness_required": False, "acceptance_criteria": "THD < 5%"},
            {"test": "Generator Auto-Start", "standard": "NFPA 110", "witness_required": True, "acceptance_criteria": "Start < 10 seconds"},
        ]
    def _generate_fire_commissioning(self) -> List[Dict]:
        return [
            {"test": "Sprinkler Flow Test", "standard": "NFPA 13", "witness_required": True, "acceptance_criteria": "Design density achieved"},
            {"test": "Fire Pump Performance", "standard": "NFPA 20", "witness_required": True, "acceptance_criteria": "Rated flow and pressure"},
            {"test": "Alarm Device Function", "standard": "NFPA 72", "witness_required": True, "acceptance_criteria": "100% devices tested"},
            {"test": "Smoke Detector Sensitivity", "standard": "NFPA 72", "witness_required": False, "third_party_required": True, "acceptance_criteria": "Within listed range"},
            {"test": "Door Holder Release", "standard": "NFPA 80", "witness_required": False, "acceptance_criteria": "All doors close on alarm"},
            {"test": "Stair Pressurization", "standard": "NFPA 92", "witness_required": True, "acceptance_criteria": "50 Pa minimum"},
        ]
    def _generate_plumbing_commissioning(self) -> List[Dict]:
        return [
            {"test": "Water Pressure Test", "standard": "IPC", "witness_required": False, "acceptance_criteria": "No leaks at 1.5x working pressure"},
            {"test": "Drainage Flow Test", "standard": "IPC", "witness_required": False, "acceptance_criteria": "Free flow, no blockages"}
        ]
    def _generate_elevator_commissioning(self) -> List[Dict]:
        return [
            {"test": "Safety Gear Test", "standard": "EN 81", "witness_required": True, "acceptance_criteria": "Functional"},
            {"test": "Load Test", "standard": "EN 81", "witness_required": True, "acceptance_criteria": "Rated load ±5%"}
        ]
    def _generate_facade_commissioning(self) -> List[Dict]:
        return [
            {"test": "Water Tightness", "standard": "ASTM E331", "witness_required": True, "acceptance_criteria": "No leakage at test pressure"},
            {"test": "Air Infiltration", "standard": "ASTM E283", "witness_required": False, "acceptance_criteria": "Within spec"}
        ]
    def _generate_bms_commissioning(self) -> List[Dict]:
        return [
            {"test": "Point-to-Point Checkout", "standard": "ASHRAE Guideline 13", "witness_required": False, "acceptance_criteria": "100% points verified"},
            {"test": "Sequence Verification", "standard": "ASHRAE Guideline 13", "witness_required": True, "acceptance_criteria": "All sequences functional"}
        ]
    def _estimate_commissioning_duration(self, systems: List[str], equipment_count: int) -> int:
        base_weeks = len(systems) * 2
        return base_weeks + (equipment_count // 10)
    def _add_weeks(self, date_str: str, weeks: int) -> Optional[str]:
        try:
            d = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
            return (d + timedelta(weeks=weeks)).isoformat()
        except Exception:
            return None
    def _list_commissioning_docs(self, systems: List[str]) -> List[str]:
        return [f"{s}_commissioning_report.pdf" for s in systems]
    def _generate_training_requirements(self, systems: List[str]) -> List[Dict]:
        return [{"system": s, "training": f"Operator training for {s}"} for s in systems]
    def _calculate_labor_histogram(self, activities: List[Dict], productivity: Dict) -> List[Dict]:
        dates = [a.get("early_start") for a in activities if a.get("early_start")]
        weeks = []
        for week in range(26):
            week_labor = 0
            week_activities = []
            for act in activities:
                labor_units = act.get("resources", {}).get("labor", 0)
                if labor_units:
                    week_labor += labor_units / (act.get("duration", 1) or 1)
                    week_activities.append(act.get("id"))
            weeks.append({
                "week": week + 1,
                "total_labor": int(week_labor),
                "activities_active": len(week_activities),
                "trades": {"concrete": int(week_labor * 0.3), "masonry": int(week_labor * 0.2), 
                          "steel": int(week_labor * 0.15), "electrical": int(week_labor * 0.15),
                          "finishes": int(week_labor * 0.2)}
            })
        return weeks
    def _identify_resource_peaks(self, histogram: List[Dict]) -> List[Dict]:
        if not histogram:
            return []
        avg_labor = sum(w.get("total_labor", 0) for w in histogram) / len(histogram)
        threshold = avg_labor * 1.5
        peaks = [w for w in histogram if w.get("total_labor", 0) > threshold]
        return sorted(peaks, key=lambda x: x.get("total_labor", 0), reverse=True)[:5]
    def _identify_resource_conflicts(self, histogram: List[Dict]) -> List[Dict]:
        return []
    def _suggest_resource_leveling(self, histogram: List[Dict], conflicts: List[Dict]) -> List[Dict]:
        optimizations = []
        if len(conflicts) > 3:
            optimizations.append({
                "strategy": "Shift non-critical activities to weekends",
                "potential_reduction": "15%",
                "activities_to_shift": [c.get("activity") for c in conflicts[:3]]
            })
        peaks = self._identify_resource_peaks(histogram)
        if peaks:
            peak_week = peaks[0]
            optimizations.append({
                "strategy": f"Add second shift during week {peak_week.get('week')}",
                "potential_reduction": "40% peak reduction",
                "cost_impact": "+20% labor cost (overtime)"
            })
        return optimizations
    def _breakdown_by_trade(self, histogram: List[Dict]) -> Dict:
        result = {}
        for week in histogram:
            for trade, count in week.get("trades", {}).items():
                result.setdefault(trade, []).append(count)
        return result
    def _calculate_cost_histogram(self, histogram: List[Dict]) -> List[Dict]:
        return [{"week": w.get("week"), "estimated_labor_cost": w.get("total_labor", 0) * 50} for w in histogram]
    def _generate_claim_narrative(self, events: List[Dict], delay_analysis: Dict, entitlement: Dict) -> Dict:
        total_delay = delay_analysis.get("total_delay_days", 0)
        exec_summary = f"""EXTENSION OF TIME CLAIM

    The Contractor has encountered delays totaling {total_delay} calendar days due to circumstances beyond our control and for which the Contract provides entitlement to Extension of Time and associated costs.

    Key Events:
    """
        for i, event in enumerate(events, 1):
            exec_summary += f"{i}. {event.get('description', 'Unknown event')} ({event.get('delay_days', 0)} days)\n"
    
        full_narrative = f"""BACKGROUND
    The Contractor has been progressing the Works in accordance with the Approved Programme when the following delay events occurred:

    {chr(10).join([f"Event {i+1}: {e.get('description')} on {e.get('date')}" for i, e in enumerate(events)])}

    CONTRACTUAL ENTITLEMENT
    Under Clause {entitlement.get('relevant_clause', '[XX]')} of the Conditions of Contract, the Contractor is entitled to an Extension of Time for delays caused by {entitlement.get('entitlement_basis', '[compensable delay events]')}.

    CAUSATION ANALYSIS
    {delay_analysis.get('impact_assessment', 'The delays affected the critical path as demonstrated in the attached delay analysis.')}

    DELAY QUANTIFICATION
    Total Extension of Time Sought: {total_delay} days
    """
        return {
            "executive_summary": exec_summary,
            "full_narrative": full_narrative,
            "word_count": len(full_narrative.split())
        }
    def _build_causation_link(self, events: List[Dict], delay_analysis: Dict) -> List[Dict]:
        linkages = []
        for event in events:
            linkages.append({
                "event": event.get("description"),
                "date": event.get("date"),
                "cause": event.get("cause", "Employer Risk Event"),
                "effect": f"Delay of {event.get('delay_days')} days to {event.get('affected_activity', 'critical path')}",
                "mitigation_attempted": event.get("mitigation", "None possible"),
                "concurrent": event.get("concurrent", False),
                "compensable": event.get("compensable", True)
            })
        return linkages
    def _identify_concurrent_delays(self, events: List[Dict]) -> List[Dict]:
        return [e for e in events if e.get("concurrent", False)]
    def _list_claim_documents(self, events: List[Dict]) -> List[str]:
        return ["Delay notices", "Schedule analysis", "Daily reports", "Photos"]
    def _compile_evidence_list(self, events: List[Dict]) -> List[Dict]:
        return [{"event": e.get("description"), "evidence": e.get("evidence", [])} for e in events]
    def _anticipate_defenses(self, events: List[Dict]) -> List[str]:
        return ["Mitigation efforts were reasonable"]
    def _score_schedule(self, duration: int, all_durations: List[int]) -> float:
        if not all_durations or duration <= 0:
            return 50
        avg = sum(all_durations) / len(all_durations)
        min_d = min(all_durations)
        if duration == min_d:
            return 100
        elif duration <= avg:
            return 80
        elif duration <= avg * 1.1:
            return 60
        return 40
    def _identify_qualification_gaps(self, bid: Dict) -> List[str]:
        return []
    def _identify_bid_clarifications(self, bid: Dict) -> List[str]:
        return []
    def _extract_variation_clauses(self, contract_data: Dict) -> Dict:
        return {
            "clause_reference": None,
            "note": "Variation clause extraction not implemented; provide clause_reference manually.",
        }
    def _check_time_bar(self, existing: List[Dict], new_vo: Dict) -> Dict:
        event_date = new_vo.get("event_date")
        notice_date = new_vo.get("notice_date")
        if event_date and notice_date:
            days_elapsed = self._days_between(event_date, notice_date)
            return {"at_risk": days_elapsed > 14, "days_elapsed": days_elapsed, "mitigation": "Immediate notice recommended" if days_elapsed > 10 else None}
        return {"at_risk": False, "days_elapsed": 0}
    def _days_between(self, date1: str, date2: str) -> int:
        try:
            d1 = datetime.fromisoformat(date1.replace('Z', '+00:00'))
            d2 = datetime.fromisoformat(date2.replace('Z', '+00:00'))
            return abs((d2 - d1).days)
        except Exception:
            return 0
    def _generate_vo_document(self, vo_number: str, description: str, pricing: Dict, vo_type: str) -> str:
        return f"Variation Order {vo_number}\nType: {vo_type}\nDescription: {description}\nTotal: {pricing['total']}"
    def _list_vo_documents(self, vo_data: Dict) -> List[str]:
        return ["Notice of change", "Detailed breakdown", "Schedule impact"]
    def _identify_vo_risks(self, vo_data: Dict, cumulative: Dict) -> List[str]:
        risks = []
        if cumulative.get("approaching_cap"):
            risks.append("Approaching contract variation cap")
        if not vo_data.get("notice_given", True):
            risks.append("Notice not given - time bar risk")
        return risks
    def _run_time_impact_analysis(self, baseline: Dict, updated: Dict, events: List[Dict]) -> Dict:
        impacted_durations = []
        for event in events:
            activity = next((a for a in baseline.get("activities", []) if a["id"] == event.get("activity_id")), None)
            if activity:
                original_duration = activity.get("duration", 0)
                delay = event.get("delay_days", 0)
                impacted_durations.append({"activity": activity["id"], "original": original_duration, "delay_added": delay, "new_duration": original_duration + delay, "critical": activity.get("critical", False)})
        critical_delays = [d for d in impacted_durations if d["critical"]]
        total_delay = sum(d["delay_added"] for d in critical_delays)
        return {"method": "Time Impact Analysis", "total_delay_days": total_delay, "impacted_activities": len(impacted_durations), "critical_path_impacts": critical_delays, "methodology_notes": "Delays inserted into baseline CPM, network recalculated"}
    def _run_windows_analysis(self, baseline: Dict, updated: Dict, events: List[Dict]) -> Dict:
        windows = self._group_events_into_windows(events)
        window_results = []
        cumulative_delay = 0
        for window in windows:
            window_delay = sum(e.get("delay_days", 0) for e in window["events"] if e.get("critical", False))
            cumulative_delay += window_delay
            window_results.append({"period": window["period"], "events_count": len(window["events"]), "this_period_delay": window_delay, "cumulative_delay": cumulative_delay, "float_consumed": window_delay * 0.5})
        return {"method": "Windows Analysis", "total_delay_days": cumulative_delay, "windows_analyzed": len(window_results), "window_details": window_results, "methodology_notes": "Schedule divided into time windows, delay apportioned per period"}
    def _group_events_into_windows(self, events: List[Dict]) -> List[Dict]:
        """Bucket events into calendar-month windows by their `date` field.

        Previously this binned every 5 sorted events into one "window"
        regardless of date — "Month 2" started at event 5, not day 31.
        On a real claim with unevenly-distributed events that silently
        mixed calendar months.
        """
        sorted_events = sorted(events, key=lambda x: str(x.get("date", "")))
        buckets: Dict[str, List[Dict]] = {}
        order: List[str] = []
        for event in sorted_events:
            date_str = str(event.get("date", "")).strip()
            if not date_str:
                continue
            # Take the YYYY-MM prefix as the bucket key. Tolerates full ISO
            # ('2026-03-15T...') or date-only ('2026-03-15') formats.
            key = date_str[:7]
            if key not in buckets:
                buckets[key] = []
                order.append(key)
            buckets[key].append(event)
        return [
            {"period": key, "events": buckets[key]}
            for key in order
        ]
    def _run_impacted_as_planned(self, baseline: Dict, updated: Dict, events: List[Dict]) -> Dict:
        """Impacted As-Planned (IAP) method — real implementation.

        Take the baseline schedule duration and add the delay events one
        at a time. Predicted impacted duration = baseline + sum(delay_days)
        for events affecting critical activities. Compare against the
        as-built duration to identify model bias.
        """
        baseline_duration = baseline.get("project_duration", 0)
        as_built_duration = updated.get("project_duration", 0)

        # Only critical-path events add to the predicted impacted duration.
        critical_events = [e for e in events if e.get("critical", False)]
        added_delay = sum(int(e.get("delay_days", 0)) for e in critical_events)
        predicted_duration = baseline_duration + added_delay
        model_bias = predicted_duration - as_built_duration

        return {
            "method": "Impacted As-Planned",
            "total_delay_days": added_delay,
            "impacted_activities": len(critical_events),
            "critical_path_impacts": [
                {
                    "event": e.get("description") or e.get("id", "(unnamed)"),
                    "date": e.get("date"),
                    "delay_days": int(e.get("delay_days", 0)),
                }
                for e in critical_events
            ],
            "baseline_duration": baseline_duration,
            "predicted_impacted_duration": predicted_duration,
            "as_built_duration": as_built_duration,
            "model_bias_days": model_bias,
            "methodology_notes": (
                "IAP inserts each critical-event delay into the baseline. "
                "Predicted duration is compared to the as-built; "
                "model_bias_days > 0 means the model over-predicts delay "
                "(contractor likely recovered some), < 0 means under-predicts."
            ),
        }
    def _analyze_critical_path_changes(self, baseline: Dict, updated: Dict) -> Dict:
        baseline_acts = baseline.get("activities", [])
        updated_acts = updated.get("activities", [])
        baseline_critical_ids = {a["id"] for a in baseline_acts if a.get("critical")}
        updated_critical_ids = {a["id"] for a in updated_acts if a.get("critical")}
        added = sorted(updated_critical_ids - baseline_critical_ids)
        removed = sorted(baseline_critical_ids - updated_critical_ids)
        unchanged = sorted(baseline_critical_ids & updated_critical_ids)
        return {
            "baseline_critical_count": len(baseline_critical_ids),
            "updated_critical_count": len(updated_critical_ids),
            "critical_path_unchanged": len(removed) == 0 and len(added) == 0,
            "newly_critical": added,
            "no_longer_critical": removed,
            "unchanged_critical": unchanged,
        }
    def _parse_event_date(self, val):
        """Parse a delay-event date string into a ``date`` object, or None."""
        if not val:
            return None
        s = str(val).strip()
        if not s:
            return None
        # Accept full ISO datetimes ('2026-03-15T08:30:00Z') as well as
        # date-only ('2026-03-15').
        try:
            return datetime.fromisoformat(s.replace("Z", "+00:00")).date()
        except Exception:
            pass
        try:
            return datetime.strptime(s[:10], "%Y-%m-%d").date()
        except Exception:
            return None
    def _apportion_delay(self, total_days: int, events: List[Dict], concurrency: Dict) -> Dict:
        compensable = sum(e.get("delay_days", 0) for e in events if e.get("compensable") and e.get("excusable"))
        non_excusable = sum(e.get("delay_days", 0) for e in events if not e.get("excusable"))
        concurrent = concurrency.get("concurrent_days", 0)
        return {"total_delay": total_days, "compensable_days": compensable, "non_compensable_days": non_excusable, "concurrent_days": concurrent, "contractor_entitlement": max(0, compensable - concurrent), "contractor_responsible": non_excusable, "shared_delay": min(compensable, non_excusable)}
    def _add_months(self, start_date_str: str, months: int) -> str:
        try:
            start = datetime.fromisoformat(start_date_str.replace('Z', '+00:00'))
            new_month = ((start.month - 1 + months) % 12) + 1
            new_year = start.year + ((start.month - 1 + months) // 12)
            return f"{new_year}-{new_month:02d}"
        except Exception:
            return f"Month+{months}"
    def _subtract_weeks(self, date_str: str, weeks: int) -> str:
        try:
            d = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
            return (d - timedelta(weeks=weeks)).isoformat()
        except Exception:
            return "ASAP"
    def _identify_consolidation(self, plan: List[Dict]) -> List[Dict]:
        return []
    def _suggest_bundling(self, plan: List[Dict], suppliers: List[Dict]) -> List[Dict]:
        return []
    def _identify_procurement_risks(self, plan: List[Dict]) -> List[Dict]:
        return []
    def _score_governance(self, metrics: Dict) -> float:
        score = 70
        if metrics.get("anti_corruption"):
            score += 15
        if metrics.get("ethics_training", 0) > 90:
            score += 10
        return min(100, score)
    def _generate_esg_recommendations(self, scores: Dict, env: Dict, social: Dict) -> List[str]:
        recs = []
        if scores["environmental"] < 70:
            recs.append("Improve waste diversion and recycled content targets")
        if social.get("ltifr", 0) > 2:
            recs.append("Strengthen safety training and monitoring")
        return recs
    def _generate_stakeholder_narrative(self, scores: Dict, env: Dict, social: Dict) -> str:
        return f"This project demonstrates {'strong' if scores['overall'] >= 70 else 'moderate'} ESG performance with overall score {scores['overall']:.1f}."
    def _add_years_str(self, date_str: Optional[str], years: int) -> str:
        if not date_str:
            return "TBD"
        try:
            d = datetime.fromisoformat(date_str.replace('Z', '+00:00'))
            return f"{d.year + years}-{d.month:02d}-{d.day:02d}"
        except Exception:
            return "TBD"
    def _group_equipment_by_system(self, equipment: List[Dict]) -> List[Dict]:
        systems = {}
        for equip in equipment:
            system_type = equip.get("system_type", "General")
            if system_type not in systems:
                systems[system_type] = []
            systems[system_type].append(equip)
        return [{"name": k, "description": f"{k} System", "equipment": v} for k, v in systems.items()]
    def _map_system_dependencies(self, systems: List[Dict]) -> List[Dict]:
        return []
    def _generate_equipment_maintenance(self, equip: Dict) -> Dict:
        category = equip.get("category", "general")
        schedules = {
            "hvac_equipment": {"daily": ["Check operation", "Check for unusual noise"], "monthly": ["Filter inspection", "Belt tension check"], "quarterly": ["Coil cleaning", "Motor bearing check"], "annually": ["Full service", "Performance testing"]},
            "pump": {"weekly": ["Visual inspection", "Leak check"], "monthly": ["Vibration check", "Seal inspection"], "annually": ["Impeller inspection", "Motor service"]},
            "electrical_panel": {"monthly": ["Temperature check", "Torque connections"], "annually": ["IR testing", "Breaker testing"]}
        }
        return schedules.get(category, schedules["hvac_equipment"])
    def _generate_startup_procedures(self, systems: List[Dict]) -> List[str]:
        return [f"Startup procedure for {s['name']}" for s in systems]
    def _generate_normal_operation(self, systems: List[Dict]) -> List[str]:
        return [f"Normal operation for {s['name']}" for s in systems]
    def _generate_shutdown_procedures(self, systems: List[Dict]) -> List[str]:
        return [f"Shutdown procedure for {s['name']}" for s in systems]
    def _generate_emergency_procedures(self, systems: List[Dict]) -> List[str]:
        return [f"Emergency procedure for {s['name']}" for s in systems]
    def _generate_seasonal_operation(self, systems: List[Dict]) -> List[str]:
        return [f"Seasonal operation for {s['name']}" for s in systems]
    def _generate_daily_tasks(self, equipment: List[Dict]) -> List[str]:
        return []
    def _generate_weekly_tasks(self, equipment: List[Dict]) -> List[str]:
        return []
    def _generate_monthly_tasks(self, equipment: List[Dict]) -> List[str]:
        return ["Inspect visible equipment"]
    def _generate_quarterly_tasks(self, equipment: List[Dict]) -> List[str]:
        return []
    def _generate_annual_tasks(self, equipment: List[Dict]) -> List[str]:
        return ["Annual service"]
    def _create_maintenance_matrix(self, equipment: List[Dict]) -> List[Dict]:
        return []
    def _generate_troubleshooting_guide(self, equipment: List[Dict]) -> List[Dict]:
        return []
    def _generate_spare_parts_list(self, equipment: List[Dict]) -> List[Dict]:
        return []
    def _extract_training_needs(self, equipment: List[Dict]) -> List[str]:
        return []
    def _transform_for_platform(self, data: Dict, platform: str) -> Dict:
        transformed = {"project_id": data.get("project_id"), "elements": []}
        for element in data.get("elements", []):
            twin_element = {"id": element.get("guid", element.get("id")), "name": element.get("name"), "type": element.get("category", "Generic"), "geometry": element.get("geometry"), "properties": element.get("properties", {}), "relationships": element.get("relationships", [])}
            if platform == "bim360":
                twin_element["objectId"] = twin_element.pop("id")
                twin_element["externalId"] = twin_element["objectId"]
            elif platform == "azure":
                twin_element["$dtId"] = twin_element.pop("id")
                twin_element["$metadata"] = {"$model": f"dtmi:construction:{twin_element['type']};1"}
            transformed["elements"].append(twin_element)
        return transformed
    def _generate_initial_sync_operations(self, data: Dict, platform: str) -> List[Dict]:
        return [{"operation": "CREATE", "type": "element", "target_id": element.get("id"), "properties": element.get("properties", {}), "geometry": element.get("geometry") if platform != "azure" else None, "relationships": element.get("relationships", [])} for element in data.get("elements", [])]
    def _generate_delta_operations(self, data: Dict, platform: str) -> List[Dict]:
        operations = []
        for element in data.get("elements", []):
            change_type = element.get("change_type", "UPDATE")
            if change_type == "ADD":
                operations.append({"operation": "CREATE", "type": "element", "target_id": element.get("id"), "properties": element.get("properties", {})})
            elif change_type == "DELETE":
                operations.append({"operation": "DELETE", "type": "element", "target_id": element.get("id")})
            else:
                operations.append({"operation": "UPDATE", "type": "property_update", "target_id": element.get("id"), "changed_properties": element.get("changed_properties", []), "timestamp": element.get("timestamp")})
        return operations
    def _generate_update_operations(self, data: Dict, platform: str) -> List[Dict]:
        return self._generate_delta_operations(data, platform)
    def _get_platform_config(self, platform: str, project_id: str) -> Dict:
        configs = {
            "bim360": {"format": "Forge JSON", "geometry_format": "SVF", "property_sets": ["Identity Data", "Phasing", "Structural"], "rate_limits": "1000 calls/minute"},
            "azure": {"format": "JSON-LD", "model_repo_required": True, "twin_lifecycle": "Full DTDL support", "query_language": "Digital Twins Query Language"},
            "aveva": {"format": "AVEVA E3D / Unified", "integration": "AVEVA Connect", "data_types": ["Equipment", "Piping", "Structural"]},
            "nvidia_omniverse": {"format": "USD", "connector": "Revit/Omniverse", "real_time": True, "physics_simulation": True}
        }
        return configs.get(platform, {"format": "Generic JSON", "note": "Platform-specific configuration required"})
    def _check_twin_data_quality(self, data: Dict) -> Dict:
        elements = data.get("elements", [])
        checks = {
            "total_elements": len(elements),
            "with_geometry": len([e for e in elements if e.get("geometry")]),
            "with_properties": len([e for e in elements if e.get("properties")]),
            "with_relationships": len([e for e in elements if e.get("relationships")]),
            "unique_ids": len(set(e.get("id") for e in elements)),
            "duplicate_ids": len(elements) - len(set(e.get("id") for e in elements)),
            "missing_geometry": [e.get("id") for e in elements if not e.get("geometry")][:10]
        }
        checks["completeness_score"] = (checks["with_geometry"] / len(elements) * 100) if elements else 0
        return checks
    def _generate_api_payloads(self, operations: List[Dict], platform: str) -> List[Dict]:
        return [{"platform": platform, "operation": op} for op in operations]
    def _generate_sync_recommendations(self, quality: Dict, platform: str) -> List[str]:
        recs = []
        if quality.get("duplicate_ids", 0) > 0:
            recs.append("Resolve duplicate element IDs before sync")
        if quality.get("completeness_score", 100) < 80:
            recs.append("Add missing geometry to incomplete elements")
        return recs
    def _suggest_next_action(self, results: List[Dict], original_goal: str) -> Dict:
        """Suggest logical next step based on completed workflow"""
        completed_actions = [r["step"] for r in results]
        last_result = results[-1] if results else {}
    
        if "extract_quantities" in completed_actions and "procurement_optimizer" not in completed_actions:
            return {"suggested_action": "procurement_optimizer", "reason": "Quantities calculated - ready to source materials", "confidence": 0.95}
    
        if "parse_primavera_schedule" in completed_actions and "cash_flow_forecast" not in completed_actions:
            return {"suggested_action": "cash_flow_forecast", "reason": "Schedule loaded - can now project cash requirements", "confidence": 0.90}
    
        if "qa_qc_inspection" in completed_actions and last_result.get("status") == "success":
            defects = last_result.get("key_findings", {}).get("defects_found", 0)
            if defects > 0:
                return {"suggested_action": "generate_construction_report", "reason": f"{defects} defects found - generate formal QA report", "confidence": 0.88}
    
        if "forensic_delay_analysis" in completed_actions:
            return {"suggested_action": "claims_builder", "reason": "Delay analysis complete - prepare formal claim submission", "confidence": 0.92}
    
        if "process_specification_full" in completed_actions:
            return {"suggested_action": "submittal_log_generator", "reason": "Specifications parsed - extract all required submittals", "confidence": 0.85}
    
        if "tender_bid_analysis" in completed_actions:
            return {"suggested_action": "process_contract", "reason": "Bid selected - prepare contract with identified risks", "confidence": 0.80}
    
        if "carbon_footprint_calculator" in completed_actions:
            return {"suggested_action": "esg_sustainability_report", "reason": "Carbon calculated - generate full ESG disclosure", "confidence": 0.85}
    
        return {"suggested_action": "process_document", "reason": "Consolidate all findings into formal report", "confidence": 0.75}
    def _extract_key_findings(self, result: Dict) -> Dict:
        """Extract summary data from result for chaining"""
        return {
            "status": result.get("status"),
            "metrics": result.get("summary", {}),
            "risks_found": len(result.get("risks", [])) if isinstance(result.get("risks"), list) else 0,
            "cost_impact": result.get("cost_impact") or result.get("total_cost") or result.get("grand_total"),
            "schedule_impact": result.get("schedule_impact", {}).get("days", 0) if isinstance(result.get("schedule_impact"), dict) else 0,
            "defects_found": result.get("defects_found", 0),
            "approval_status": result.get("approval_status") or result.get("pass_fail")
        }
    def _consolidate_results(self, results: List[Dict]) -> Dict:
        """Create unified summary from multiple workflow steps"""
        total_cost_impact = sum([
            r.get("key_findings", {}).get("cost_impact", 0) or 0 
            for r in results 
            if isinstance(r.get("key_findings", {}).get("cost_impact"), (int, float))
        ])
    
        total_schedule_impact = sum([
            r.get("key_findings", {}).get("schedule_impact", 0) 
            for r in results
        ])
    
        all_risks = []
        for r in results:
            if "risk" in r.get("step", ""):
                all_risks.extend(r.get("result", {}).get("risks", []))
    
        return {
            "workflow_steps_completed": len(results),
            "total_cost_impact_usd": total_cost_impact,
            "total_schedule_impact_days": total_schedule_impact,
            "risks_identified": len(all_risks),
            "critical_issues": len([r for r in results if r.get("status") == "error"]),
            "success_rate": len([r for r in results if r.get("status") == "success"]) / len(results) if results else 0
        }
    async def _process_specification(self, file_path: str, params: Dict) -> Dict:
        # Route to the real specification pipeline.
        p = dict(params or {})
        p["file_path"] = file_path
        return await self.process_specification_full({"file_path": file_path}, p)
    async def _process_schedule(self, file_path: str, params: Dict) -> Dict:
        # Route to the real schedule parser (Primavera P6 / XER).
        p = dict(params or {})
        p["file_path"] = file_path
        return await self.parse_primavera_schedule({"file_path": file_path}, p)
    async def qa_inspection(self, input_data: Any, params: Dict) -> Dict:
        """Legacy QA inspection wrapper"""
        p = params or {}
        p.setdefault("type", p.get("trade", "concrete"))
        return await self.qa_qc_inspection(input_data, p)
    def _parse_defects(self, description: str) -> List[Dict[str, Any]]:
        """Keyword-extract defect candidates from an inspection description.

        Returns a list of {keyword, description, severity}. This is a
        keyword pass over the LLM-produced inspection text — not a vision
        model. Trades the call-site AttributeError for an honest, bounded
        capability. Empty list means "no defect keywords matched" (which
        is NOT the same as "no defects exist in the image").
        """
        if not description:
            return []
        text = description.lower()
        defects: List[Dict[str, Any]] = []
        seen = set()
        for trade_keywords in self._DEFECT_KEYWORDS.values():
            for kw, label, severity in trade_keywords:
                if kw in text and label not in seen:
                    seen.add(label)
                    defects.append({
                        "keyword": kw,
                        "description": label,
                        "severity": severity,
                    })
        return defects
    def _calculate_severity(self, defects: List[Dict[str, Any]]) -> float:
        """Aggregate defect severities into a 0-100 score (lower is better)."""
        weights = {"critical": 25.0, "major": 10.0, "minor": 3.0}
        score = sum(weights.get(d.get("severity", "minor"), 3.0) for d in defects)
        return round(min(score, 100.0), 1)
    def _check_compliance(
        self, defects: List[Dict[str, Any]], inspection_type: str
    ) -> Dict[str, Any]:
        """Roll up defects into a compliance verdict.

        Severities map to status: any 'critical' → 'non_compliant';
        any 'major' → 'conditional'; otherwise → 'compliant'.
        """
        severities = {d.get("severity") for d in defects}
        if "critical" in severities:
            status = "non_compliant"
        elif "major" in severities:
            status = "conditional"
        else:
            status = "compliant"
        return {
            "status": status,
            "inspection_type": inspection_type,
            "issues": [d["description"] for d in defects],
            "_note": (
                "Compliance status is a roll-up of keyword-matched defect "
                "severities — not a verdict against a specific code clause."
            ),
        }
    def _generate_recommendations(
        self, defects: List[Dict[str, Any]], inspection_type: str
    ) -> List[Dict[str, Any]]:
        """Per-defect recommendation lines."""
        actions = {
            "critical": "STOP work in this area. Engineer review required before any further activity.",
            "major": "Schedule repair before next concrete pour / progress step. Document with photos.",
            "minor": "Add to punch list; address before practical completion.",
        }
        recs = []
        for d in defects:
            severity = d.get("severity", "minor")
            recs.append({
                "defect": d.get("description", ""),
                "severity": severity,
                "action": actions.get(severity, actions["minor"]),
            })
        return recs
    async def track_progress(self, input_data: Any, params: Dict) -> Dict:
        """Compare as-built photos against BIM/design drawings"""
        data = input_data if isinstance(input_data, dict) else {}
        p = params or {}
        bim_file = data.get("bim_file") or p.get("bim_file")
        photo_files = data.get("photos") or p.get("photos", [])
        location = p.get("location", "unknown")
    
        if not isinstance(photo_files, list):
            photo_files = [photo_files] if photo_files else []
    
        results = []
        for photo in photo_files:
            comparison = await self._compare_photo_to_bim(photo, bim_file or "", location)
            results.append(comparison)
    
        completed_elements = sum(1 for r in results if r["match_confidence"] > 0.7)
        total_elements = len(results)
    
        return {
            "status": "success",
            "location": location,
            "photos_analyzed": len(photo_files),
            "progress_percentage": (completed_elements / total_elements * 100) if total_elements else 0,
            "elements_found": completed_elements,
            "elements_missing": total_elements - completed_elements,
            "details": results,
            "delay_risk": self._assess_delay_risk(results)
        }
    async def progress_tracking(self, input_data: Any, params: Dict) -> Dict:
        """Legacy progress tracking — superseded by progress_tracker."""
        return {
            "status": "error",
            "error": "Use progress_tracker (line 1791) for live progress data; this legacy method is no longer maintained.",
        }
    async def generate_construction_report(self, input_data: Any, params: Dict) -> Dict:
        """Generate comprehensive construction document report"""
        doc_result = await self.process_document(input_data, params)
    
        if doc_result.get("status") != "success":
            return doc_result
    
        return {
            "status": "success",
            "report_type": "construction_analysis",
            "summary": {
                "document": doc_result["file_name"],
                "type": doc_result["doc_type"],
                "disciplines": doc_result["detected_disciplines"],
                "pages": doc_result["total_pages"],
                "measurements_found": len(doc_result["measurements"]),
                "tables_found": len(doc_result["tables"])
            },
            "cost_summary": doc_result.get("cost_estimate"),
            "recommendations": self._generate_doc_recommendations(doc_result),
            "raw": doc_result if params.get("include_raw") else None
        }
    async def spec_analyze(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to SpecAnalyzerBlock: extract grades, materials, compliance."""
        block = self._resolve_block("spec_analyzer")
        if block is None:
            return {"status": "error", "error": "spec_analyzer block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    async def sympy_reason(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to SymPyReasoningBlock: variance analysis + recommendations."""
        block = self._resolve_block("sympy_reasoning")
        if block is None:
            return {"status": "error", "error": "sympy_reasoning block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    async def orchestrate(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to SmartOrchestratorBlock: keyword → action routing."""
        block = self._resolve_block("smart_orchestrator")
        if block is None:
            return {"status": "error", "error": "smart_orchestrator block unavailable"}
        return await block.process(input_data, params)
    async def formula_execute(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to FormulaExecutorV2Block: LLM code-gen formula execution."""
        block = self._resolve_block("formula_executor_v2")
        if block is None:
            return {"status": "error", "error": "formula_executor_v2 block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    async def bim_extract(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to BIMExtractorBlock: IFC element + quantity extraction."""
        block = self._resolve_block("bim_extractor")
        if block is None:
            return {"status": "error", "error": "bim_extractor block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    async def learn(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to LearningEngineBlock: record corrections + promote tiers."""
        block = self._resolve_block("learning_engine")
        if block is None:
            return {"status": "error", "error": "learning_engine block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    async def recommend(self, input_data: Any, params: Dict) -> Dict:
        """Delegate to RecommendationTemplateBlock: rule-based recommendations."""
        block = self._resolve_block("recommendation_template")
        if block is None:
            return {"status": "error", "error": "recommendation_template block unavailable"}
        return await block.process(*handed_on(block, input_data, params))
    @staticmethod
    def _detect_project_type_from_brief(brief: str) -> str:
        """Keyword heuristic to infer project_type from a free-text brief."""
        text = (brief or "").lower()
        if any(k in text for k in ("data center", "datacenter", "data hall")):
            return "data_center"
        if any(k in text for k in ("solar", "photovoltaic", " pv ", "pv plant", "pv farm")):
            return "solar_plant"
        if "wind" in text:
            return "wind_farm"
        if any(k in text for k in ("office", "residential", "hospital", "school", "tower")):
            return "building"
        if any(k in text for k in ("road", "bridge", "highway", "rail", "tunnel", "utility corridor")):
            return "infrastructure"
        return "data_center"
    async def _status(self, input_data: Any, params: Dict) -> Dict:
        # Discover available actions by calling the active route() with a
        # sentinel — its handlers dict is the source of truth. Cheaper than
        # duplicating the action list here (which inevitably drifts).
        actions: List[str] = []
        try:
            # route() builds its handlers dict on every call; trigger it with
            # an unknown action and pull known_actions out of the error.
            sentinel = await self.route("__list__", None, {})
            actions = sentinel.get("known_actions", []) if isinstance(sentinel, dict) else []
        except Exception:
            actions = []
        return {
            "status": "success",
            "container": self.name,
            "version": self.version,
            "actions_available": actions,
            "action_count": len(actions),
        }
    async def route(self, action: str, input_data: Any, params: Dict) -> Dict:
        said, refusal = one_call(input_data, params)
        if refusal:
            return {"status": "error", "error": refusal}
        action = said.get("action") or action
        # An action finds each field in either place, whichever of the two it looks in.
        p = {**(params or {}), **said}
        if isinstance(input_data, dict):
            input_data = {**input_data, **{k: v for k, v in said.items() if k != "action"}}

        if not action:
            return {"status": "error", "error": "No action specified"}
    
        handlers = {
            "chat": self.chat,
            "process_document": self.process_document,
            "qa_qc_inspection": self.qa_qc_inspection,
            "extract_quantities": self.extract_quantities,
            "estimate_costs": self.estimate_costs,
            "progress_tracker": self.progress_tracker,
            "bim_analysis": self.bim_analysis,
            "parse_primavera_schedule": self.parse_primavera_schedule,
            "process_contract": self.process_contract,
            "process_specification_full": self.process_specification_full,
            "change_order_impact": self.change_order_impact,
            "rfi_generator": self.rfi_generator,
            "safety_compliance_audit": self.safety_compliance_audit,
            "carbon_footprint_calculator": self.carbon_footprint_calculator,
            "procurement_list_generator": self.procurement_list_generator,
            "as_built_deviation_report": self.as_built_deviation_report,
            "warranty_maintenance_schedule": self.warranty_maintenance_schedule,
            "risk_register_auto_populate": self.risk_register_auto_populate,
            "submittal_log_generator": self.submittal_log_generator,
            "payment_certificate": self.payment_certificate,
            "bim_clash_detection": self.bim_clash_detection,
            "daily_site_report": self.daily_site_report,
            "value_engineering": self.value_engineering,
            "commissioning_checklist": self.commissioning_checklist,
            "resource_histogram": self.resource_histogram,
            "claims_builder": self.claims_builder,
            "tender_bid_analysis": self.tender_bid_analysis,
            "variation_order_manager": self.variation_order_manager,
            "forensic_delay_analysis": self.forensic_delay_analysis,
            "cash_flow_forecast": self.cash_flow_forecast,
            "procurement_optimizer": self.procurement_optimizer,
            "procurement_analysis": self.procurement_analysis,
            "esg_sustainability_report": self.esg_sustainability_report,
            "om_manual_generator": self.om_manual_generator,
            "digital_twin_sync": self.digital_twin_sync,
            "intelligent_workflow": self.intelligent_workflow,
            "auto_pipeline": self.auto_pipeline,
            "health_check": self.health_check,
            # Generative scheduling
            "generate_wbs": self.generate_wbs,
            # Week-1 Intelligence Blocks
            "boq_process": self.boq_process,
            "spec_analyze": self.spec_analyze,
            "sympy_reason": self.sympy_reason,
            # Week-2 Domain Blocks
            "drawing_qto": self.drawing_qto,
            "primavera_parse": self.primavera_parse,
            "orchestrate": self.orchestrate,
            # Week-3 Intelligence Blocks
            "jetson_dispatch": self.jetson_dispatch,
            "formula_execute": self.formula_execute,
            "bim_extract": self.bim_extract,
            # Week-4 Intelligence Blocks
            "learn": self.learn,
            "benchmark_lookup": self.benchmark_lookup,
            "recommend": self.recommend,
            # Short-name aliases — older callers + the now-removed initial route()
            # used these names. Keep them mapped so existing integrations keep
            # working, even though the canonical names are above.
            "cost_estimate": self.generate_cost_estimate,
            "analyze_spec": self.analyze_spec_section,
            "schedule_risk": self.analyze_schedule_risk,
            "contract_review": self.process_contract,
            "safety_audit": self.safety_compliance_audit,
            "carbon_report": self.generate_carbon_report,
            "procurement": self.procurement_analysis,
            "status": self._status,
        }

        handler = handlers.get(action)
        if not handler:
            return {"status": "error", "error": f"Unknown action: {action}", "known_actions": sorted(handlers.keys())}

        return await handler(input_data, p)
    def get_actions(self) -> Dict[str, Any]:
        return {
            "chat": self.chat,
            "process_document": self.process_document,
            "qa_qc_inspection": self.qa_qc_inspection,
            "extract_quantities": self.extract_quantities,
            "estimate_costs": self.estimate_costs,
            "progress_tracker": self.progress_tracker,
            "bim_analysis": self.bim_analysis,
            "parse_primavera_schedule": self.parse_primavera_schedule,
            "process_contract": self.process_contract,
            "process_specification_full": self.process_specification_full,
            "change_order_impact": self.change_order_impact,
            "rfi_generator": self.rfi_generator,
            "safety_compliance_audit": self.safety_compliance_audit,
            "carbon_footprint_calculator": self.carbon_footprint_calculator,
            "procurement_list_generator": self.procurement_list_generator,
            "as_built_deviation_report": self.as_built_deviation_report,
            "warranty_maintenance_schedule": self.warranty_maintenance_schedule,
            "risk_register_auto_populate": self.risk_register_auto_populate,
            "submittal_log_generator": self.submittal_log_generator,
            "payment_certificate": self.payment_certificate,
            "bim_clash_detection": self.bim_clash_detection,
            "daily_site_report": self.daily_site_report,
            "value_engineering": self.value_engineering,
            "commissioning_checklist": self.commissioning_checklist,
            "resource_histogram": self.resource_histogram,
            "claims_builder": self.claims_builder,
            "tender_bid_analysis": self.tender_bid_analysis,
            "variation_order_manager": self.variation_order_manager,
            "forensic_delay_analysis": self.forensic_delay_analysis,
            "cash_flow_forecast": self.cash_flow_forecast,
            "procurement_optimizer": self.procurement_optimizer,
            "procurement_analysis": self.procurement_analysis,
            "esg_sustainability_report": self.esg_sustainability_report,
            "om_manual_generator": self.om_manual_generator,
            "digital_twin_sync": self.digital_twin_sync,
            "intelligent_workflow": self.intelligent_workflow,
            "auto_pipeline": self.auto_pipeline,
            "health_check": self.health_check,
            # Generative scheduling
            "generate_wbs": self.generate_wbs,
            # Week-1 Intelligence Blocks
            "boq_process": self.boq_process,
            "spec_analyze": self.spec_analyze,
            "sympy_reason": self.sympy_reason,
            # Week-2 Domain Blocks
            "drawing_qto": self.drawing_qto,
            "primavera_parse": self.primavera_parse,
            "orchestrate": self.orchestrate,
            # Week-3 Intelligence Blocks
            "jetson_dispatch": self.jetson_dispatch,
            "formula_execute": self.formula_execute,
            "bim_extract": self.bim_extract,
            # Week-4 Intelligence Blocks
            "learn": self.learn,
            "benchmark_lookup": self.benchmark_lookup,
            "recommend": self.recommend,
        }
