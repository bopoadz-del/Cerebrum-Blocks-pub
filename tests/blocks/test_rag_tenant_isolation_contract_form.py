"""rag_tenant_isolation: the form of a contract id is the product's, and without one nothing is scoped."""
from __future__ import annotations

import asyncio

import pytest

from app.blocks.rag_tenant_isolation import RagTenantIsolationBlock

# Two worlds: each product has its own form of contract id, and its own documents.
WORLDS = [
    (r"[A-Z]{2}-\d{4}-\d+", "what does AB-2025-17 say about access?", ["AB-2025-17 terms", "AB-2025-170 terms", "XY-2024-3 terms"], ["AB-2025-17 terms"]),
    (r"K\d{3}/[A-Z]{3}", "rates of k104/nor please", ["K104/NOR schedule", "K104/NORTH schedule", "K105/NOR schedule"], ["K104/NOR schedule"]),
]


def _scope(beside=None, **inside):
    return asyncio.run(RagTenantIsolationBlock().execute({"action": "scope_contract", **inside}, beside or {}))


@pytest.mark.parametrize("form, query, docs, kept", WORLDS)
def test_the_product_s_form_is_scoped(form, query, docs, kept):
    out = _scope({"contract_id_pattern": form}, query=query, docs=[{"doc_id": d} for d in docs])
    assert out["status"] == "ok" and out["result"]["scoped"] is True, out
    assert out["result"]["doc_ids"] == kept


@pytest.mark.parametrize("form, query, docs, kept", WORLDS)
def test_the_form_may_come_from_the_config_or_the_setting(monkeypatch, form, query, docs, kept):
    block = RagTenantIsolationBlock(config={"contract_id_pattern": form})
    out = asyncio.run(block.execute({"action": "scope_contract", "query": query, "docs": [{"doc_id": d} for d in docs]}, {}))
    assert out["result"]["doc_ids"] == kept
    monkeypatch.setenv("RAG_CONTRACT_ID_PATTERN", form)
    assert _scope(query=query, docs=[{"doc_id": d} for d in docs])["result"]["doc_ids"] == kept


@pytest.mark.parametrize("form, query, docs, kept", WORLDS)
def test_without_a_form_nothing_is_scoped(monkeypatch, form, query, docs, kept):
    monkeypatch.delenv("RAG_CONTRACT_ID_PATTERN", raising=False)
    out = _scope(query=query, docs=[{"doc_id": d} for d in docs])
    assert out["status"] == "refused" and "no contract id form" in out["error"], out
    out = _scope(query=query, docs=[{"doc_id": d} for d in docs], contract_id_pattern=form)
    assert out["status"] == "refused" and "not in the request" in out["error"], out


@pytest.mark.parametrize("form, query, docs, kept", WORLDS)
def test_the_form_of_another_product_names_no_contract(form, query, docs, kept):
    other = WORLDS[1][0] if form == WORLDS[0][0] else WORLDS[0][0]
    out = _scope({"contract_id_pattern": other}, query=query, docs=[{"doc_id": d} for d in docs])
    assert out["result"] == {"scoped": False, "contract_ids": []}, out


def test_a_form_that_is_no_regular_expression_is_refused():
    out = _scope({"contract_id_pattern": "AB-(\\d{4}"}, query="AB-2025-17", docs=[])
    assert out["status"] == "refused" and "no regular expression" in out["error"], out
