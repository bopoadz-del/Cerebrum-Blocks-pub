"""Retail connectors â€” ported <private-product> connector contract.

Asserts that no record is made up: a connector without its address and key
refuses (surfaced as refused), a configured one reads the service, the
connectors never built are not offered; read-only connectors refuse push.
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.blocks.retail_connectors import (
    ALL_STATUSES,
    ConnectorError,
    ConnectorStatus,
    RetailConnectorsBlock,
)


def _run(coro):
    return asyncio.run(coro)


def _p(b, payload):
    return _run(b.process(payload))


FEEDS = [("pos", "POS", "transactions"), ("inventory_wms", "WMS", "inventory"), ("supplier_edi", "EDI", "orders")]


@pytest.fixture(autouse=True)
def _no_settings(monkeypatch):
    for _, env, _ in FEEDS:
        for name in ("BASE_URL", "API_KEY"):
            monkeypatch.delenv(f"RETAILOPS_{env}_{name}", raising=False)


def test_list_shows_the_built_connectors_with_honest_statuses():
    b = RetailConnectorsBlock()
    r = _p(b, {"action": "list"})
    assert r["status"] == "ok"
    cards = {c["connector_id"]: c for c in r["result"]["connectors"]}
    assert set(cards) == {"pos", "inventory_wms", "supplier_edi", "power_bi"}
    for c in cards.values():
        assert c["status"] == ConnectorStatus.DISABLED and c["status"] in ALL_STATUSES
        assert "mock_functional" not in c and "planned_capabilities" not in c


@pytest.mark.parametrize("connector, env, path", FEEDS)
@pytest.mark.parametrize("action", ["pull", "test_connection"])
def test_an_unconfigured_connector_refuses_and_makes_nothing_up(connector, env, path, action):
    r = _p(RetailConnectorsBlock(), {"action": action, "connector_id": connector, "cursor": "c1"})
    told = r["error"] if action == "pull" else r["result"]["connection"]["message"]
    assert f"RETAILOPS_{env}_BASE_URL" in told and "no record is made up" in told, r
    if action == "pull":
        assert (r["status"], r["result"], r["detail"]["error_code"]) == ("refused", None, "not_configured")
    else:
        assert r["result"]["connection"]["ok"] is False and r["result"]["connection"]["status"] == ConnectorStatus.DISABLED


def _service(monkeypatch, env, answer):
    monkeypatch.setenv(f"RETAILOPS_{env}_BASE_URL", "https://feed.test")
    monkeypatch.setenv(f"RETAILOPS_{env}_API_KEY", "k")
    asked = []

    def handle(request):
        asked.append((request.url.path, dict(request.url.params)))
        return httpx.Response(200, json=answer(request))

    real = httpx.AsyncClient
    monkeypatch.setattr(httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handle), **kw))
    return asked


@pytest.mark.parametrize("connector, env, path", FEEDS)
def test_a_configured_connector_reads_the_service_and_its_next_page(monkeypatch, connector, env, path):
    asked = _service(monkeypatch, env, lambda request: {"records": [{"sku": "A"}], "next_cursor": "c2"})
    r = _p(RetailConnectorsBlock(), {"action": "pull", "connector_id": connector, "cursor": "c1"})
    assert r["result"]["pull"] == {"records": [{"sku": "A"}], "next_cursor": "c2", "source": "rest"}
    assert asked == [(f"/{path}", {"cursor": "c1"})]


@pytest.mark.parametrize("connector, env, path", FEEDS)
@pytest.mark.parametrize("cursor", ["c1", "page-9"])
def test_no_page_names_itself_as_the_next_one(monkeypatch, connector, env, path, cursor):
    _service(monkeypatch, env, lambda request: {"records": [], "next_cursor": request.url.params["cursor"]})
    r = _p(RetailConnectorsBlock(), {"action": "pull", "connector_id": connector, "cursor": cursor})
    assert r["status"] == "refused" and "for ever" in r["error"], r


@pytest.mark.parametrize("gone", ["sap_erp", "store_digital_twin", "crm_loyalty", "entra_id"])
def test_a_connector_never_built_is_not_offered(gone):
    r = _p(RetailConnectorsBlock(), {"action": "pull", "connector_id": gone})
    assert r["status"] == "error" and "unknown connector_id" in r["error"]
    assert gone not in r["detail"]["known"]


@pytest.mark.parametrize("gone, key", [("sap_erp", "SAP"), ("store_digital_twin", "DIGITAL_TWIN"), ("crm_loyalty", "CRM"), ("entra_id", "ENTRA")])
def test_the_card_names_no_connector_never_built(gone, key):
    card = json.loads((Path(__file__).resolve().parents[2] / "block_registry" / "retail_connectors" / "block.json").read_text(encoding="utf-8"))
    said = json.dumps({"acceptance": card["acceptance"], "reads": card["reads"]})
    assert gone not in said and f"RETAILOPS_{key}_" not in said


@pytest.mark.parametrize("operation", ["publish_dataset", "refresh_semantic_model", "get_embed_url"])
def test_power_bi_answers_no_action_it_does_not_do(operation):
    r = _p(RetailConnectorsBlock(), {"action": "push", "connector_id": "power_bi", "operation": operation, "payload": {}})
    assert r["status"] == "refused" and r["detail"]["error_code"] == "unsupported_operation", r
    pulled = _p(RetailConnectorsBlock(), {"action": "pull", "connector_id": "power_bi"})
    assert pulled["status"] == "refused" and "no rows are made up" in pulled["error"]


def test_push_on_read_only_connector_refuses():
    b = RetailConnectorsBlock()
    r = _p(b, {"action": "push", "connector_id": "pos", "operation": "write_txn", "payload": {}})
    assert r["status"] == "refused"
    assert "read-only" in r["error"]
    assert r["detail"]["error_code"] == "read_only"


def test_normalize_requires_records_list():
    b = RetailConnectorsBlock()
    r = _p(b, {"action": "normalize", "connector_id": "pos", "records": "not-a-list"})
    assert r["status"] == "error"
    assert "records" in r["error"]


def test_normalize_pos_computes_amount():
    b = RetailConnectorsBlock()
    r = _p(b, {"action": "normalize", "connector_id": "pos", "records": [
        {"txn_id": "T1", "store_id": "S1", "till_id": "T1", "ts": "2026-01-01",
         "sku": "X", "qty": 2, "unit_price": 1.5, "discount": 0.0,
         "payment_type": "card", "type": "sale"},
    ]})
    assert r["status"] == "ok"
    assert r["result"]["normalized"][0]["amount"] == pytest.approx(3.0)
    assert r["result"]["normalized"][0]["record_type"] == "sale"


def test_unknown_connector_and_action_are_errors():
    b = RetailConnectorsBlock()
    assert _p(b, {"action": "pull", "connector_id": "nope"})["status"] == "error"
    assert _p(b, {"action": "bogus", "connector_id": "pos"})["status"] == "error"


def test_connector_error_carries_error_code():
    err = ConnectorError("no", error_code="not_configured")
    assert err.error_code == "not_configured"
    assert ConnectorStatus.DEGRADED in ALL_STATUSES
