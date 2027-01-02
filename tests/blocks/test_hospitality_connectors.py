"""hospitality_connectors: donor pipeline parity + refusal paths.

Donor: <private-repo> connectors/base.py + connectors/{opera,micros,
maximo,grms,gaming_cms,loyalty_lms}.py + hotelops/event_bus.py.
"""
from __future__ import annotations

import asyncio

import httpx
import pytest

from app.blocks.hospitality_connectors import (
    ConnectorError,
    HospitalityConnectorsBlock,
)


def _run(coro):
    return asyncio.run(coro)


#: What each system's own service answers in these tests: the block itself holds no record.
SYSTEMS = {
    "opera": {
        "reservations": {"records": [
            {"id": "R-1", "confirmation_id": "CNF-A-1", "guest_id": "G-1", "arrival": "2026-09-18", "departure": "2026-09-21", "room_type": "king", "status": "reserved", "rate_code": "BAR", "market": "north"},
            {"id": "R-2", "confirmation_id": "CNF-A-2", "guest_id": "G-2", "arrival": "2026-09-19", "departure": "2026-09-22", "room_type": "suite", "status": "reserved", "rate_code": "CORP", "market": "south"},
            {"id": "R-3", "confirmation_id": "CNF-A-3", "guest_id": "G-3", "arrival": "2026-09-12", "departure": "2026-09-14", "room_type": "twin", "status": "in_house", "rate_code": "LOY", "market": "north"},
        ]},
        "housekeeping": {"records": [{"id": "HK-1", "room": "101", "hk_status": "inspected"}, {"id": "HK-2", "room": "102", "hk_status": "dirty"}]},
        "in_house": {"records": [
            {"id": "IH-1", "room": "101", "guest_id": "G-3", "status": "in_house", "vip": True},
            {"id": "IH-2", "room": "102", "guest_id": "G-4", "status": "in_house", "vip": False},
        ]},
    },
    "micros": {"checks": {"records": [{"id": "CHK-1", "check_id": "CHK-1", "outlet": "cafe", "amount": 128.5, "room": "101", "covers": 2, "closed": True}]}},
    "maximo": {
        "assets": {"records": [
            {"asset_id": "A-01", "asset_type": "pump", "serial_number": "S-1", "location": "B1", "source_system": "maximo", "evidence_class": "A", "statutory_flag": True},
            {"asset_id": "A-02", "asset_type": "lift", "serial_number": "S-2", "location": "CORE", "source_system": "maximo", "evidence_class": "B", "statutory_flag": True},
            {"asset_id": "A-03", "asset_type": "ahu", "serial_number": "S-3", "location": "L12", "source_system": "csv_upload", "evidence_class": "C", "statutory_flag": False},
        ]},
        "workorders": {"records": [{"id": "WO-1", "wo": "WO-1", "asset_id": "A-01", "status": "open", "task": "flow_test"}]},
    },
    "grms": {
        "config": {"rooms": [{"room": "101", "controller_id": "C-1"}, {"room": "102", "controller_id": "C-2"}]},
        "rooms": {"records": [{"room": "101", "dnd": False, "occupied": True}, {"room": "102", "dnd": True, "occupied": False}]},
    },
    "gaming_cms": {"players": {"records": [{"id": "P-1", "player_id": "P-1", "comp_balance": 320.0, "host": "h1", "linked_reservation": "CNF-A-1"}]}},
    "loyalty_lms": {"profiles": {"records": [{"id": "L-1", "profile_id": "L-1", "tier": "gold", "nights": 42, "points": 12800, "market": "north"}]}},
}
#: Each system's address and key, as a product gives them.
LIVE = {
    "opera_base_url": "https://opera.test", "opera_client_id": "id", "opera_client_secret": "secret",
    **{f"{name}_base_url": f"https://{name}.test" for name in SYSTEMS if name != "opera"},
    **{f"{name}_api_key": "k" for name in SYSTEMS if name != "opera"},
}


@pytest.fixture
def asked(monkeypatch):
    """The systems' services: each GET is answered from SYSTEMS by its host and the last part of its path."""
    calls = []

    def get(url, headers=None, params=None, timeout=None):
        calls.append((url, dict(params or {})))
        name, resource = httpx.URL(url).host.split(".")[0], url.rstrip("/").rsplit("/", 1)[-1]
        data = SYSTEMS.get(name, {}).get(resource)
        if data is None:
            return httpx.Response(404, json={"error": "no such resource"}, request=httpx.Request("GET", url))
        if (params or {}).get("id"):
            found = [r for r in data.get("records", []) if str(r.get("id")) == str(params["id"])]
            if not found:
                return httpx.Response(404, json={"error": "no such record"}, request=httpx.Request("GET", url))
            data = found[0]
        return httpx.Response(200, json=data, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx, "get", get)
    return calls


def _block(config=None):
    return HospitalityConnectorsBlock(config=LIVE if config is None else config)


def test_systems_listing():
    r = _run(_block().execute({"action": "systems"}))
    assert r["status"] == "ok"
    assert set(r["result"]["systems"]) == {"opera", "micros", "maximo", "grms", "gaming_cms", "loyalty_lms"}


def test_opera_reservations_ingest_asks_the_system(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "opera", "resource": "reservations"}))
    assert r["status"] == "ok"
    res = r["result"]
    assert res["mode"] == "live" and asked == [("https://opera.test/v1/reservations", {})]
    assert res["emitted"] == 3
    topics = {e["topic"] for e in res["events"]}
    assert topics == {"guest.booking.reservation"}
    first = res["events"][0]
    assert first["source"] == "opera_pms"
    assert first["surface"] == "guest"
    assert first["payload"]["confirmation_id"] == "CNF-A-1"
    assert first["payload"]["market"] == "north"


def test_opera_fetch_id_filter(asked):
    b = _block()
    r = _run(b.execute({"action": "fetch", "system": "opera", "resource": "reservations", "id": "R-3"}))
    assert r["status"] == "ok"
    assert r["result"]["data"]["confirmation_id"] == "CNF-A-3"
    assert asked == [("https://opera.test/v1/reservations", {"id": "R-3"})]


def test_opera_housekeeping_and_in_house_topics(asked):
    b = _block()
    hk = _run(b.execute({"action": "ingest", "system": "opera", "resource": "housekeeping"}))
    assert {e["topic"] for e in hk["result"]["events"]} == {"ops.pms.housekeeping"}
    ih = _run(b.execute({"action": "ingest", "system": "opera", "resource": "in_house"}))
    assert {e["topic"] for e in ih["result"]["events"]} == {"ops.pms.in_house"}
    assert ih["result"]["events"][0]["payload"]["vip"] is True


def test_micros_checks_folio_charge(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "micros", "resource": "checks"}))
    assert r["status"] == "ok"
    ev = r["result"]["events"][0]
    assert ev["topic"] == "guest.folio.charge"
    assert ev["payload"]["amount"] == 128.5


def test_maximo_assets_ingest(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "maximo", "resource": "assets"}))
    assert r["status"] == "ok"
    events = r["result"]["events"]
    assert {e["topic"] for e in events} == {"ops.engineering.asset"}
    assert events[0]["evidence_class"] == "A"
    assert events[0]["payload"]["asset_id"] == "A-01"
    assert events[0]["payload"]["statutory_flag"] is True
    assert events[2]["payload"]["source_system"] == "csv_upload"


def test_maximo_workorders_topic(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "maximo", "resource": "workorders"}))
    assert {e["topic"] for e in r["result"]["events"]} == {"ops.cmms.workorder"}
    assert r["result"]["events"][0]["payload"]["wo"] == "WO-1"


def test_maximo_aconex_asset_refused():
    b = _block()
    raw = {"records": [{"asset_id": "X-1", "source_system": "aconex"}]}
    r = _run(b.execute({"action": "normalise", "system": "maximo", "resource": "assets", "raw": raw}))
    assert r["status"] == "refused"
    assert "out of scope" in r["detail"]["message"]


def test_maximo_procore_asset_refused():
    b = _block()
    raw = {"records": [{"asset_id": "X-1", "source_system": "procore"}]}
    r = _run(b.execute({"action": "normalise", "system": "maximo", "resource": "assets", "raw": raw}))
    assert r["status"] == "refused"


def test_grms_config_complete_passes(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "grms", "resource": "config"}))
    ev = r["result"]["events"][0]
    assert ev["topic"] == "ops.engineering.grms_config"
    assert ev["verdict"] == "PASS"
    assert ev["evidence_class"] == "A"
    assert ev["payload"]["room_map_complete"] is True


def test_grms_config_incomplete_unprovable():
    b = _block()
    # An incomplete room map is judged through the config resource (the normalise branch keys on resource == "config").
    incomplete = {"rooms": [{"room": "101", "controller_id": "C-1"}, {"room": "102"}]}
    r = _run(b.execute({"action": "normalise", "system": "grms", "resource": "config", "raw": incomplete}))
    ev = r["result"]["events"][0]
    assert ev["verdict"] == "UNPROVABLE"
    assert ev["evidence_class"] == "Unprovable"
    assert "INV-GRMS-ROOM-MAP" in ev["payload"]["invalidity_ids"]
    assert ev["payload"]["room_map_complete"] is False


def test_grms_rooms_topic(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "grms", "resource": "rooms"}))
    assert {e["topic"] for e in r["result"]["events"]} == {"ops.grms.room"}


def test_gaming_cms_comps(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "gaming_cms", "resource": "players"}))
    ev = r["result"]["events"][0]
    assert ev["topic"] == "guest.gaming.comp"
    assert ev["payload"]["comp_balance"] == 320.0


def test_loyalty_lms_profiles(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "loyalty_lms", "resource": "profiles"}))
    ev = r["result"]["events"][0]
    assert ev["topic"] == "guest.loyalty.profile"
    assert ev["payload"]["tier"] == "gold"


def test_unknown_system_refused():
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "sabre", "resource": "reservations"}))
    assert r["status"] == "refused"
    assert "unknown system" in r["detail"]["message"]


def test_a_resource_the_system_does_not_have_is_refused(asked):
    b = _block()
    r = _run(b.execute({"action": "ingest", "system": "opera", "resource": "profiles"}))
    assert r["status"] == "refused" and r["error"] == "live_http_failed"
    assert "404" in r["detail"]["message"]


def test_fetch_missing_id_refused(asked):
    b = _block()
    r = _run(b.execute({"action": "fetch", "system": "opera", "resource": "reservations", "id": "NOPE"}))
    assert r["status"] == "refused"
    assert "404" in r["detail"]["message"]


def test_live_url_unconfigured_refused():
    b = _block(config={})
    with pytest.raises(ConnectorError) as excinfo:
        b._connector("maximo").live_url("assets")
    assert "live URL not configured" in str(excinfo.value)
    with pytest.raises(ConnectorError) as excinfo:
        b._connector("opera").live_url("reservations")
    assert "live URL not configured" in str(excinfo.value)


def test_incomplete_live_keys_are_refused_not_answered_with_the_sample():
    b = _block(config={"maximo_base_url": "http://x", "maximo_api_key": ""})
    r = _run(b.execute({"action": "connect", "system": "maximo"}))
    assert r["status"] == "refused" and "maximo_api_key" in r["detail"]["message"]


def test_full_live_keys_connect_live():
    b = _block(config={"maximo_base_url": "http://127.0.0.1:9", "maximo_api_key": "k"})
    r = _run(b.execute({"action": "connect", "system": "maximo"}))
    assert r["result"]["mode"] == "live"


def test_live_http_failure_refused(monkeypatch):
    b = _block(config={"maximo_base_url": "http://127.0.0.1:9", "maximo_api_key": "k"})

    def _boom(*args, **kwargs):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(httpx, "get", _boom)
    r = _run(b.execute({"action": "fetch", "system": "maximo", "resource": "assets"}))
    assert r["status"] == "refused"
    assert r["error"] == "live_http_failed"


def test_bus_history_with_filters(asked):
    b = _block()
    _run(b.execute({"action": "ingest", "system": "opera", "resource": "reservations"}))
    _run(b.execute({"action": "ingest", "system": "maximo", "resource": "workorders"}))
    all_events = _run(b.execute({"action": "bus"}))["result"]["events"]
    assert len(all_events) == 4
    guest = _run(b.execute({"action": "bus", "surface": "guest"}))["result"]["events"]
    assert len(guest) == 3
    wo = _run(b.execute({"action": "bus", "topic_prefix": "ops.cmms"}))["result"]["events"]
    assert len(wo) == 1 and wo[0]["topic"] == "ops.cmms.workorder"


def test_normalise_action_with_raw():
    b = _block()
    raw = {"records": [{"id": "X", "room": "9", "hk_status": "clean"}]}
    r = _run(b.execute({"action": "normalise", "system": "opera", "resource": "housekeeping", "raw": raw}))
    assert r["status"] == "ok"
    assert r["result"]["events"][0]["topic"] == "ops.pms.housekeeping"


def test_unknown_action_error():
    b = _block()
    r = _run(b.execute({"action": "push"}))
    assert r["status"] == "error"
    assert "unknown action" in r["error"]


@pytest.mark.asyncio
async def test_process_is_async_coroutine(asked):
    b = _block()
    r = await b.process({"action": "ingest", "system": "loyalty_lms", "resource": "profiles"})
    assert r["status"] == "ok"
    assert r["result"]["events"][0]["payload"]["profile_id"] == "L-1"


WORLDS = [
    ("opera", "reservations", {"opera_base_url": "https://pms.test", "opera_client_id": "id", "opera_client_secret": "s"}, "opera_client_secret"),
    ("maximo", "assets", {"maximo_base_url": "https://cmms.test", "maximo_api_key": "k"}, "maximo_api_key"),
]


@pytest.mark.parametrize("system, resource, live, key", WORLDS)
@pytest.mark.parametrize("action", ["connect", "fetch", "ingest"])
@pytest.mark.parametrize("left_out", ["address", "key", "all"])
def test_no_invented_record_is_ever_returned(asked, system, resource, live, key, action, left_out):
    gone = {"address": [f"{system}_base_url"], "key": [key], "all": list(live)}[left_out]
    b = _block(config={k: v for k, v in live.items() if k not in gone})
    r = _run(b.execute({"action": action, "system": system, "resource": resource}))
    assert (r["status"], r["error"], r["result"]) == ("refused", "not_configured", None), r
    assert all(name in r["detail"]["message"] for name in gone) and "no record is given" in r["detail"]["message"]
    assert asked == [] and _run(b.execute({"action": "bus"}))["result"]["total"] == 0


@pytest.mark.parametrize("system, resource, live, key", WORLDS)
@pytest.mark.parametrize("beside", [True, False])
def test_fixture_mode_is_no_setting(asked, system, resource, live, key, beside):
    config = live if beside else {**live, "fixture_mode": True}
    b = _block(config=config)
    r = _run(b.execute({"action": "fetch", "system": system, "resource": resource}, {"fixture_mode": True} if beside else None))
    assert r["status"] == "refused" and "holds no sample" in r["error"] and asked == []

