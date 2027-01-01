"""RAG Tenant Isolation — structural isolation contract for RAG retrieval,
ported from <private-repo> ``app/core/rag/retriever.py`` (STEP 0 isolation).

Ported: the isolation machinery, not the vector store. The master/client
fallback corpus is structurally unreachable from another project's
populated query (it may only surface as a DISCLOSED fallback when the
active project is empty/thin); the always-on general-knowledge merge
never contains the master corpus; and a named-contract query keeps only
that contract's documents — failing closed to empty rather than filling
with another year's contract.

Which projects are read is the product's to say. Where it says any of
``project_id``, ``gk_projects`` and ``master_corpus_id`` beside the input, the
input may add none of them: a request does not widen its own scope. Where they
all came in the input, the answer says so.

The form of a contract id is the product's too: ``contract_id_pattern`` (a
regular expression) beside the input, in the block's config, or in
RAG_CONTRACT_ID_PATTERN. Without one, scope_contract refuses: this block knows
no contract's form of its own.
"""
from __future__ import annotations

import os
import re
from typing import Any, Dict, List, Optional, Pattern

from app.core.own_answer import own_answer
from app.core.said import only_what_is_said
from app.core.universal_base import UniversalBlock


def _envelope(status, result=None, error=None, detail=None):
    return {"block_id": "rag_tenant_isolation", "status": status, "result": result, "error": error, "detail": detail}


#: What says which projects are read.
_SCOPE = ("project_id", "gk_projects", "master_corpus_id")


def contract_id_form(pattern: str) -> Pattern[str]:
    """The product's form of a contract id, matched as a whole token: never inside a longer id."""
    return re.compile(rf"(?<![A-Za-z0-9])(?:{pattern})(?![A-Za-z0-9])", re.I)


def extract_contract_doc_ids(query: str, form: Pattern[str]) -> List[str]:
    return sorted(set(m.group(0).upper() for m in form.finditer(query or "")))


def _is_of(doc_id: Any, contract: str) -> bool:
    """The document's id names this contract itself, not one whose id begins with it."""
    return re.search(rf"(?<![A-Z0-9]){re.escape(contract)}(?![A-Z0-9])", str(doc_id).upper()) is not None


class RagTenantIsolationBlock(UniversalBlock):
    """Structural tenant isolation for RAG retrieval."""

    name = "rag_tenant_isolation"
    version = "1.0.0"
    description = (
        "RAG tenant isolation ported from <private-repo> app/core/rag/retriever.py STEP 0: "
        "the master/client fallback corpus is structurally unreachable from another "
        "project's populated query (disclosed fallback only when the project is "
        "empty/thin); the general-knowledge merge never contains the master corpus; "
        "a named-contract query keeps only that contract's documents, failing closed "
        "to empty rather than filling with another year's contract. Which projects are "
        "read is said beside the input: the input then adds none. The form of a contract "
        "id is the product's (contract_id_pattern, beside the input, in the config or "
        "RAG_CONTRACT_ID_PATTERN); without it scope_contract refuses."
    )
    layer = 3
    tags = ["rag", "tenant-isolation", "retrieval"]
    requires = []

    default_config = {}
    ACTIONS = ("plan", "scope_contract", "fallback")

    ui_schema = {
        "input": {"type": "json", "placeholder": '{"action": "plan", "project_id": "p1", "master_corpus_id": "master", "gk_projects": ["training_material", "master"]}', "multiline": True},
        "output": {"type": "json", "fields": [{"name": "status", "type": "string", "label": "Status"}, {"name": "result", "type": "json", "label": "Result"}]},
    }

    @only_what_is_said(beside=True)
    async def process(self, input_data, params=None):
        inside = input_data if isinstance(input_data, dict) else {}
        beside = {k: v for k, v in (params or {}).items() if v is not None}
        payload = {**inside, **beside}
        action = str(payload.get("action", "plan")).lower()
        try:
            if action == "plan":
                said_beside = [k for k in _SCOPE if k in beside]
                added = [k for k in _SCOPE if k not in beside and inside.get(k)]
                if said_beside and added:
                    return _envelope("refused", error=f"{', '.join(added)} in the input only, where {', '.join(said_beside)} is said beside it: the input does not widen the scope",
                                     detail={"said_beside": said_beside, "added_in_the_input": added})
                plan = self._plan(payload)
                if plan["status"] == "ok":
                    plan["result"]["scope_said"] = "beside the input" if said_beside else "in the input: this block cannot tell whether the product or a request chose it"
                return plan
            if action == "scope_contract":
                pattern = beside.get("contract_id_pattern") or self.config.get("contract_id_pattern") or os.getenv("RAG_CONTRACT_ID_PATTERN")
                if not pattern and inside.get("contract_id_pattern"):
                    return _envelope("refused", error="contract_id_pattern is the product's: it is said beside the input, in the config or in RAG_CONTRACT_ID_PATTERN, not in the request")
                if not pattern or not isinstance(pattern, str):
                    return _envelope("refused", error="no contract id form: the product gives contract_id_pattern (a regular expression); this block knows none of its own")
                try:
                    form = contract_id_form(pattern)
                except re.error as exc:
                    return _envelope("refused", error=f"contract_id_pattern is no regular expression: {exc}")
                query = str(payload.get("query", ""))
                named = extract_contract_doc_ids(query, form)
                if not named:
                    return _envelope("ok", {"scoped": False, "contract_ids": []})
                docs = payload.get("docs") or []
                kept = [d for d in docs if any(_is_of(d.get("doc_id", ""), n) for n in named)]
                if not kept:
                    # Fail closed: never fill with another year's contract.
                    return _envelope("refused", error="named contract documents not found; refusing to substitute another contract's chunks", detail={"named": named})
                found = {n: any(_is_of(d.get("doc_id", ""), n) for d in kept) for n in named}
                return _envelope("ok", {"scoped": True, "contract_ids": named, "not_found": [n for n in named if not found[n]], "kept": len(kept), "total": len(docs), "doc_ids": [d.get("doc_id") for d in kept]})
            if action == "fallback":
                if payload.get("project_chunks") is None:
                    return _envelope("refused", error="project_chunks is required: how many passages the project itself gave")
                project_chunks = int(payload["project_chunks"])
                if project_chunks > 0:
                    return _envelope("ok", {"fallback": False, "disclosed": False})
                return _envelope("ok", {"fallback": True, "disclosed": True, "note": "master corpus may surface ONLY as a disclosed fallback on an empty project"})
            return _envelope("error", error=f"unknown action: {action}", detail={"known": ["plan", "scope_contract", "fallback"]})
        except Exception as exc:  # noqa: BLE001 - envelope must never crash consumers
            return _envelope("error", error=str(exc), detail={"type": type(exc).__name__})

    async def execute(self, input_data, params=None):
        return await own_answer(self, input_data, params)

    def _plan(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        for field in ("project_id", "master_corpus_id"):
            if isinstance(payload.get(field, ""), bool) or not isinstance(payload.get(field, ""), (str, int)):
                return _envelope("refused", error=f"{field} is one id, a text or a whole number, not {type(payload[field]).__name__}")
        project_id = str(payload.get("project_id", ""))
        if not project_id:
            return _envelope("refused", error="project_id is required — retrieval without tenant scope is refused")
        master = str(payload.get("master_corpus_id", "")).strip()
        corpora = payload.get("gk_projects") or []
        if not isinstance(corpora, (list, tuple)) or any(isinstance(p, bool) or not isinstance(p, (str, int)) for p in corpora):
            return _envelope("refused", error="gk_projects is a list of project ids")
        gk = [str(p).strip() for p in corpora if str(p).strip()]
        if master and master in gk:
            # STEP 0: the master corpus is structurally removed from the
            # always-on merge, even when a stale config still lists it.
            gk = [p for p in gk if p != master]
            removed = True
        else:
            removed = False
        return _envelope("ok", {
            "project_id": project_id,
            "gk_projects": gk,
            "master_corpus_removed_from_gk": removed,
            "master_corpus_fallback_only": bool(master),
        })
