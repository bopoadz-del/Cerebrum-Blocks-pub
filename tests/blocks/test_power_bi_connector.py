"""Behaviour tests for the Power BI connector block (<client> port): it makes no rows up."""

import base64
import csv
import io

import pytest

import app.blocks.power_bi_connector as power_bi
from app.blocks.power_bi_connector import PowerBiConnectorBlock

#: Rows as a product gives them: two kinds, inline.
ROWS = {
    "shops": [{"date": f"2026-07-{d:02d}", "store_id": f"S-{d % 3}", "total_sales": 4000.0 + d, "transaction_count": 100 + d} for d in range(1, 15)],
    "depots": [{"week": w, "depot": "north", "pallets_out": 30 * w, "late": w % 2 == 0} for w in range(1, 4)],
}


def _configured_block():
    return PowerBiConnectorBlock(config={
        "RETAILOPS_POWERBI_TENANT_ID": "tenant-1",
        "RETAILOPS_POWERBI_CLIENT_ID": "client-1",
        "RETAILOPS_POWERBI_CLIENT_SECRET": "secret-1",
        "RETAILOPS_POWERBI_WORKSPACE_ID": "ws-1",
    })


@pytest.mark.parametrize("kind", sorted(ROWS))
async def test_the_block_makes_no_rows_of_its_own(kind):
    assert not any(hasattr(power_bi, name) for name in ("power_bi_kpi_rows", "deterministic_rng", "STORE_IDS"))
    env = await PowerBiConnectorBlock().execute({"action": "export_csv", "rows": ROWS[kind]})
    parsed = list(csv.DictReader(io.StringIO(base64.b64decode(env["result"]["content_base64"]).decode("utf-8"))))
    assert parsed == [{k: str(v) for k, v in row.items()} for row in ROWS[kind]]


@pytest.mark.parametrize("action", ["pull", "publish_dataset", "refresh_semantic_model", "get_embed_url"])
@pytest.mark.parametrize("configured", [False, True])
async def test_an_action_not_built_is_not_offered(action, configured):
    block = _configured_block() if configured else PowerBiConnectorBlock()
    env = await block.execute({"action": action, "cursor": "kpi-1", "rows": ROWS["shops"]})
    assert (env["status"], env["result"]) == ("error", None) and "unknown action" in env["error"], env
    offered = (await block.execute({"action": "capabilities"}))["result"]["supported_actions"]
    assert action not in offered and offered == list(power_bi.ACTIONS)


@pytest.mark.asyncio
async def test_normalize_maps_donor_fields():
    env = await PowerBiConnectorBlock().execute({
        "action": "normalize",
        "records": [{"date": "2026-07-01", "store_id": "ST-101", "total_sales": 5.0,
                     "transaction_count": 2, "stockout_events": 1, "supplier_delay_events": 0}],
    })
    assert env["status"] == "ok"
    rec = env["result"]["records"][0]
    assert rec["store"] == "ST-101"
    assert "store_id" not in rec


@pytest.mark.asyncio
async def test_export_csv_is_real_csv_bytes():
    rows = [
        {"date": "2026-07-01", "store_id": "ST-101", "total_sales": 5000.0,
         "transaction_count": 10, "stockout_events": 1, "supplier_delay_events": 0},
    ]
    env = await PowerBiConnectorBlock().execute({"action": "export_csv", "rows": rows})
    assert env["status"] == "ok"
    body = env["result"]
    assert body["status"] == "exported"
    assert body["row_count"] == 1
    decoded = base64.b64decode(body["content_base64"]).decode("utf-8")
    reader = csv.DictReader(io.StringIO(decoded))
    parsed = list(reader)
    assert parsed[0]["store_id"] == "ST-101"
    assert parsed[0]["total_sales"] == "5000.0"


@pytest.mark.asyncio
async def test_export_xlsx_is_real_xlsx_bytes():
    env = await PowerBiConnectorBlock().execute({"action": "export_xlsx", "rows": ROWS["shops"]})
    assert env["status"] == "ok"
    body = env["result"]
    assert body["row_count"] == 14
    raw = base64.b64decode(body["content_base64"])
    assert raw[:4] == b"PK\x03\x04"  # real zip/xlsx container
    assert body["content_type"] == "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


@pytest.mark.asyncio
async def test_test_connection_unconfigured_says_nothing_was_tried_and_is_no_ok():
    env = await PowerBiConnectorBlock().execute({"action": "test_connection"})
    assert (env["status"], env["error"]) == ("refused", "not_configured")
    assert env["result"]["ok"] is False
    assert env["result"]["status"] == "not_configured"


@pytest.mark.asyncio
async def test_test_connection_configured_performs_real_aad_and_workspace_call(monkeypatch):
    captured = {}

    class FakeResp:
        def raise_for_status(self):
            return None

        def json(self):
            return {"access_token": "tok-1"}

    class FakeClient:
        def __init__(self, timeout=30):
            self.timeout = timeout

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data=None):
            captured["token_url"] = url
            captured["token_data"] = data
            return FakeResp()

        async def get(self, url, headers=None):
            captured["groups_url"] = url
            captured["groups_headers"] = headers
            return FakeResp()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    env = await _configured_block().execute({"action": "test_connection"})
    assert env["status"] == "ok"
    assert env["result"]["ok"] is True
    assert env["result"]["status"] == "connected"
    assert captured["token_url"] == "https://login.microsoftonline.com/tenant-1/oauth2/v2.0/token"
    assert captured["token_data"]["grant_type"] == "client_credentials"
    assert captured["token_data"]["client_id"] == "client-1"
    assert captured["groups_url"] == "https://api.powerbi.com/v1.0/myorg/groups/ws-1"
    assert captured["groups_headers"] == {"Authorization": "Bearer tok-1"}


@pytest.mark.asyncio
async def test_test_connection_configured_network_error_reported_honestly(monkeypatch):
    class BoomResp:
        def raise_for_status(self):
            raise RuntimeError("403 Forbidden")

        def json(self):
            return {"access_token": "tok-1"}

    class FakeClient:
        def __init__(self, timeout=30):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, data=None):
            return BoomResp()

        async def get(self, url, headers=None):
            return BoomResp()

    monkeypatch.setattr("httpx.AsyncClient", FakeClient)
    env = await _configured_block().execute({"action": "test_connection"})
    assert env["status"] == "refused"
    assert env["result"]["ok"] is False
    assert "403" in env["result"]["message"]


@pytest.mark.asyncio
async def test_unknown_action_error():
    env = await PowerBiConnectorBlock().execute({"action": "delete_workspace"})
    assert env["status"] == "error"
    assert "unknown action" in env["error"]


@pytest.mark.parametrize("gone", ["pull", "publish_dataset", "refresh_semantic_model", "get_embed_url"])
def test_the_card_declares_no_action_the_block_does_not_do(gone):
    import json
    from pathlib import Path

    card = json.loads((Path(__file__).resolve().parents[2] / "block_registry/power_bi_connector/block.json").read_text(encoding="utf-8"))
    options = next(i.get("options", []) for i in card["inputs"] if i["name"] in ("action", "operation"))
    assert gone not in options and gone not in json.dumps(card["acceptance"])
