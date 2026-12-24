"""Construction Advisor — natural-language access to the construction KB.

Maps a free-text construction question to the relevant curated knowledge-base
rule(s) (app/knowledge/construction_kb.json) and returns each with its
provenance, credibility tier, and the loader's "verify against your spec"
warnings. If the caller supplies formula values, the top formula match is
evaluated. Every answer is a CITED rule — never an unsourced claim.
"""
import re
from typing import Any, Dict, List

from app.core.universal_base import UniversalBlock
from app.blocks import _knowledge as kb
from app.core.http_errors import error_kind


class ConstructionAdvisorBlock(UniversalBlock):
    name = "construction_advisor"
    description = (
        "Answer construction-engineering questions from the curated knowledge "
        "base (buildings/concrete/roads-earthworks-geotech/procurement), "
        "returning cited rules with provenance + credibility tier + warnings. "
        "Values for a formula are numbers in the units the rule names; a text among them is refused, never read as a formula. "
        "The values go to the formula among the matches that takes them; without one the answer says that nothing was worked out."
    )

    one_call = True

    async def process(self, input_data: Any, params: Dict = None) -> Dict:
        # What the input says and what stands beside it, never at odds (one_call).
        params = {**(input_data if isinstance(input_data, dict) else {}), **(params or {})}
        action = params.get("action") or "search"
        if action == "validate_transition":
            return self._validate_transition(params)
        if action != "search":
            return {"status": "error", "error": f"unknown action: {str(action)[:40]}. Use: search, validate_transition"}
        query = self._query(input_data, params)
        if not query.strip():
            return {"status": "error", "error": "no query provided"}
        domain = params.get("domain")
        top_k = params.get("top_k", 5)
        if isinstance(top_k, bool) or not isinstance(top_k, int) or top_k < 1:
            return {"status": "error", "error": "top_k must be a whole number from 1"}
        values = params.get("values")
        if values is not None and not isinstance(values, dict):
            return {"status": "error", "error": "values must be an object: the name of each variable and its number"}

        found = kb.search_knowledge(query, top_k=None, domain=domain)
        matches = found[:top_k]
        results = []
        for e in matches:
            results.append({
                "id": e.get("id"),
                "type": e.get("type"),
                "title": e.get("title"),
                "statement": e.get("statement"),
                "domain": e.get("domain"),
                "expression": e.get("expression"),
                "thresholds": e.get("thresholds"),
                "provenance": e.get("provenance", {}),
                "credibility_tier": e.get("credibility_tier"),
                "as_of": e.get("effective_date"),
                "superseded_by": e.get("superseded_by"),
                "warnings": kb._build_warnings(e),
            })

        out: Dict[str, Any] = {
            "status": "success",
            "query": query,
            "matches": results,
            "count": len(results),
            "total_matches": len(found),
        }
        if not results:
            out["note"] = "no matching construction-KB rule for that query"

        # Optional: if the caller supplied variable values, evaluate the formula
        # among the matches that takes them (cited + tier + warnings included).
        if values:
            out.update(self._evaluate(matches, values))
        return out

    @staticmethod
    def _evaluate(matches: List[Dict[str, Any]], values: Dict[str, Any]) -> Dict[str, Any]:
        """The first matching formula that uses every value and is worked out by them; else the
        first worked out at all, with the values it does not use; else why there is no figure."""
        worked_out, refused = [], []
        for entry in matches:
            if entry.get("type") != "formula":
                continue
            unused = sorted(set(map(str, values)) - set(re.findall(r"[A-Za-z_]\w*", str(entry.get("expression") or ""))))
            try:
                worked_out.append((unused, kb.evaluate(entry["id"], **values)))
            except Exception as exc:  # noqa: BLE001
                refused.append(f"{entry['id']} ({entry.get('expression')}): {exc}"[:200])
        if not worked_out:
            return {"evaluation_error": "nothing was worked out of the values: "
                    + (refused[0] if refused else "no formula is among the matches shown")}
        unused, evaluation = next((w for w in worked_out if not w[0]), worked_out[0])
        others = [e["rule_id"] for _, e in worked_out if e is not evaluation]
        return {"evaluation": evaluation, **({"values_not_used": unused} if unused else {}),
                **({"these_values_also_fit": others} if others else {})}

    @staticmethod
    def _validate_transition(data: Dict) -> Dict:
        """Guarded workflow-transition check against the construction KB."""
        try:
            verdict = kb.validate_transition(
                str(data.get("rule_id") or ""),
                str(data.get("state") or ""),
                data.get("event") or {},
                data.get("context") or {},
            )
        except (KeyError, ValueError, kb.GuardEvalError) as exc:
            return {"status": "error", "error": str(exc), "error_kind": error_kind(exc)}
        return {"status": "success", **verdict}

    @staticmethod
    def _query(input_data: Any, params: Dict) -> str:
        if isinstance(input_data, str):
            return input_data
        if isinstance(input_data, dict):
            return (
                input_data.get("query")
                or input_data.get("text")
                or input_data.get("input")
                or params.get("query")
                or ""
            )
        return params.get("query", "") or ""
