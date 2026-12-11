"""Shared base class for generated v2 domain extraction blocks.

This module provides ``DomainBlockV2`` which inherits from
``app.core.typed_block.TypedBlock`` and moves common infrastructure
shared by the generated v2 domain blocks into one place.
"""

from typing import Any, Dict, List
from datetime import datetime, timezone

from app.core.typed_block import TypedBlock
from app.core.schema_registry import TextContent
from app.core.confidence import assess_extraction_confidence
from app.core import document_facts as _facts


class DomainBlockV2(TypedBlock):
    """Base class for v2 domain document-analysis blocks.

    Subclasses still define their own ``output_schema``, ``name``,
    ``description``, ``tags``, ``requires``, ``default_config``,
    ``ui_schema``, and domain-specific ``process()`` method.
    """

    input_schema = TextContent
    accepted_input_types = ["TextContent", "PDFContent"]

    # Domain vocabulary for the structural reader (app.core.document_facts).
    # Each block names its standard metrics (with the labels documents use
    # for them, the kind of value, and, where the block computes the metric,
    # the labels of the computation's inputs), its identifier formats, its
    # party roles and its standard conclusion wording. The values themselves
    # always come from the document.
    FACT_METRICS: Dict[str, Dict[str, Any]] = {}
    FACT_FINANCIALS: Dict[str, Dict[str, Any]] = {}
    FACT_IDENTIFIERS: tuple = ()
    FACT_ROLES: tuple = ()
    CONCLUSION_RULES: tuple = ()
    CONCLUSION_FLAGS: tuple = ()
    # Identifier kinds whose codes form a family (a subject prefix and a
    # number): once the document lists some, its other mentions of the same
    # prefixes in running text are read too.
    FACT_CODE_FAMILIES: tuple = ()

    def _document_facts(self, text: str) -> Dict[str, Any]:
        """Figures, identifiers, parties and the conclusion the document states."""
        figures = _facts.extract_figures(text)
        identifiers = _facts.extract_identifiers(text, self.FACT_IDENTIFIERS)
        for family in self.FACT_CODE_FAMILIES:
            if identifiers.get(family):
                identifiers[family] = _facts.extend_code_family(text, identifiers[family])
        return {
            "key_figures": figures,
            "identifiers": identifiers,
            "parties": _facts.extract_parties(text, self.FACT_ROLES),
            "conclusion": _facts.classify_conclusion(
                text, self.CONCLUSION_RULES, self.CONCLUSION_FLAGS),
        }

    def _stated(self, text: str, figures: List[Dict[str, Any]],
                spec: Dict[str, Any]) -> Any:
        """The document's own figure for one vocabulary entry, or None."""
        labels = spec.get("labels") or ()
        kind = spec.get("kind", "number")
        # ``min_score`` 2: only a label that is the vocabulary word plus
        # qualifiers names the figure ("Nights: 3" is a length of stay,
        # "Room nights: 4,212" is not). Running-text reads are then limited
        # to the ``near`` labels, if any.
        min_score = spec.get("min_score", 1)
        near = spec.get("near", labels if min_score <= 1 else ())
        # a label that must be read whole is still read in prose, strictly:
        # the number right before it, or after it and a link word
        fig = _facts.find_metric(figures, labels, kind, min_score) or (
            _facts.find_near(text, near, kind) if near else None) or (
            _facts.find_near(text, labels, kind, strict=True) if min_score > 1 else None)
        if fig is None and spec.get("loss_labels"):
            # "Net loss: 2.3m" states a negative net income.
            loss = spec["loss_labels"]
            fig = _facts.find_metric(figures, loss, kind, min_score) or _facts.find_near(text, loss, kind)
            if fig is not None and isinstance(fig["value"], (int, float)) and fig["value"] > 0:
                fig = {**fig, "value": -fig["value"]}
        return fig

    def _document_metrics(self, text: str, figures: List[Dict[str, Any]],
                          computed: Dict[str, Any], params: Dict) -> Dict[str, Any]:
        """Merge the block's metrics with what the document states.

        A metric the caller computed from explicit params stays as computed.
        Otherwise the document's stated value is used; failing that, a metric
        whose inputs the document states is computed from them with the
        block's own formula. A metric neither stated nor computable keeps its
        "insufficient inputs" answer.
        """
        out = dict(computed)
        for name, spec in self.FACT_METRICS.items():
            current = out.get(name)
            from_caller = bool(params.get(name)) or any(
                params.get(p) is not None for p in spec.get("params", ()))
            if (isinstance(current, dict) and current.get("value") is not None
                    and (from_caller or not spec.get("labels"))):
                current.setdefault("source", "params" if from_caller else "computed")
                continue
            stated = self._stated(text, figures, spec) if spec.get("labels") else None
            if stated is not None:
                out[name] = _facts.metric_entry(name, stated)
                continue
            inputs = spec.get("inputs") or {}
            formula = getattr(self, spec.get("formula", f"_extract_{name}"), None)
            if inputs and callable(formula):
                kwargs = {}
                for arg, arg_spec in inputs.items():
                    if arg_spec.get("param") and params.get(arg_spec["param"]) is not None:
                        kwargs[arg] = params[arg_spec["param"]]
                        continue
                    fig = self._stated(text, figures, arg_spec)
                    if fig is not None:
                        kwargs[arg] = fig["value"]
                if kwargs and all(arg in kwargs or arg_spec.get("optional")
                                  for arg, arg_spec in inputs.items()):
                    result = formula(**kwargs)
                    if isinstance(result, dict) and result.get("value") is not None:
                        result.setdefault("name", name)
                        result["source"] = "computed_from_document"
                        result["inputs"] = dict(kwargs)
                        out[name] = result
                        continue
            if isinstance(current, dict) and current.get("value") is not None:
                current.setdefault("source", "computed")
        return out

    def _document_financials(self, text: str, figures: List[Dict[str, Any]],
                             financials: Dict[str, Any]) -> Dict[str, Any]:
        """Headline amounts as the document states them (label/value lines,
        tables, prose), falling back to the block's own label scan."""
        out = dict(financials)
        for name, spec in self.FACT_FINANCIALS.items():
            fig = self._stated(text, figures, spec)
            if fig is None:
                out.setdefault(name, None)
            elif isinstance(out.get(name), dict):
                # blocks that report each amount as an entry keep that shape
                out[name] = _facts.metric_entry(name, fig)
            else:
                out[name] = fig["value"]
        return out

    def _attach_facts(self, result: Dict[str, Any], facts: Dict[str, Any]) -> Dict[str, Any]:
        """Put the structural reading into the declared output fields."""
        result["key_figures"] = facts["key_figures"]
        result["identifiers"] = facts["identifiers"]
        result["parties"] = facts["parties"]
        # always reported: ``stated`` says whether the document states one
        result["conclusion"] = facts["conclusion"]
        result.setdefault("metadata", {})["figure_count"] = len(facts["key_figures"])
        return result

    def _extract_text(self, input_data: Any) -> str:
        """Extract text from dict/string/PDFContent/TextContent."""
        if isinstance(input_data, str):
            return input_data
        if isinstance(input_data, dict):
            if "text" in input_data:
                return input_data["text"]
            return input_data.get("content", "")
        return ""

    def _empty_analysis(self, message: str) -> Dict[str, Any]:
        """Return a standard empty/error result dict."""
        return {
            "status": "error",
            "error": message,
            "document_type": "unknown",
            "entities": {},
            "metrics": {},
            "financials": {},
            "compliance_flags": {},
            "risk_scores": {},
            "confidence": 0.0,
            "metadata": {"extracted_at": self._timestamp()},
        }

    def _finalize_result(self, result: Dict, params: Dict) -> Dict:
        """Compute confidence, add threshold metadata, remove working text."""
        expected_fields = [
            key
            for key in (
                "entities",
                "metrics",
                "financials",
                "compliance_flags",
                "risk_scores",
                "formulas",
                "regulatory_flags",
            )
            if key in result
        ]
        conf_report = assess_extraction_confidence(
            result, expected_fields=expected_fields
        )
        result["confidence"] = conf_report["overall"]
        result["confidence_report"] = conf_report
        if "metadata" not in result:
            result["metadata"] = {}
        result["metadata"]["confidence_threshold"] = params.get(
            "confidence_threshold",
            self.default_config.get("confidence_threshold", 0.85),
        )
        if "text" in result:
            del result["text"]
        return result

    def _deduplicate_entities(self, items: List[Dict]) -> List[Dict]:
        """Deduplicate items by lowercase stripped value, return first 50."""
        seen = set()
        unique = []
        for item in items:
            key = str(item.get("value", "")).strip().lower()
            if key and key not in seen:
                seen.add(key)
                unique.append(item)
        return unique[:50]

    def _timestamp(self) -> str:
        """Return an ISO UTC timestamp."""
        return datetime.now(timezone.utc).isoformat()

    def _risk_level(self, score: float) -> str:
        """Map a 0-1 risk score to low/medium/high."""
        if score < 0.33:
            return "low"
        if score < 0.66:
            return "medium"
        return "high"
